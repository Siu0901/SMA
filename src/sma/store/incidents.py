import json
from datetime import datetime
from typing import Any

import aiosqlite

from sma.models import Incident, Outcome, Stage, now_utc


class IncidentRecord(Incident):
    """ DB 에 저장된 사건. Incident 에 진행 상태가 더해진거 """

    status: str
    stage: Stage | None = None
    conclusion: dict[str, Any] | None = None
    outcome: Outcome | None = None
    closed_at: datetime | None = None


class IncidentStore:
    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn


    async def create(self, incident: Incident) -> bool:
        """
        사건을 넣는다. 같은 대상에 진행 중인 사건이 이미 있으면 넣지 않고 False 를 돌려준다.
        같은 대상이란 같은 컨테이너, 컨테이너가 없는 사건이면 같은 종류(kind)다.
        확인과 삽입을 SQL 한 문장으로 해서 그 사이에 다른 쓰기가 끼어들지 못하게 한다.
        """
        cursor = await self._conn.execute(
            """
            INSERT INTO incidents
                (id, source, kind, container, observed, status, stage, detected_at)
            SELECT :id, :source, :kind, :container, :observed, 'active', :stage, :detected_at
            WHERE NOT EXISTS (
                SELECT 1 FROM incidents
                 WHERE status = 'active'
                   AND (container = :container
                        OR (:container IS NULL AND container IS NULL AND kind = :kind))
            )
            """,
            {
                "id": incident.id,
                "source": incident.source,
                "kind": incident.kind,
                "container": incident.container,
                "observed": json.dumps(incident.observed, ensure_ascii=False),
                "stage": Stage.DIAGNOSING,
                "detected_at": incident.detected_at.isoformat(),
            },
        )
        await self._conn.commit()
        return cursor.rowcount == 1


    async def get(self, incident_id: str) -> IncidentRecord | None:
        async with self._conn.execute(
            "SELECT * FROM incidents WHERE id = ?", (incident_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return _to_record(row) if row is not None else None


    async def list_active(self) -> list[IncidentRecord]:
        """ 진행 중인 사건 전부. 프로세스가 다시 켜졌을 때 이어 갈 사건을 찾는 데 쓴다 """
        async with self._conn.execute(
            "SELECT * FROM incidents WHERE status = 'active' ORDER BY detected_at"
        ) as cursor:
            rows = await cursor.fetchall()
        return [_to_record(row) for row in rows]


    async def list_recent(self, limit: int = 20) -> list[IncidentRecord]:
        """ 최근 사건. /status 와 "어제 무슨 일 있었어?" 에 쓴다 """
        async with self._conn.execute(
            "SELECT * FROM incidents ORDER BY detected_at DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
        return [_to_record(row) for row in rows]


    async def set_stage(self, incident_id: str, stage: Stage) -> None:
        await self._conn.execute(
            "UPDATE incidents SET stage = ? WHERE id = ? AND status = 'active'",
            (stage, incident_id),
        )
        await self._conn.commit()


    async def set_conclusion(self, incident_id: str, conclusion: dict[str, Any]) -> None:
        await self._conn.execute(
            "UPDATE incidents SET conclusion = ? WHERE id = ?",
            (json.dumps(conclusion, ensure_ascii=False), incident_id),
        )
        await self._conn.commit()


    async def close(self, incident_id: str, outcome: Outcome) -> bool:
        cursor = await self._conn.execute(
            """
            UPDATE incidents
               SET status = 'closed', stage = NULL, outcome = ?, closed_at = ?
             WHERE id = ? AND status = 'active'
            """,
            (outcome, now_utc().isoformat(), incident_id),
        )
        await self._conn.commit()
        return cursor.rowcount == 1


def _to_record(row: aiosqlite.Row) -> IncidentRecord:
    data = dict(row)
    data["observed"] = json.loads(data["observed"])
    if data["conclusion"] is not None:
        data["conclusion"] = json.loads(data["conclusion"])
    return IncidentRecord.model_validate(data)
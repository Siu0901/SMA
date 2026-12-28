import json
from datetime import datetime, timedelta
from typing import Any

import aiosqlite
from pydantic import BaseModel

from sma.models import (
    Action,
    ActionResult,
    ActionStatus,
    Incident,
    Outcome,
    Stage,
    now_utc,
)

# 조치로 복구하지 못한 채 닫힌 결과들. 이런 사건은 닫힌 뒤에도 정상으로 돌아오는지 지켜본다
_UNRESOLVED = (
    Outcome.REPORTED_ONLY,
    Outcome.REJECTED,
    Outcome.EXPIRED,
    Outcome.BLOCKED,
    Outcome.UNKNOWN_CAUSE,
    Outcome.HANDED_OFF,
)


class IncidentRecord(Incident):
    """ DB 에 저장된 사건. Incident 에 진행 상태가 더해진거 """

    status: str
    stage: Stage | None = None
    conclusion: dict[str, Any] | None = None
    outcome: Outcome | None = None
    closed_at: datetime | None = None
    recovered_at: datetime | None = None


class ActionRecord(BaseModel):
    """ DB 에 저장된 조치. 승인 요청부터 실행 결과까지 한 줄이다 """

    id: int
    incident_id: str
    container: str
    kind: Action
    status: ActionStatus
    discord_message_id: str | None = None
    expires_at: datetime
    requested_at: datetime
    decided_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    rollback_ref: str | None = None
    error: str | None = None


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


    async def list_unrecovered(self, closed_after: datetime) -> list[IncidentRecord]:
        """
        닫혔지만 아직 정상으로 돌아온 것을 확인하지 못한 사건. `closed_after` 뒤에 닫힌 것만.
        같은 컨테이너·같은 종류에서는 가장 최근 것만, 그 컨테이너에 진행 중인 사건이 없을 때만 준다
        """
        outcomes = ", ".join("?" for _ in _UNRESOLVED)
        async with self._conn.execute(
            f"""
            SELECT * FROM incidents AS i
             WHERE i.status = 'closed'
               AND i.recovered_at IS NULL
               AND i.outcome IN ({outcomes})
               AND i.closed_at >= ?
               AND NOT EXISTS (
                   SELECT 1 FROM incidents AS newer
                    WHERE newer.container IS i.container
                      AND newer.kind = i.kind
                      AND newer.detected_at > i.detected_at
               )
               AND NOT EXISTS (
                   SELECT 1 FROM incidents AS active
                    WHERE active.status = 'active'
                      AND (active.container = i.container
                           OR (i.container IS NULL AND active.container IS NULL
                               AND active.kind = i.kind))
               )
             ORDER BY i.detected_at
            """,
            (*_UNRESOLVED, closed_after.isoformat()),
        ) as cursor:
            rows = await cursor.fetchall()
        return [_to_record(row) for row in rows]


    async def mark_recovered(self, incident_id: str) -> None:
        """ 닫힌 뒤 정상으로 돌아온 것을 확인한 시각을 적는다. outcome 은 바꾸지 않는다 """
        await self._conn.execute(
            "UPDATE incidents SET recovered_at = ? WHERE id = ? AND recovered_at IS NULL",
            (now_utc().isoformat(), incident_id),
        )
        await self._conn.commit()


    async def last_action_at(self, container: str) -> datetime | None:
        """ 이 컨테이너에 마지막으로 조치한 시각. 실패한 조치도 센다. 실행한 적이 없으면 None """
        async with self._conn.execute(
            """
            SELECT MAX(COALESCE(finished_at, started_at)) FROM actions
             WHERE container = ? AND started_at IS NOT NULL
            """,
            (container,),
        ) as cursor:
            row = await cursor.fetchone()
        return datetime.fromisoformat(row[0]) if row is not None and row[0] else None


    async def request_action(
        self, incident_id: str, kind: Action, container: str, timeout_s: float
    ) -> ActionRecord:
        """ 승인 요청을 적는다. 이 사건에 이미 적어 둔 조치가 있으면 새로 적지 않고 그것을 준다 """
        now = now_utc()
        await self._conn.execute(
            """
            INSERT INTO actions
                (incident_id, container, kind, status, requested_at, expires_at)
            SELECT :incident_id, :container, :kind, :status, :requested_at, :expires_at
            WHERE NOT EXISTS (SELECT 1 FROM actions WHERE incident_id = :incident_id)
            """,
            {
                "incident_id": incident_id,
                "container": container,
                "kind": kind,
                "status": ActionStatus.AWAITING,
                "requested_at": now.isoformat(),
                "expires_at": (now + timedelta(seconds=timeout_s)).isoformat(),
            },
        )
        await self._conn.commit()
        action = await self.get_action(incident_id)
        assert action is not None  # 방금 넣었거나 이미 있었다
        return action


    async def get_action(self, incident_id: str) -> ActionRecord | None:
        async with self._conn.execute(
            "SELECT * FROM actions WHERE incident_id = ?", (incident_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return ActionRecord.model_validate(dict(row)) if row is not None else None


    async def set_action_message(self, action_id: int, message_id: str) -> None:
        """ 승인 버튼이 달린 디스코드 메시지. 나중에 버튼을 끌 때 찾는다 """
        await self._conn.execute(
            "UPDATE actions SET discord_message_id = ? WHERE id = ?", (message_id, action_id)
        )
        await self._conn.commit()


    async def decide_action(self, action_id: int, *, approved: bool) -> bool:
        """ 승인이나 거절을 적는다. 이미 정해졌거나 기한이 지났으면 적지 않고 False """
        now = now_utc().isoformat()
        cursor = await self._conn.execute(
            """
            UPDATE actions SET status = ?, decided_at = ?
             WHERE id = ? AND status = ? AND expires_at > ?
            """,
            (
                ActionStatus.APPROVED if approved else ActionStatus.REJECTED,
                now,
                action_id,
                ActionStatus.AWAITING,
                now,
            ),
        )
        await self._conn.commit()
        return cursor.rowcount == 1


    async def expire_actions(self) -> list[ActionRecord]:
        """ 기한이 지난 승인 요청을 모두 만료로 바꾸고, 바꾼 것을 돌려준다 """
        now = now_utc().isoformat()
        async with self._conn.execute(
            """
            UPDATE actions SET status = ?, decided_at = ?
             WHERE status = ? AND expires_at <= ?
            RETURNING *
            """,
            (ActionStatus.EXPIRED, now, ActionStatus.AWAITING, now),
        ) as cursor:
            rows = await cursor.fetchall()
        await self._conn.commit()
        return [ActionRecord.model_validate(dict(row)) for row in rows]


    async def start_action(self, action_id: int, rollback_ref: str | None = None) -> bool:
        """
        실행을 시작한다고 적는다. 승인된 조치가 아니면 False. False 면 실행하면 안 된다.
        rollback_ref 는 되돌릴 때 쓸 옛 컨테이너 ID 다. 도중에 꺼져도 되돌릴 수 있게 미리 적는다
        """
        cursor = await self._conn.execute(
            """
            UPDATE actions SET status = ?, started_at = ?, rollback_ref = ?
             WHERE id = ? AND status = ?
            """,
            (
                ActionStatus.RUNNING,
                now_utc().isoformat(),
                rollback_ref,
                action_id,
                ActionStatus.APPROVED,
            ),
        )
        await self._conn.commit()
        return cursor.rowcount == 1


    async def block_action(self, action_id: int, reason: str) -> None:
        """ 승인은 받았지만 실행하지 않기로 했다고 적는다 """
        await self._conn.execute(
            "UPDATE actions SET status = ?, error = ? WHERE id = ? AND status = ?",
            (ActionStatus.BLOCKED, reason, action_id, ActionStatus.APPROVED),
        )
        await self._conn.commit()


    async def finish_action(self, action_id: int, result: ActionResult) -> None:
        await self._conn.execute(
            """
            UPDATE actions SET status = ?, finished_at = ?, error = ?
             WHERE id = ? AND status = ?
            """,
            (
                ActionStatus.SUCCEEDED if result.ok else ActionStatus.FAILED,
                now_utc().isoformat(),
                result.error,
                action_id,
                ActionStatus.RUNNING,
            ),
        )
        await self._conn.commit()


    async def finish_rollback(self, action_id: int, error: str | None = None) -> None:
        await self._conn.execute(
            """
            UPDATE actions SET status = ?, error = COALESCE(?, error)
             WHERE id = ? AND status IN (?, ?)
            """,
            (
                ActionStatus.FAILED if error else ActionStatus.ROLLED_BACK,
                error,
                action_id,
                ActionStatus.SUCCEEDED,
                ActionStatus.FAILED,
            ),
        )
        await self._conn.commit()


def _to_record(row: aiosqlite.Row) -> IncidentRecord:
    data = dict(row)
    data["observed"] = json.loads(data["observed"])
    if data["conclusion"] is not None:
        data["conclusion"] = json.loads(data["conclusion"])
    return IncidentRecord.model_validate(data)
""" port_samples 테이블. 포트별 응답 시간 표본을 쌓고, 평소 시간을 계산한다 """

from statistics import median

import aiosqlite

from sma.models import now_utc


class BaselineStore:
    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn


    async def add(self, container: str, port: int, ms: int | None) -> None:
        await self._conn.execute(
            "INSERT INTO port_samples (container, port, ms, sampled_at) VALUES (?, ?, ?, ?)",
            (container, port, ms, now_utc().isoformat()),
        )
        await self._conn.commit()


    async def usual_ms(
        self, container: str, port: int, *, min_samples: int = 20, limit: int = 300
    ) -> float | None:
        async with self._conn.execute(
            """
            SELECT ms FROM port_samples
             WHERE container = ? AND port = ? AND ms IS NOT NULL
             ORDER BY sampled_at DESC LIMIT ?
            """,
            (container, port, limit),
        ) as cursor:
            rows = list(await cursor.fetchall())
        if len(rows) < min_samples:
            return None
        return float(median(row["ms"] for row in rows))


    async def prune(self, keep: int) -> int:
        """포트마다 최근 `keep` 개만 남기고 지운다. 지운 줄 수를 돌려준다."""
        cursor = await self._conn.execute(
            """
            DELETE FROM port_samples WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid, ROW_NUMBER() OVER (
                        PARTITION BY container, port ORDER BY sampled_at DESC, rowid DESC
                    ) AS n
                    FROM port_samples
                ) WHERE n > ?
            )
            """,
            (keep,),
        )
        await self._conn.commit()
        return cursor.rowcount
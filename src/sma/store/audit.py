from typing import Literal

import aiosqlite

from sma.models import now_utc

# 1,2차
Purpose = Literal["assess", "investigate"]


class AuditStore:
    """ LLM 호출 기록 """

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn


    async def add_llm_call(
        self,
        *,
        incident_id: str,
        purpose: Purpose,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float | None,
        duration_ms: int,
        prompt: str,
        response: str | None,
        error: str | None,
    ) -> None:
        await self._conn.execute(
            """
            INSERT INTO llm_calls
                (incident_id, purpose, model, input_tokens, output_tokens, cost_usd,
                 duration_ms, prompt, response, error, called_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident_id, purpose, model, input_tokens, output_tokens, cost_usd,
                duration_ms, prompt, response, error, now_utc().isoformat(),
            ),
        )
        await self._conn.commit()
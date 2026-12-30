from typing import Literal

import aiosqlite

from sma.models import now_utc

# LLM 을 왜 불렀는가. llm_calls.purpose 에 들어가는 값
Purpose = Literal["investigate", "conclude"]

class AuditStore:
    """ LLM 호출과, LLM 이 실행한 명령의 기록. 덧붙이기만 한다 """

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


    async def add_tool_call(
        self,
        *,
        incident_id: str,
        tool: str,
        command: str,
        exit_code: int | None,
        duration_ms: int,
        output: str,
    ) -> None:
        await self._conn.execute(
            """
            INSERT INTO tool_calls
                (incident_id, tool, command, exit_code, duration_ms, output, called_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident_id, tool, command, exit_code, duration_ms, output,
                now_utc().isoformat(),
            ),
        )
        await self._conn.commit()
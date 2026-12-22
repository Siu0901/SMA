import json
import time
from collections.abc import Sequence

from langchain_anthropic import ChatAnthropic
from langchain_core.tools import BaseTool
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, AnyMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel

from sma.config import Config
from sma.errors import SmaError
from sma.store.audit import AuditStore, Purpose

RETRIES = 2
TIMEOUT_S = 60.0  # 시도 한 번의 제한 시간
MAX_OUTPUT_TOKENS = 8000  # 모델이 답하기 전에 생각하는 데 쓰는 토큰도 여기 포함임

_PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
}


class LlmError(SmaError):
    """ LLM 을 부르지 못했거나, 답이 정해진 모양이 아니다 """


def build_model(config: Config) -> BaseChatModel:
    if config.llm_provider == "anthropic":
        return ChatAnthropic(
            model=config.model,
            api_key=config.llm_api_key,
            timeout=TIMEOUT_S,
            max_retries=RETRIES,
            max_tokens=MAX_OUTPUT_TOKENS,
        )
    return ChatGoogleGenerativeAI(
        model=config.model,
        api_key=config.llm_api_key,
        timeout=TIMEOUT_S,
        max_retries=RETRIES + 1,
        max_tokens=MAX_OUTPUT_TOKENS,
    )


class Llm:
    """
    LLM 을 부르는 두 가지 방법. 어느 쪽이든 부를 때마다 llm_calls 에 한 줄을 남긴다.
    넘기는 글은 모두 redact 를 거친 것이어야 한다.
    """

    def __init__(self, model: BaseChatModel, model_name: str, audit: AuditStore) -> None:
        self._model = model
        self._model_name = model_name
        self._audit = audit


    async def ask[T: BaseModel](
        self, schema: type[T], *, incident_id: str, purpose: Purpose, system: str, prompt: str
    ) -> T:
        """ 한 번 묻고 답을 `schema` 모양으로 받는다. 1차 파악과, 2차 조사의 마지막 정리에 쓴다 """
        structured = self._model.with_structured_output(
            schema, method="json_schema", include_raw=True
        )
        reply: AIMessage | None = None
        answer: T | None = None
        error: str | None = None

        started = time.monotonic()
        try:
            result = await structured.ainvoke([SystemMessage(system), HumanMessage(prompt)])
            assert isinstance(result, dict)  # include_raw=True 면 항상 dict
            reply, answer = result["raw"], result["parsed"]
            if answer is None:
                error = f"답이 정해진 모양이 아니다: {result['parsing_error']}"
        except Exception as e:
            error = f"{type(e).__name__}: {e}"

        await self._record(incident_id, purpose, started, f"{system}\n\n{prompt}", reply, error)
        if answer is None:
            raise LlmError(error)
        return answer


    async def step(
        self,
        messages: Sequence[AnyMessage],
        tools: Sequence[BaseTool],
        *,
        incident_id: str,
        purpose: Purpose,
    ) -> AIMessage:
        """
        도구를 쥐여 주고 다음에 할 일을 묻는다. 2차 조사가 반복해서 부른다.
        답의 `tool_calls` 에 실행할 도구가 들어 있고, 비어 있으면 조사가 끝난 것이다.
        도구를 실행하고 다시 부르는 일은 부르는 쪽이 한다.
        """
        reply: AIMessage | None = None
        error: str | None = None

        started = time.monotonic()
        try:
            reply = await self._model.bind_tools(tools).ainvoke(
                list(messages)
            )
        except Exception as e:
            error = f"{type(e).__name__}: {e}"

        await self._record(incident_id, purpose, started, _new_part(messages), reply, error)
        if reply is None:
            raise LlmError(error)
        return reply


    async def _record(
        self,
        incident_id: str,
        purpose: Purpose,
        started: float,
        prompt: str,
        reply: AIMessage | None,
        error: str | None,
    ) -> None:
        usage = reply.usage_metadata if reply is not None else None
        input_tokens = usage["input_tokens"] if usage else 0
        output_tokens = usage["output_tokens"] if usage else 0
        await self._audit.add_llm_call(
            incident_id=incident_id,
            purpose=purpose,
            model=self._model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=_cost(self._model_name, input_tokens, output_tokens),
            duration_ms=round((time.monotonic() - started) * 1000),
            prompt=prompt,
            response=_to_text(reply) if reply is not None else None,
            error=error,
        )


def transcript(messages: Sequence[AnyMessage]) -> str:
    """ 대화를 글 하나로 편다. 2차 조사에서 쌓인 대화를 마지막에 `ask` 로 넘길 때 쓴다 """
    return "\n\n".join(f"[{m.type}]\n{_to_text(m)}" for m in messages)


def _new_part(messages: Sequence[AnyMessage]) -> str:
    start = max(
        (
            i + 1
            for i, m in enumerate(messages)
            if isinstance(m, AIMessage)
        ),
        default=0
    )
    return transcript(messages[start:])


def _to_text(message: AnyMessage) -> str:
    lines = [str(message.text)] if message.text else []
    if isinstance(message, AIMessage):
        lines += [
            f"{call['name']} {json.dumps(call['args'], ensure_ascii=False)}"
            for call in message.tool_calls
        ]
    return "\n".join(lines)


def _cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    if model not in _PRICES:
        return None
    input_price, output_price = _PRICES[model]
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000
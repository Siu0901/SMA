""" 터미널 도구. 2차 조사에서 LLM 이 고른 명령을 실행하고, 결과를 LLM 이 읽을 글로 돌려준다 """

import logging
import re
import time
from collections.abc import Iterable
from typing import Annotated

from langchain_core.tools import BaseTool, StructuredTool

from sma.redact import redact
from sma.runtime.sandbox import CommandResult, Sandbox
from sma.store.audit import AuditStore

log = logging.getLogger(__name__)

NAME = "terminal"

_DESCRIPTION = """\
서버에서 셸 명령 하나를 실행하고 출력을 돌려준다. 조회만 된다.
- 파일 쓰기, 네트워크 접속, 다른 프로그램 끄기는 막혀 있다.
- docker 는 ps, logs, inspect, top, stats, diff, events, images, network, volume, system df 와
  컨테이너의 파일을 읽는 `docker cp 컨테이너:경로 - | tar -xO` 만 된다. exec 는 안 된다.
- 끝나지 않는 명령은 시간 제한에 걸린다. docker logs 는 -f 없이, stats 는 --no-stream 을 붙인다.
- 출력이 길면 가운데가 잘린다. --tail, grep, head 로 필요한 부분만 뽑는다.
- `***` 는 비밀값을 가린 자리다."""

# 글자색 같은 화면 제어 문자. 이름과 값 사이에 끼면 비밀값을 못 알아본다
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def build_terminal(
    sandbox: Sandbox,
    audit: AuditStore,
    incident_id: str,
    *,
    output_limit: int,
    secrets: Iterable[str] = (),
) -> BaseTool:
    known = list(secrets)

    async def terminal(command: Annotated[str, "실행할 셸 명령. 파이프도 쓸 수 있다"]) -> str:
        started = time.monotonic()
        exit_code: int | None = None
        try:
            result = await sandbox.run(command)
            exit_code = result.exit_code
            output = _cut(redact(_clean(result.output), known).strip(), output_limit)
            text = f"({_status(result)})\n{output or '(출력 없음)'}"
        except Exception as e:
            log.warning("명령을 실행하지 못했다: %s", incident_id, exc_info=True)
            text = f"(명령을 실행하지 못함: {type(e).__name__} {e})"

        await audit.add_tool_call(
            incident_id=incident_id,
            tool=NAME,
            command=redact(command, known),
            exit_code=exit_code,
            duration_ms=round((time.monotonic() - started) * 1000),
            output=text,
        )
        return text

    return StructuredTool.from_function(
        coroutine=terminal,
        name=NAME,
        description=_DESCRIPTION,
        # LLM 이 command 를 빠뜨리면 예외 대신 이 글을 돌려준다
        handle_validation_error="command 에 실행할 명령을 글로 적어야 한다",
    )


def _status(result: CommandResult) -> str:
    if result.timed_out:
        return f"{result.duration_s:.0f}초가 지나도 끝나지 않아 멈춤. 아래는 그때까지의 출력"
    if result.truncated:
        return "출력이 너무 많아 도중에 멈춤. 아래는 그때까지의 출력"
    return f"종료 코드 {result.exit_code}"


def _clean(text: str) -> str:
    return _CONTROL.sub("", _ANSI.sub("", text).replace("\r", "\n"))


def _cut(text: str, limit: int) -> str:
    """ 길면 가운데를 자른다. 표의 제목은 앞에, 로그의 최근 줄은 뒤에 있어서 둘 다 남긴다 """
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n(가운데 {len(text) - half * 2}자 생략)\n{text[-half:]}"
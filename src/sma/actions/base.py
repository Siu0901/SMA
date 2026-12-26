import asyncio
import logging
import time
from collections.abc import Awaitable

from sma.models import Action, ActionResult

log = logging.getLogger(__name__)


async def run(
    action: Action, target: str, work: Awaitable[None], timeout_s: float
) -> ActionResult:
    """ 조치를 실행하고 결과를 돌려준다. 실패해도 예외를 내지 않고 결과에 이유를 적는다 """
    log.info("조치 시작: %s %s", target, action)
    started = time.monotonic()
    error: str | None = None
    try:
        async with asyncio.timeout(timeout_s):
            await work
    except TimeoutError:
        error = f"{timeout_s:.0f}초 안에 끝나지 않았다. 도커가 아직 처리하고 있을 수 있다"
    except Exception as e:
        log.exception("조치에 실패했다: %s %s", target, action)
        error = f"{type(e).__name__}: {e}"

    duration_s = time.monotonic() - started
    log.info(
        "조치 끝: %s %s 성공=%s %.1f초",
        target, action, error is None, duration_s
    )
    return ActionResult(
        action=action,
        target=target,
        ok=error is None,
        duration_s=duration_s,
        error=error
    )
import asyncio
import logging
import time

from sma.models import CheckResult, Incident
from sma.recovery import Check

log = logging.getLogger(__name__)

INTERVAL_S = 5.0  # 확인하는 간격
STABLE_S = 20.0  # 이 시간 동안 계속 정상이어야 복구로 친다. 켜지자마자 다시 죽는 것을 거른다
TIMEOUT_S = 120.0  # 이 시간이 지나도 정상이 아니면 복구하지 못한 것으로 친다

# 기다려도 저절로 켜지지 않는 상태. 도커가 다시 켜 줄 컨테이너면 restarting 으로 나온다
_STOPPED = ("exited", "dead", "removed")


async def verify(check: Check, incident: Incident) -> CheckResult:
    """ 정상이 이어지면 ok=True, 정상이 되지 않으면 ok=False 와 마지막으로 본 상태를 돌려준다 """
    deadline = time.monotonic() + TIMEOUT_S
    ok_since: float | None = None  # 언제부터 계속 정상인가
    started_at: str | None = None  # 그때 컨테이너가 켜진 시각
    while True:
        result = await _check_once(check, incident)
        now = time.monotonic()
        # 확인하는 사이에 죽었다 다시 켜지면 매번 정상으로 보인다. 켜진 시각이 바뀌었는지로 알아낸다
        same_run = result.observed.get("started_at") == started_at
        if result.ok and ok_since is not None and same_run:
            if now - ok_since >= STABLE_S:
                return result
        elif now >= deadline or result.observed.get("status") in _STOPPED:
            return CheckResult(ok=False, observed=result.observed)
        else:
            ok_since = now if result.ok else None
            started_at = result.observed.get("started_at")
        await asyncio.sleep(INTERVAL_S)


async def _check_once(check: Check, incident: Incident) -> CheckResult:
    try:
        return await check(incident)
    except Exception:
        log.exception("조치 후 확인에 실패했다: %s", incident.id)
        return CheckResult(ok=False)
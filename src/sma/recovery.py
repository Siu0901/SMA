""" 조치 없이 닫힌 사건이 그 뒤 정상으로 돌아왔는지 지켜보고, 돌아왔으면 알린다 """

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta

from sma.dispatch import describe
from sma.models import CheckResult, Incident, Source, now_utc
from sma.notify import Notifier
from sma.store.incidents import IncidentStore

log = logging.getLogger(__name__)

# 사건의 문제가 지금도 있는지 한 번 확인하는 함수. 각 감지기의 check 가 이 모양이다
Check = Callable[[Incident], Awaitable[CheckResult]]


class RecoveryWatcher:
    def __init__(
        self,
        incidents: IncidentStore,
        notifier: Notifier,
        checks: Mapping[Source, Check],
        interval_s: float,
        *,
        confirm_count: int = 2,
        watch_hours: float = 24,
    ) -> None:
        self._incidents = incidents
        self._notifier = notifier
        self._checks = checks  # 사건을 만든 곳(source) → 그 감지기의 확인 함수
        self._interval_s = interval_s
        self._confirm_count = confirm_count
        self._watch = timedelta(hours=watch_hours)
        self._oks: dict[str, int] = {}  # 사건 번호 → 연속으로 정상이었던 횟수


    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("복구를 확인하다가 오류가 났다")
            await asyncio.sleep(self._interval_s)


    async def tick(self) -> None:
        """ 지켜볼 사건을 한 번씩 확인한다 """
        watched = await self._incidents.list_unrecovered(now_utc() - self._watch)
        for incident in watched:
            if not await self._is_ok(incident):
                self._oks.pop(incident.id, None)
                continue
            self._oks[incident.id] = self._oks.get(incident.id, 0) + 1
            if self._oks[incident.id] < self._confirm_count:
                continue
            # 알림을 먼저 보낸다. 보내다 실패하면 횟수가 남아 있어 다음 확인 때 다시 보낸다
            await self._notifier.report(
                f"🟢 정상으로 돌아왔습니다\n앞서 알린 문제: {describe(incident)}",
                incident.id,
            )
            await self._incidents.mark_recovered(incident.id)
            del self._oks[incident.id]
            log.info("복구 확인: %s %s %s", incident.id, incident.container, incident.kind)

        # 더는 지켜보지 않는 사건의 횟수는 지운다
        watching = {incident.id for incident in watched}
        for incident_id in self._oks.keys() - watching:
            del self._oks[incident_id]


    async def _is_ok(self, incident: Incident) -> bool:
        check = self._checks.get(incident.source)
        if check is None:
            return False
        try:
            return (await check(incident)).ok
        except Exception:
            log.exception("복구 확인에 실패했다: %s", incident.id)
            return False
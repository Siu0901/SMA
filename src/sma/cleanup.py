import asyncio
import logging

from sma.dispatch import Dispatcher
from sma.store.incidents import IncidentStore

log = logging.getLogger(__name__)


class Cleaner:
    """ 기한이 지난 승인 요청을 만료로 바꾸고, 기다리던 사건을 이어서 끝낸다 """

    def __init__(
        self,
        incidents: IncidentStore,
        dispatcher: Dispatcher,
        interval_s: float = 60.0
    ) -> None:
        self._incidents = incidents
        self._dispatcher = dispatcher
        self._interval_s = interval_s


    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("기한이 지난 승인 요청을 처리하다가 오류가 났다")
            await asyncio.sleep(self._interval_s)


    async def tick(self) -> None:
        for action in await self._incidents.expire_actions():
            log.info("승인 기한이 지났다: %s %s", action.incident_id, action.container)
            await self._dispatcher.resume(action.incident_id)
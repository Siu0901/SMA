""" 주기적으로 도는 감지기의 공통 틀."""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from sma.models import CheckResult, Incident

log = logging.getLogger(__name__)

OnIncident = Callable[[Incident], Awaitable[bool]]


class PeriodicDetector(ABC):
    def __init__(self, on_incident: OnIncident, interval_s: float) -> None:
        self._on_incident = on_incident
        self._interval_s = interval_s
        self._ongoing: set[str] = set()  # 지난번 확인 때 이상이던 항목


    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s: 확인하다가 오류가 났다", type(self).__name__)
            await asyncio.sleep(self._interval_s)


    async def tick(self) -> None:
        """ 한 번 확인하고, 새로 생긴 이상만 넘긴다 """
        found = await self.scan()
        reported: set[str] = set()
        for key, incident in found.items():
            if key in self._ongoing or await self._on_incident(incident):
                reported.add(key)
        self._ongoing = reported


    @abstractmethod
    async def scan(self) -> dict[str, Incident]:
        """ 지금 이상인 것을 전부 돌려준다 """


    @abstractmethod
    async def check(self, incident: Incident) -> CheckResult:
        """ 그 사건의 문제가 지금도 있는지 한 번 확인한다. 복구 확인에 쓴다 """
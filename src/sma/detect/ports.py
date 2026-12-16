import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass

import httpx

from sma.detect.base import OnIncident, PeriodicDetector
from sma.models import CheckResult, Incident, Kind, Source
from sma.runtime.docker import DockerClient
from sma.store.baselines import BaselineStore

log = logging.getLogger(__name__)

DOWN_CONSECUTIVE = 2  # 몇 번 연속 접속이 안 되면 "응답 없음"인가
SLOW_MIN_MS = 500
HTTP_GUESS_TIMEOUT_S = 3.0
CLOSE_WAIT_S = 0.2

# HTTP 가 아닌 것이 확실한 포트 (컨테이너 안의 번호). HTTP 요청을 보내면 그 서비스의
# 로그에 오류가 찍히므로 접속만 해 본다
NON_HTTP_PORTS = {
    22, 25, 53, 1433, 1521, 1883, 1935, 3306, 5432, 5672, 6379, 8554, 8883, 9092, 11211, 27017,
}  # fmt: skip


@dataclass(frozen=True)
class Target:
    container: str
    host: str
    host_port: int
    container_port: int

    @property
    def key(self) -> str:
        return f"{self.container}:{self.container_port}"


class PortDetector(PeriodicDetector):
    def __init__(
        self,
        docker: DockerClient,
        baselines: BaselineStore,
        on_incident: OnIncident,
        interval_s: float,
        *,
        timeout_s: float = 10.0,
        slow_factor: float = 3.0,
        slow_consecutive: int = 3,
    ) -> None:
        super().__init__(on_incident, interval_s)
        self._docker = docker
        self._baselines = baselines
        self._timeout_s = timeout_s
        self._slow_factor = slow_factor
        self._slow_consecutive = slow_consecutive
        self._is_http: dict[str, bool] = {}  # 포트 → HTTP 로 답하는가. 한 번 알아보고 기억한다
        self._fails: dict[str, int] = {}  # 포트 → 연속으로 접속이 안 된 횟수
        self._slows: dict[str, int] = {}  # 포트 → 연속으로 느렸던 횟수


    async def scan(self) -> dict[str, Incident]:
        targets = [
            Target(c.name, p.host, p.host_port, p.container_port)
            for c in await self._docker.list_containers()
            if c.state == "running"
            for p in c.ports
        ]
        times = await asyncio.gather(*(self.probe(t) for t in targets))

        found: dict[str, Incident] = {}
        for target, ms in zip(targets, times, strict=True):
            usual = await self._baselines.usual_ms(target.container, target.container_port)
            await self._baselines.add(target.container, target.container_port, ms)
            if ms is None:
                self._slows.pop(target.key, None)
                self._fails[target.key] = self._fails.get(target.key, 0) + 1
                if self._fails[target.key] >= DOWN_CONSECUTIVE:
                    found[f"down:{target.key}"] = _incident(Kind.PORT_DOWN, target)
                continue
            self._fails.pop(target.key, None)
            if self._is_slow(ms, usual):
                self._slows[target.key] = self._slows.get(target.key, 0) + 1
                if self._slows[target.key] >= self._slow_consecutive:
                    found[f"slow:{target.key}"] = _incident(
                        Kind.PORT_SLOW, target, ms=ms, usual_ms=usual
                    )
            else:
                self._slows.pop(target.key, None)

        # 사라진 컨테이너의 기록은 지운다
        alive = {t.key for t in targets}
        for counts in (self._fails, self._slows):
            for key in counts.keys() - alive:
                del counts[key]
        return found


    async def check(self, incident: Incident) -> CheckResult:
        o = incident.observed
        assert incident.container is not None
        target = Target(incident.container, o["host"], o["host_port"], o["container_port"])
        ms = await self.probe(target)
        if ms is None:
            return CheckResult(ok=False, observed={"ms": None})
        usual = await self._baselines.usual_ms(target.container, target.container_port)
        slow = incident.kind is Kind.PORT_SLOW and self._is_slow(ms, usual)
        return CheckResult(ok=not slow, observed={"ms": ms, "usual_ms": usual})


    def _is_slow(self, ms: int, usual: float | None) -> bool:
        return usual is not None and ms >= SLOW_MIN_MS and ms > usual * self._slow_factor


    async def probe(self, target: Target) -> int | None:
        """ 한 번 접속해 걸린 시간(ms)을 돌려준다. 응답이 없으면 None """
        is_http = self._is_http.get(target.key)
        if is_http is None and target.container_port in NON_HTTP_PORTS:
            is_http = self._is_http[target.key] = False

        if is_http is None:
            try:
                ms = await http_ms(target.host, target.host_port, HTTP_GUESS_TIMEOUT_S)
            except httpx.ConnectError, httpx.ConnectTimeout:
                return None
            except httpx.HTTPError:
                connect_ms = await tcp_ms(target.host, target.host_port, self._timeout_s)
                if connect_ms is not None:
                    self._is_http[target.key] = False
                return connect_ms
            self._is_http[target.key] = True
            return ms

        if not is_http:
            return await tcp_ms(target.host, target.host_port, self._timeout_s)
        try:
            return await http_ms(target.host, target.host_port, self._timeout_s)
        except httpx.HTTPError:
            return None


async def http_ms(host: str, port: int, timeout_s: float) -> int:
    """ `GET /` 을 보내고 응답이 올 때까지의 시간. 어떤 상태 코드든 응답이면 된다 """
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        start = time.monotonic()
        await client.get(f"http://{_url_host(host)}:{port}/")  # ← 바뀜
        return round((time.monotonic() - start) * 1000)


async def tcp_ms(host: str, port: int, timeout_s: float) -> int | None:
    """접속만 해 보고 걸린 시간. 접속이 안 되거나, 되자마자 끊기면 None."""
    start = time.monotonic()
    try:
        async with asyncio.timeout(timeout_s):
            reader, writer = await asyncio.open_connection(host, port)
    except OSError, TimeoutError:
        return None
    ms = round((time.monotonic() - start) * 1000)
    try:
        # 도커는 컨테이너 안에서 아무도 듣지 않는 포트도 일단 접속을 받아 준 뒤 바로 끊는다.
        # 그래서 접속이 됐다는 것만으로는 부족하고, 잠깐 유지되는지까지 본다
        async with asyncio.timeout(CLOSE_WAIT_S):
            closed = await reader.read(1) == b""
    except TimeoutError:
        closed = False
    except OSError:
        closed = True
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return None if closed else ms


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _incident(kind: Kind, target: Target, **observed: float | None) -> Incident:
    return Incident(
        source=Source.PORT,
        kind=kind,
        container=target.container,
        observed={
            "host": target.host,
            "host_port": target.host_port,
            "container_port": target.container_port,
            **observed,
        },
    )
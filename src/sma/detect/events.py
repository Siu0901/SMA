import asyncio
import logging
import time
from collections import defaultdict, deque
from typing import Any

from sma.detect.base import OnIncident
from sma.models import CheckResult, Incident, Kind, Source
from sma.runtime.docker import DockerClient

log = logging.getLogger(__name__)

# kill 사건 뒤 이 시간 안에 죽으면 사람이 멈춘 것으로 침
MANUAL_STOP_WINDOW_S = 60.0
RECONNECT_DELAY_S = 5.0


class EventDetector:
    def __init__(
        self,
        docker: DockerClient,
        on_incident: OnIncident,
        restart_loop_count: int = 3,
        restart_loop_window_s: float = 300.0,
    ) -> None:
        self._docker = docker
        self._on_incident = on_incident
        self._loop_count = restart_loop_count
        self._loop_window_s = restart_loop_window_s
        self._killed_at: dict[str, float] = {}  # 컨테이너 → 마지막 kill 사건 시각
        self._oomed: set[str] = set()  # 메모리 초과 사건이 온 컨테이너
        self._deaths: dict[str, deque[float]] = defaultdict(deque)  # 컨테이너 → 최근 죽은 시각들


    async def run(self) -> None:
        """끝없이 듣는다. 도커와 연결이 끊기면 5초 뒤 다시 붙음 """
        while True:
            try:
                async for event in self._docker.events():
                    incident = self.handle(event)
                    if incident is not None:
                        await self._on_incident(incident)
                log.warning("도커 사건 연결이 끊겼다. 다시 붙는다")
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("도커 사건을 듣다가 오류가 났다. 다시 붙는다")
            await asyncio.sleep(RECONNECT_DELAY_S)


    def handle(self, event: dict[str, Any], now: float | None = None) -> Incident | None:
        now = time.monotonic() if now is None else now
        action: str = event.get("Action", "")
        attrs: dict[str, str] = event.get("Actor", {}).get("Attributes", {})
        name = attrs.get("name")
        if name is None:
            return None

        if action == "kill":
            self._killed_at[name] = now
        elif action == "oom":
            self._oomed.add(name)
        elif action == "destroy":
            self._killed_at.pop(name, None)
            self._oomed.discard(name)
            self._deaths.pop(name, None)
        elif action == "die":
            return self._on_die(name, attrs, now)
        elif action == "health_status: unhealthy":
            return Incident(source=Source.DOCKER_EVENT, kind=Kind.UNHEALTHY, container=name)
        return None


    def _on_die(self, name: str, attrs: dict[str, str], now: float) -> Incident | None:
        exit_code = int(attrs.get("exitCode", "0"))
        oomed = name in self._oomed
        self._oomed.discard(name)
        killed_at = self._killed_at.pop(name, None)

        if oomed:
            return self._incident(Kind.OOM, name, exit_code=exit_code)
        if killed_at is not None and now - killed_at <= MANUAL_STOP_WINDOW_S:
            return None  # 사람이 docker stop / kill / restart 로 멈춘 것
        if exit_code == 0:
            return None  # 할 일을 끝내고 정상 종료

        deaths = self._deaths[name]
        deaths.append(now)
        while deaths and now - deaths[0] > self._loop_window_s:
            deaths.popleft()
        if len(deaths) >= self._loop_count:
            return self._incident(
                Kind.RESTART_LOOP,
                name,
                exit_code=exit_code,
                deaths=len(deaths),
                window_s=self._loop_window_s,
            )
        return self._incident(Kind.DIED, name, exit_code=exit_code)


    @staticmethod
    def _incident(kind: Kind, name: str, **observed: Any) -> Incident:
        return Incident(source=Source.DOCKER_EVENT, kind=kind, container=name, observed=observed)


    async def check(self, incident: Incident) -> CheckResult:
        assert incident.container is not None
        info = await self._docker.inspect(incident.container)
        if info is None:
            return CheckResult(ok=False, observed={"status": "removed"})
        state = info["State"]
        health = state.get("Health", {}).get("Status")  # 헬스체크가 없는 컨테이너면 None
        observed = {
            "status": state["Status"],
            "health": health,
            "exit_code": state["ExitCode"],
            "oom_killed": state["OOMKilled"],
            "started_at": state["StartedAt"],
        }
        # 헬스체크가 있으면 healthy 가 될 때까지 기다린다. 켜지는 중(starting)은 아직 정상이 아니다
        ok = state["Status"] == "running" and health in (None, "healthy")
        return CheckResult(ok=ok, observed=observed)
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from sma.models import Incident, Kind, Outcome
from sma.notify import Notifier
from sma.store.incidents import IncidentStore

log = logging.getLogger(__name__)


Handler = Callable[[Incident], Awaitable[None]]


class Dispatcher:
    def __init__(
        self,
        incidents: IncidentStore,
        notifier: Notifier,
        handler: Handler,
        repeat_suppress_s: float = 600.0,
    ) -> None:
        self._incidents = incidents
        self._notifier = notifier
        self._handler = handler
        self._repeat_suppress_s = repeat_suppress_s
        self._queue: asyncio.Queue[tuple[Incident, asyncio.Future[bool]]] = asyncio.Queue()
        self._running: set[asyncio.Task[None]] = set()
        self._last_seen: dict[tuple[str | None, Kind], float] = {}  # (컨테이너, 종류) → 받은 시각


    async def submit(self, incident: Incident) -> bool:
        """ 받아서 처리를 시작했으면 True, 중복이라 넘겼으면 False """
        accepted: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._queue.put_nowait((incident, accepted))
        return await accepted


    async def decide(self, incident_id: str, *, approved: bool) -> bool:
        """ 승인 요청에 대한 답을 적고 사건을 이어 간다. 이미 정해졌거나 기한이 지났으면 False """
        action = await self._incidents.get_action(incident_id)
        if action is None or not await self._incidents.decide_action(action.id, approved=approved):
            return False
        await self.resume(incident_id)
        return True


    async def resume(self, incident_id: str) -> None:
        """ 멈춰 있던 사건을 이어 간다. 이미 닫힌 사건이면 아무것도 하지 않는다 """
        incident = await self._incidents.get(incident_id)
        if incident is not None and incident.status == "active":
            self._start(incident)


    async def run(self) -> None:
        """ 계속 사건 처리하는거 """
        try:
            # 처리하다가 프로그램이 꺼진 사건. 남겨 두면 그 컨테이너의 새 사건이 버려진다
            for unfinished in await self._incidents.list_active():
                self._start(unfinished)
            while True:
                incident, accepted = await self._queue.get()
                try:
                    accepted.set_result(await self._accept(incident))
                except Exception:
                    log.exception("사건을 받다가 오류가 났다: %s", incident.id)
                    accepted.set_result(False)
        finally:
            for task in self._running:
                task.cancel()
            await asyncio.gather(*self._running, return_exceptions=True)


    async def _accept(self, incident: Incident) -> bool:
        if self._is_repeat(incident):
            log.info("방금 다룬 사건이라 넘긴다: %s %s", incident.container, incident.kind)
            return False
        if not await self._incidents.create(incident):
            log.info("진행 중인 사건이 있어 넘긴다: %s %s", incident.container, incident.kind)
            return False

        self._start(incident)
        return True


    def _start(self, incident: Incident) -> None:
        # 실제로 받은 것만 적는다. 넘긴 것까지 적으면 그 사건은 나중에도 계속 걸러진다
        self._last_seen[(incident.container, incident.kind)] = time.monotonic()
        log.info("사건 시작: %s %s %s", incident.id, incident.container, incident.kind)
        task = asyncio.create_task(self._handle(incident))
        self._running.add(task)
        task.add_done_callback(self._running.discard)


    def _is_repeat(self, incident: Incident) -> bool:
        last = self._last_seen.get((incident.container, incident.kind))
        return last is not None and time.monotonic() - last < self._repeat_suppress_s


    async def _handle(self, incident: Incident) -> None:
        try:
            await self._handler(incident)
            record = await self._incidents.get(incident.id)
            if record is not None and record.outcome == Outcome.RECOVERED:
                # 고쳤다고 알렸다. 곧바로 또 죽으면 반복이 아니라 새 사건으로 다뤄야 한다
                self._last_seen.pop((incident.container, incident.kind), None)
        except asyncio.CancelledError:
            raise  # 프로세스가 꺼지는 중. 사건은 진행 중으로 남겨 다음에 이어 간다
        except Exception:
            log.exception("사건을 처리하다가 오류가 났다: %s", incident.id)
            await self._incidents.close(incident.id, Outcome.HANDED_OFF)
            try:
                await self._notifier.report(
                    f"⚠️ {describe(incident)}\n"
                    "처리하다가 오류가 나서 멈췄습니다. 직접 확인이 필요합니다.",
                    incident.id,
                )
            except Exception:
                log.exception("오류 알림도 보내지 못했다: %s", incident.id)


def describe(incident: Incident) -> str:
    target = f"`{incident.container}` 컨테이너" if incident.container else "서버"
    o = incident.observed
    match incident.kind:
        case Kind.DIED:
            return f"{target}가 오류로 종료됐습니다 (종료 코드 {o.get('exit_code')})"
        case Kind.OOM:
            return f"{target}가 메모리 초과로 종료됐습니다"
        case Kind.RESTART_LOOP:
            return f"{target}가 재시작을 반복하고 있습니다 ({o.get('deaths')}회)"
        case Kind.UNHEALTHY:
            return f"{target}의 헬스체크가 실패하고 있습니다"
        case Kind.DISK:
            return f"{target}의 디스크가 부족합니다 (`{o.get('path')}` {o.get('percent')}% 사용)"
        case Kind.MEMORY:
            return f"{target}의 메모리가 부족합니다 ({o.get('percent')}% 사용)"
        case Kind.PORT_DOWN:
            return f"{target}의 {o.get('container_port')}번 포트가 응답하지 않습니다"
        case Kind.PORT_SLOW:
            return (
                f"{target}의 {o.get('container_port')}번 포트 응답이 평소보다 느립니다 "
                f"({o.get('ms')}ms, 평소 {o.get('usual_ms')}ms)"
            )
        case Kind.GPU_LOST:
            return f"{target}에서 GPU가 보이지 않습니다"
        case Kind.MODEL_ON_CPU:
            return f"{target}의 모델이 CPU에서 돌고 있습니다"

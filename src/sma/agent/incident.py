import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from weakref import WeakValueDictionary

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from sma import policy
from sma.actions.restart import restart
from sma.agent.evidence import collect
from sma.agent.format import format_acting, format_action, format_conclusion
from sma.agent.prompts import ASSESS_PROMPT
from sma.agent.state import IncidentState
from sma.agent.verify import verify
from sma.recovery import Check
from sma.dispatch import describe
from sma.llm import Llm, LlmError
from sma.models import (
    Action,
    ActionResult,
    ActionStatus,
    Conclusion,
    Incident,
    Outcome,
    Source,
    Stage,
    now_utc,
)
from sma.notify import Notifier
from sma.runtime.docker import DockerClient
from sma.store.incidents import ActionRecord, IncidentStore

log = logging.getLogger(__name__)

# 지금 실행할 수 있는 조치. 여기 없는 조치는 승인을 요청하지 않고 제안만 보낸다
_ACTIONS: dict[Action, Callable[[DockerClient, str], Awaitable[ActionResult]]] = {
    Action.RESTART: restart,
}

# 조치를 실행하지 않고 끝난 사건의 결과
_OUTCOMES = {
    ActionStatus.REJECTED: Outcome.REJECTED,
    ActionStatus.EXPIRED: Outcome.EXPIRED,
    ActionStatus.BLOCKED: Outcome.BLOCKED,
}


class IncidentAgent:
    def __init__(
        self,
        incidents: IncidentStore,
        notifier: Notifier,
        docker: DockerClient,
        llm: Llm,
        checkpointer: BaseCheckpointSaver[str],
        checks: Mapping[Source, Check],
        action_cooldown_s: float,
        approval_timeout_s: float,
        secrets: Iterable[str] = (),
    ) -> None:
        self._incidents = incidents
        self._notifier = notifier
        self._docker = docker
        self._llm = llm
        self._checks = checks  # 사건을 만든 곳(source) → 그 감지기의 확인 함수
        self._action_cooldown_s = action_cooldown_s
        self._approval_timeout_s = approval_timeout_s
        self._secrets = list(secrets)
        self._acting = asyncio.Lock()  # 조치는 한 번에 하나만 실행한다
        # 사건 번호 → 잠금. 쓰는 곳이 없어지면 저절로 지워진다
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

        graph = StateGraph(IncidentState)
        graph.add_node("collect", self._collect)
        graph.add_node("assess", self._assess)
        graph.add_node("check_policy", self._check_policy)
        graph.add_node("report", self._report)
        graph.add_node("request_approval", self._request_approval)
        graph.add_node("wait_approval", self._wait_approval)
        graph.add_node("act", self._act)
        graph.add_node("verify", self._verify)
        graph.add_node("report_action", self._report_action)

        graph.add_edge(START, "collect")
        graph.add_edge("collect", "assess")
        graph.add_edge("assess", "check_policy")
        graph.add_conditional_edges(
            "check_policy", self._after_policy, ["request_approval", "report"]
        )
        graph.add_edge("report", END)
        graph.add_edge("request_approval", "wait_approval")
        graph.add_conditional_edges(
            "wait_approval", self._after_approval, ["act", "report_action"]
        )
        graph.add_conditional_edges("act", self._after_act, ["verify", "report_action"])
        graph.add_edge("verify", "report_action")
        graph.add_edge("report_action", END)
        self._graph = graph.compile(checkpointer=checkpointer)


    async def handle(self, incident: Incident) -> None:
        """
        사건을 갈 수 있는 데까지 진행한다. 끝나거나 승인을 기다려야 하면 돌아온다.
        처음이면 시작하고, 하던 사건이면 멈춘 곳부터 이어 가므로 여러 번 불러도 된다
        """
        async with self._locks.setdefault(incident.id, asyncio.Lock()):
            config: RunnableConfig = {"configurable": {"thread_id": incident.id}}
            saved = await self._graph.aget_state(config)
            if saved.created_at is None:
                await self._notifier.report(
                    f"🔴 {describe(incident)}\n원인을 파악하고 있습니다.", incident.id
                )
                # DB 에서 읽은 IncidentRecord 도 들어온다. 저장할 것은 Incident 의 칸뿐이다
                start = Incident.model_validate(incident.model_dump())
                await self._graph.ainvoke({"incident": start}, config)
            elif saved.interrupts:
                action = await self._incidents.get_action(incident.id)
                if action is not None and action.status != ActionStatus.AWAITING:
                    await self._graph.ainvoke(Command(resume=True), config)
            elif saved.next:
                log.info("하던 사건을 이어 간다: %s %s", incident.id, saved.next)
                await self._graph.ainvoke(None, config)


    async def _collect(self, state: IncidentState) -> dict[str, Any]:
        return {"evidence": await collect(state["incident"], self._docker, self._secrets)}


    async def _assess(self, state: IncidentState) -> dict[str, Any]:
        incident = state["incident"]
        try:
            conclusion = await self._llm.ask(
                Conclusion,
                incident_id=incident.id,
                purpose="assess",
                system=ASSESS_PROMPT,
                prompt=state["evidence"],
            )
        except LlmError as e:
            log.warning("1차 파악에 실패했다: %s %s", incident.id, e)
            return {"conclusion": None}
        await self._incidents.set_conclusion(incident.id, conclusion.model_dump(mode="json"))
        return {"conclusion": conclusion}


    async def _check_policy(self, state: IncidentState) -> dict[str, Any]:
        incident, conclusion = state["incident"], state["conclusion"]
        if conclusion is None or not conclusion.proposes_action:
            return {"blocked": None}
        blocked = await self._blocked_reason(conclusion)
        if blocked:
            log.info("조치를 막았다: %s %s", incident.id, blocked)
        return {"blocked": blocked}


    async def _blocked_reason(self, conclusion: Conclusion) -> str | None:
        try:
            containers = {c.name for c in await self._docker.list_containers()}
        except Exception:
            # 여기서 멈추면 이미 알아낸 원인도 보고하지 못한다
            log.exception("컨테이너 목록을 읽지 못했다")
            return "컨테이너 목록을 읽지 못해 대상이 있는지 확인하지 못했습니다."

        target = conclusion.target
        last = await self._incidents.last_action_at(target) if target else None
        return policy.check(conclusion, containers, last, now_utc(), self._action_cooldown_s)


    @staticmethod
    def _after_policy(state: IncidentState) -> str:
        conclusion = state["conclusion"]
        if conclusion is None or not conclusion.proposes_action or state["blocked"]:
            return "report"
        return "request_approval" if conclusion.action in _ACTIONS else "report"


    async def _report(self, state: IncidentState) -> dict[str, Any]:
        incident, conclusion, blocked = state["incident"], state["conclusion"], state["blocked"]
        await self._notifier.report(format_conclusion(incident, conclusion, blocked), incident.id)
        if conclusion is None or conclusion.needs_investigation:
            outcome = Outcome.UNKNOWN_CAUSE
        elif blocked:
            outcome = Outcome.BLOCKED
        else:
            outcome = Outcome.REPORTED_ONLY
        await self._incidents.close(incident.id, outcome)
        return {}


    async def _request_approval(self, state: IncidentState) -> dict[str, Any]:
        incident, conclusion = state["incident"], state["conclusion"]
        assert conclusion is not None and conclusion.target is not None  # check_policy 가 걸렀다
        action = await self._incidents.request_action(
            incident.id, conclusion.action, conclusion.target, self._approval_timeout_s
        )
        await self._incidents.set_stage(incident.id, Stage.AWAITING_APPROVAL)
        # 보낸 직후 프로그램이 꺼져 이 단계를 다시 실행하는 것이면 또 보내지 않는다
        if action.discord_message_id is None:
            text = format_conclusion(
                incident, conclusion, approval_timeout_s=self._approval_timeout_s
            )
            message_id = await self._notifier.request_approval(text, incident.id)
            await self._incidents.set_action_message(action.id, message_id)
        return {}


    async def _wait_approval(self, state: IncidentState) -> dict[str, Any]:
        interrupt("승인 대기")
        action = await self._get_action(state)
        return {"approved": action.status == ActionStatus.APPROVED}


    @staticmethod
    def _after_approval(state: IncidentState) -> str:
        return "act" if state["approved"] else "report_action"


    async def _act(self, state: IncidentState) -> dict[str, Any]:
        conclusion = state["conclusion"]
        assert conclusion is not None
        async with self._acting:
            action = await self._get_action(state)
            if action.status == ActionStatus.APPROVED:
                await self._execute(action, conclusion)
            elif action.status == ActionStatus.RUNNING:
                # 실행하던 중에 프로그램이 꺼졌다. 끝났는지 알 수 없으므로 다시 실행하지 않는다
                lost = ActionResult(
                    action=action.kind,
                    target=action.container,
                    ok=False,
                    duration_s=0,
                    error="실행하던 중에 프로그램이 꺼져 결과를 알 수 없습니다.",
                )
                await self._incidents.finish_action(action.id, lost)
        return {}


    async def _after_act(self, state: IncidentState) -> str:
        action = await self._get_action(state)
        return "verify" if action.status == ActionStatus.SUCCEEDED else "report_action"


    async def _execute(self, action: ActionRecord, conclusion: Conclusion) -> None:
        # 승인을 기다리는 동안 컨테이너가 지워졌거나, 다른 사건이 먼저 조치했을 수 있다
        blocked = await self._blocked_reason(conclusion)
        if blocked:
            await self._incidents.block_action(action.id, blocked)
            return
        if not await self._incidents.start_action(action.id):
            return
        await self._incidents.set_stage(action.incident_id, Stage.ACTING)
        try:
            await self._notifier.report(format_acting(action), action.incident_id)
        except Exception:
            log.exception("조치 시작 알림을 보내지 못했다: %s", action.incident_id)
        result = await _ACTIONS[action.kind](self._docker, action.container)
        await self._incidents.finish_action(action.id, result)


    async def _verify(self, state: IncidentState) -> dict[str, Any]:
        incident = state["incident"]
        await self._incidents.set_stage(incident.id, Stage.VERIFYING)
        result = await verify(self._checks[incident.source], incident)
        log.info("조치 후 확인: %s 정상=%s %s", incident.id, result.ok, result.observed)
        return {"verified": result}


    async def _report_action(self, state: IncidentState) -> dict[str, Any]:
        action = await self._get_action(state)
        verified = state.get("verified")
        if action.status == ActionStatus.EXPIRED and action.discord_message_id is not None:
            await self._notifier.close_approval(action.discord_message_id)
        text = format_action(action, state["incident"], verified)
        await self._notifier.report(text, action.incident_id)
        if verified is not None and verified.ok:
            outcome = Outcome.RECOVERED
        else:
            outcome = _OUTCOMES.get(action.status, Outcome.HANDED_OFF)
        await self._incidents.close(action.incident_id, outcome)
        return {}


    async def _get_action(self, state: IncidentState) -> ActionRecord:
        action = await self._incidents.get_action(state["incident"].id)
        assert action is not None  # request_approval 이 적었다
        return action
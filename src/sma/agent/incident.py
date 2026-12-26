import logging
from collections.abc import Iterable
from typing import Any

from langgraph.graph import END, START, StateGraph

from sma import policy
from sma.agent.evidence import collect
from sma.agent.format import format_conclusion
from sma.agent.prompts import ASSESS_PROMPT
from sma.agent.state import IncidentState
from sma.dispatch import describe
from sma.llm import Llm, LlmError
from sma.models import Conclusion, Incident, Outcome, now_utc
from sma.notify import Notifier
from sma.runtime.docker import DockerClient
from sma.store.incidents import IncidentStore

log = logging.getLogger(__name__)


class IncidentAgent:
    def __init__(
        self,
        incidents: IncidentStore,
        notifier: Notifier,
        docker: DockerClient,
        llm: Llm,
        action_cooldown_s: float,
        secrets: Iterable[str] = (),
    ) -> None:
        self._incidents = incidents
        self._notifier = notifier
        self._docker = docker
        self._llm = llm
        self._action_cooldown_s = action_cooldown_s
        self._secrets = list(secrets)

        graph = StateGraph(IncidentState)
        graph.add_node("collect", self._collect)
        graph.add_node("assess", self._assess)
        graph.add_node("check_policy", self._check_policy)
        graph.add_node("report", self._report)
        graph.add_edge(START, "collect")
        graph.add_edge("collect", "assess")
        graph.add_edge("assess", "check_policy")
        graph.add_edge("check_policy", "report")
        graph.add_edge("report", END)
        self._graph = graph.compile()


    async def handle(self, incident: Incident) -> None:
        await self._notifier.report(
            f"🔴 {describe(incident)}\n원인을 파악하고 있습니다.", incident.id
        )
        await self._graph.ainvoke({"incident": incident})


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

        try:
            containers = {c.name for c in await self._docker.list_containers()}
        except Exception:
            # 여기서 멈추면 이미 알아낸 원인도 보고하지 못한다
            log.exception("컨테이너 목록을 읽지 못했다: %s", incident.id)
            return {"blocked": "컨테이너 목록을 읽지 못해 대상이 있는지 확인하지 못했습니다."}

        target = conclusion.target
        last = await self._incidents.last_action_at(target) if target else None
        blocked = policy.check(conclusion, containers, last, now_utc(), self._action_cooldown_s)
        if blocked:
            log.info("조치를 막았다: %s %s", incident.id, blocked)
        return {"blocked": blocked}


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
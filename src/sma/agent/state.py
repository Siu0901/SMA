from typing import Annotated, NotRequired, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from sma.models import Action, CheckResult, Conclusion, Incident, Kind, Source

# 그래프 상태에 들어가는 우리 타입. 저장 파일에서 이 타입들만 되살리게 한다
SAVED_TYPES = (Incident, Source, Kind, Conclusion, Action, CheckResult)


class IncidentState(TypedDict):
    incident: Incident
    # LLM 과 나눈 대화. collect 가 시작하고 investigate, run_tools, follow_up 이 뒤에 덧붙인다
    messages: NotRequired[Annotated[list[AnyMessage], add_messages]]
    conclusion: NotRequired[Conclusion | None]  # conclude 가 채운다. LLM 호출에 실패했으면 None
    blocked: NotRequired[str | None]  # check_policy 가 채운다. 조치를 막은 이유. 막지 않았으면 None
    approved: NotRequired[bool]  # wait_approval 이 채운다
    verified: NotRequired[CheckResult]  # verify 가 채운다. 조치를 실행하지 못했으면 없다
    leftover: NotRequired[bool]  # settle 이 채운다. 옛 컨테이너를 지우지 못해 남아 있으면 True
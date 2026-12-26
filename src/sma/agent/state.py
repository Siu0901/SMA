from typing import NotRequired, TypedDict

from sma.models import Conclusion, Incident


class IncidentState(TypedDict):
    incident: Incident
    evidence: NotRequired[str]  # collect 가 채운다
    conclusion: NotRequired[Conclusion | None]  # assess 가 채운다. LLM 호출에 실패했으면 None
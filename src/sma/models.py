from datetime import UTC, datetime
from enum import StrEnum
from secrets import token_hex
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Source(StrEnum):
    """ 사건을 누가 시작했는가. incidents.source 에 들어가는 값 """
    DOCKER_EVENT = "docker_event"
    RESOURCE = "resource"
    PORT = "port"
    GPU = "gpu"
    SCHEDULE = "schedule"
    USER = "user"


class Kind(StrEnum):
    """ 무슨 사건인가. incidents.kind 에 들어가는 값 """
    DIED = "died"
    OOM = "oom"
    RESTART_LOOP = "restart_loop"
    UNHEALTHY = "unhealthy"
    DISK = "disk"
    MEMORY = "memory"
    PORT_DOWN = "port_down"
    PORT_SLOW = "port_slow"
    GPU_LOST = "gpu_lost"
    MODEL_ON_CPU = "model_on_cpu"
    MANUAL = "manual"


def now_utc() -> datetime:
    return datetime.now(UTC)


def new_incident_id() -> str:
    """ 사건 번호 생성하는거 """
    return f"inc_{now_utc():%Y%m%d_%H%M%S}_{token_hex(2)}"


class Incident(BaseModel):
    """ 사건 하나. 감지기, 정기 실행&대화가 만들어 배차에 넘긴다 """

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=new_incident_id)
    source: Source
    kind: Kind
    container: str | None = None  # 서버 전체 문제면 None
    observed: dict[str, Any] = Field(default_factory=dict)  # 감지 당시 관찰값
    detected_at: datetime = Field(default_factory=now_utc)


class CheckResult(BaseModel):
    """ 감지 항목을 한 번 확인한 결과 """

    model_config = ConfigDict(frozen=True)

    ok: bool
    observed: dict[str, Any] = Field(default_factory=dict)


class Stage(StrEnum):
    """ 진행 중인 사건이 지금 어디에 있는가. incidents.stage 에 들어가는 값 """

    DIAGNOSING = "diagnosing"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTING = "acting"
    VERIFYING = "verifying"


class Outcome(StrEnum):
    """ 사건이 어떻게 끝났는가. incidents.outcome 에 들어가는 값 """

    RECOVERED = "recovered"
    NO_ISSUE = "no_issue"
    REPORTED_ONLY = "reported_only"
    REJECTED = "rejected"
    EXPIRED = "expired"
    BLOCKED = "blocked"
    UNKNOWN_CAUSE = "unknown_cause"
    HANDED_OFF = "handed_off"
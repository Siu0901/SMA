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


def now_utc() -> datetime:
    return datetime.now(UTC)


def new_incident_id() -> str:
    """ 사건 번호 생성하는거 """
    return f"inc_{now_utc():%Y%m%d_%H%M%S}_{token_hex(2)}"


class Incident(BaseModel):
    """ 사건 하나. 감지기가 만들어 배차에 넘긴다 """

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
    INVESTIGATING = "investigating"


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


# 클래스 설명글 llm이 보는 용임
class Action(StrEnum):
    """ 제안할 수 있는 조치 """

    NONE = "none"
    RESTART = "restart"
    RECREATE = "recreate"
    REBUILD = "rebuild"


class ActionStatus(StrEnum):
    """ 조치가 지금 어디까지 갔는가. actions.status 에 들어가는 값 """

    AWAITING = "awaiting"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    BLOCKED = "blocked"  # 승인은 받았지만 실행 직전 검사에서 막혔다
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class Conclusion(BaseModel):
    """ 장애 진단 결과 """

    model_config = ConfigDict(frozen=True)

    # LLM 은 위에서부터 채운다. 근거와 원인을 먼저 적고 조치를 나중에 고르게 이 순서로 둔다
    evidence: list[str] = Field(description="판단의 근거. 자료에 있는 줄이나 값을 그대로 옮긴다")
    cause: str = Field(description="원인 설명. 세 문장 이내")
    needs_investigation: bool = Field(
        description="이 자료만으로 어떻게 고칠지 정할 수 없어 서버를 더 조사해야 하면 true"
    )
    action: Action = Field(description="제안할 조치")
    target: str | None = Field(description="조치할 컨테이너 이름. 조치가 none 이면 null")
    downtime: str | None = Field(
        description="조치하는 동안 멈추는 것과 예상 시간. 조치가 none 이면 null"
    )
    manual_fix: str | None = Field(description="사람이 직접 해야 하는 일. 없으면 null")

    @property
    def proposes_action(self) -> bool:
        """ 실행할 조치를 제안했는가 """
        return not self.needs_investigation and self.action != Action.NONE


class Finding(BaseModel):
    """ 서버를 조사한 결과 """

    model_config = ConfigDict(frozen=True)

    evidence: list[str] = Field(
        description="원인을 보여 주는 줄이나 값. 조사 기록에서 그대로 옮긴다"
    )
    cause: str = Field(
        description="원인 설명. 세 문장 이내. 못 찾았으면 확인한 것과 아직 모르는 것"
    )
    found: bool = Field(description="근거를 대고 원인을 말할 수 있으면 true. 추측뿐이면 false")
    manual_fix: str | None = Field(description="사람이 직접 해야 하는 일. 없으면 null")


class ActionResult(BaseModel):
    """ 조치를 실행한 결과 """

    model_config = ConfigDict(frozen=True)

    action: Action
    target: str
    ok: bool
    duration_s: float
    error: str | None = None
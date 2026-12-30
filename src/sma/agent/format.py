from sma.dispatch import describe
from sma.store.incidents import ActionRecord
from sma.models import Action, ActionStatus, CheckResult, Conclusion, Incident, Kind, Finding

EVIDENCE_LINES = 5
EVIDENCE_CHARS = 200  # 근거 한 줄의 최대 길이

_INVESTIGATING = "서버를 더 조사해서 알려 드리겠습니다. 몇 분 걸릴 수 있습니다."

_ACTION_NAMES = {
    Action.RESTART: "재시작",
    Action.RECREATE: "재생성",
    Action.REBUILD: "다시 빌드",
}


def format_conclusion(
    incident: Incident,
    conclusion: Conclusion | None,
    blocked: str | None = None,
    approval_timeout_s: float | None = None,  # 승인을 요청하는 글이면 답을 기다리는 시간
) -> str:
    title = f"🔍 진단 결과: {describe(incident)}"
    if conclusion is None:
        return f"{title}\n\nLLM 을 부르지 못해 원인을 파악하지 못했습니다. 직접 확인이 필요합니다."

    parts = [title, f"**{'원인' if conclusion.found else '알아낸 것'}**\n{conclusion.cause}"]
    if conclusion.evidence:
        parts.append(f"**근거**\n{_code_block(conclusion.evidence)}")
    if blocked:
        name = _ACTION_NAMES[conclusion.action]
        parts.append(f"**진행하지 않은 조치**\n{name}: {blocked}\n직접 확인이 필요합니다.")
    elif conclusion.proposes_action:
        parts.append(f"**제안하는 조치**\n{_proposal(conclusion, approval_timeout_s)}")
    if conclusion.manual_fix:
        parts.append(f"**직접 하실 일**\n{conclusion.manual_fix}")
    if not conclusion.found and not conclusion.proposes_action:
        parts.append("원인을 확실히 찾지 못했습니다. 직접 확인이 필요합니다.")
    return "\n\n".join(parts)


def format_acting(action: ActionRecord) -> str:
    return (
        f"🔧 `{action.container}` 컨테이너 {_ACTION_NAMES[action.kind]}: 진행하고 있습니다\n"
        "끝나면 정상인지 확인해서 알려 드리겠습니다. 보통 30초, 길면 2분 넘게 걸립니다."
    )


def format_action(
    action: ActionRecord,
    incident: Incident,
    verified: CheckResult | None = None,  # 조치 후 확인한 결과. 실행하지 못했으면 None
    leftover: bool = False,  # 재생성한 뒤 옛 컨테이너를 지우지 못했는가
) -> str:
    """ 조치가 어떻게 끝났는지 알리는 글 """
    name = f"`{action.container}` 컨테이너 {_ACTION_NAMES[action.kind]}"
    match action.status:
        case ActionStatus.SUCCEEDED if verified is not None and verified.ok:
            text = f"✅ {name}: 정상으로 돌아왔습니다\n해결된 문제: {describe(incident)}"
            if leftover:
                text += (
                    f"\n\n옛 컨테이너를 지우지 못했습니다. `{action.container}-old-` 로 시작하는 "
                    "컨테이너를 직접 지워 주세요."
                )
            return text
        case ActionStatus.SUCCEEDED:
            seen = _describe_check(incident, verified)
            return (
                f"⚠️ {name}: 실행했지만 해결되지 않았습니다\n\n"
                f"**지금 상태**\n{seen}\n\n{_INVESTIGATING}"
            )
        case ActionStatus.ROLLED_BACK if verified is not None:
            seen = _describe_check(incident, verified)
            return (
                f"⚠️ {name}: 실행했지만 해결되지 않아 되돌렸습니다\n\n"
                f"**되돌리기 전 상태**\n{seen}\n\n"
                f"지금은 원래 컨테이너입니다. {_INVESTIGATING}"
            )
        case ActionStatus.ROLLED_BACK:
            return (
                f"⚠️ {name}: 실패해서 되돌렸습니다\n{action.error}\n\n"
                f"지금은 원래 컨테이너입니다. {_INVESTIGATING}"
            )
        case ActionStatus.REJECTED:
            return f"🔧 {name}: 거절하셔서 실행하지 않았습니다"
        case ActionStatus.EXPIRED:
            return f"🔧 {name}: 기한까지 답이 없어 실행하지 않았습니다"
        case ActionStatus.BLOCKED:
            return f"⚠️ {name}: 실행하지 않았습니다\n{action.error}"
        case _:
            return f"⚠️ {name}: 실패했습니다\n{action.error}\n\n{_INVESTIGATING}"


def format_finding(incident: Incident, finding: Finding | None) -> str:
    """ 2차 조사 결과를 알리는 글 """
    title = f"🔍 조사 결과: {describe(incident)}"
    if finding is None:
        return f"{title}\n\nLLM 을 부르지 못해 조사를 마치지 못했습니다. 직접 확인이 필요합니다."

    parts = [title, f"**{'원인' if finding.found else '알아낸 것'}**\n{finding.cause}"]
    if finding.evidence:
        parts.append(f"**근거**\n{_code_block(finding.evidence)}")
    if finding.manual_fix:
        parts.append(f"**직접 하실 일**\n{finding.manual_fix}")
    if not finding.found:
        parts.append("원인을 확실히 찾지 못했습니다. 직접 확인이 필요합니다.")
    return "\n\n".join(parts)


def _describe_check(incident: Incident, verified: CheckResult | None) -> str:
    """ 조치한 뒤에도 정상이 아닌 대상이 지금 어떤 상태인지 """
    seen = verified.observed if verified is not None else {}
    if not seen:
        return "상태를 읽지 못했습니다."
    if incident.kind in (Kind.PORT_DOWN, Kind.PORT_SLOW):
        port = f"`{incident.container}` 컨테이너의 {incident.observed.get('container_port')}번 포트"
        if seen.get("ms") is None:
            return f"{port}가 응답하지 않습니다."
        return f"{port}의 응답이 {seen['ms']}ms 걸립니다."
    if "percent" in seen:
        return f"사용률이 {seen['percent']}%입니다."

    name = f"`{incident.container}` 컨테이너"
    match seen.get("status"), seen.get("health"):
        case "removed", _:
            return f"{name}가 서버에 없습니다."
        case "running", "starting":
            return f"{name}가 켜졌지만 아직 준비가 끝나지 않았습니다."
        case "running", "unhealthy":
            return f"{name}가 켜졌지만 헬스체크가 실패하고 있습니다."
        case ("running" | "restarting"), _:
            return f"{name}가 켜졌다 꺼지기를 반복하고 있습니다."
        case _:
            return f"{name}가 꺼져 있습니다 (종료 코드 {seen.get('exit_code')})."


def _proposal(conclusion: Conclusion, approval_timeout_s: float | None) -> str:
    lines = [f"`{conclusion.target}` 컨테이너 {_ACTION_NAMES[conclusion.action]}"]
    if conclusion.downtime:
        lines.append(f"멈추는 것: {conclusion.downtime}")
    if conclusion.action == Action.RECREATE:
        lines.append("사라지는 것: 볼륨이 아니라 컨테이너 안에만 저장된 파일")
    if approval_timeout_s is None:
        lines.append("아직 제가 실행할 수는 없어 직접 하셔야 합니다.")
    else:
        lines.append(
            "승인하시면 제가 실행합니다. "
            f"{approval_timeout_s / 60:.0f}분 안에 답이 없으면 실행하지 않습니다."
        )
    return "\n".join(lines)


def _code_block(lines: list[str]) -> str:
    short = [line.replace("```", "'''")[:EVIDENCE_CHARS] for line in lines[:EVIDENCE_LINES]]
    return "```\n" + "\n".join(short) + "\n```"
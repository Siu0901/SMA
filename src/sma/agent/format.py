from sma.dispatch import describe
from sma.models import Action, Conclusion, Incident

EVIDENCE_LINES = 5
EVIDENCE_CHARS = 200  # 근거 한 줄의 최대 길이

_ACTION_NAMES = {
    Action.RESTART: "재시작",
    Action.RECREATE: "재생성",
    Action.REBUILD: "다시 빌드",
}


def format_conclusion(incident: Incident, conclusion: Conclusion | None, blocked: str | None = None) -> str:
    title = f"🔍 진단 결과: {describe(incident)}"
    if conclusion is None:
        return f"{title}\n\nLLM 을 부르지 못해 원인을 파악하지 못했습니다. 직접 확인이 필요합니다."

    parts = [title, f"**원인**\n{conclusion.cause}"]
    if conclusion.evidence:
        parts.append(f"**근거**\n{_code_block(conclusion.evidence)}")
    if conclusion.needs_investigation:
        parts.append("이 자료만으로는 어떻게 고칠지 정하지 못했습니다. 직접 확인이 필요합니다.")
    elif blocked:
        name = _ACTION_NAMES[conclusion.action]
        parts.append(f"**진행하지 않은 조치**\n{name}: {blocked}\n직접 확인이 필요합니다.")
    elif conclusion.proposes_action:
        parts.append(f"**제안하는 조치**\n{_proposal(conclusion)}")
    if conclusion.manual_fix:
        parts.append(f"**직접 하실 일**\n{conclusion.manual_fix}")
    return "\n\n".join(parts)


def _proposal(conclusion: Conclusion) -> str:
    lines = [f"`{conclusion.target}` 컨테이너 {_ACTION_NAMES[conclusion.action]}"]
    if conclusion.downtime:
        lines.append(f"멈추는 것: {conclusion.downtime}")
    lines.append("아직 제가 실행할 수는 없어 직접 하셔야 합니다.")
    return "\n".join(lines)


def _code_block(lines: list[str]) -> str:
    # 근거에 ``` 가 들어 있으면 코드 블록이 중간에 끝나 버린다
    short = [line.replace("```", "'''")[:EVIDENCE_CHARS] for line in lines[:EVIDENCE_LINES]]
    return "```\n" + "\n".join(short) + "\n```"
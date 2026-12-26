from collections.abc import Collection
from datetime import datetime

from sma.models import Conclusion


def check(
    conclusion: Conclusion,
    containers: Collection[str],
    last_action_at: datetime | None,
    now: datetime,
    cooldown_s: float,
) -> str | None:
    """ 제안한 조치를 진행해도 되는지 본다. 되면 None, 안 되면 그 이유 """
    target = conclusion.target
    if not target:
        return "어느 컨테이너에 할지 정해지지 않았습니다."
    if target not in containers:
        return f"`{target}` 컨테이너가 서버에 없습니다."
    if last_action_at is not None:
        passed_s = (now - last_action_at).total_seconds()
        if passed_s < cooldown_s:
            minutes = max(1, round(passed_s / 60))
            return f"`{target}` 컨테이너는 약 {minutes}분 전에 이미 조치했습니다."
    return None
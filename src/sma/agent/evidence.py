import asyncio
import json
import logging
import re
from pathlib import Path
from collections.abc import Awaitable, Iterable
from typing import Any

from sma.detect.resources import disk_paths, read_disk, read_memory
from sma.models import ActionStatus, CheckResult, Conclusion, Incident
from sma.store.incidents import ActionRecord
from sma.redact import redact
from sma.runtime.docker import DockerClient

log = logging.getLogger(__name__)

LOG_LINES = 200
LOG_CHARS = 10_000
HEALTH_CHARS = 500
CHANGED_FILES = 20  # 이미지와 달라진 파일을 종류마다 몇 개까지 적는가
READ_TIMEOUT_S = 15.0  # 자료 하나를 읽는 제한 시간

_ACTION_RESULTS = {
    ActionStatus.SUCCEEDED: "실행했지만 해결되지 않음",
    ActionStatus.FAILED: "실행하지 못함",
    ActionStatus.ROLLED_BACK: "해결되지 않아 원래 컨테이너로 되돌림",
}

# 도커가 로그 줄 앞에 붙이는 시각의 소수점 아래. 2026-12-23T01:02:03.123456789Z
_FRACTION = re.compile(r"(?m)^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.\d+Z")


async def collect(incident: Incident, docker: DockerClient, known: Iterable[str] = ()) -> str:
    sections: list[tuple[str, Awaitable[str]]] = [("사건", _incident(incident))]
    if incident.container is not None:
        sections.append(("컨테이너 상태", _container(docker, incident.container)))
        sections.append(("로그 끝부분", _logs(docker, incident.container)))
        sections.append(("이미지와 달라진 파일", _changes(docker, incident.container)))
    sections.append(("전체 컨테이너", _all_containers(docker)))
    sections.append(("서버 자원", _server()))

    secrets = list(known)
    texts = await asyncio.gather(*(_read(title, source) for title, source in sections))
    return "\n\n".join(
        f"## {title}\n{_tail(redact(text, secrets), LOG_CHARS)}"
        for (title, _), text in zip(sections, texts, strict=True)
    )


def opening(evidence: str, max_steps: int) -> str:
    """ 조사를 시작할 때 LLM 에 넘기는 글 """
    return f"{evidence}\n\n## 조사\n명령을 고를 기회는 {max_steps}번이다. 원인을 찾아라."


def follow_up(
    evidence: str,  # 조치한 뒤에 다시 모은 자료
    conclusion: Conclusion,
    action: ActionRecord,
    verified: CheckResult | None,
    max_steps: int,
) -> str:
    """ 조치로 해결되지 않았을 때 같은 대화에 덧붙이는 글 """
    result = {
        "조치": f"{action.container} {action.kind}",
        "결과": _ACTION_RESULTS.get(action.status, action.status),
        "오류": action.error or "없음",
        "조치 직후 상태": verified.observed if verified is not None else "확인하지 못함",
    }
    return "\n\n".join(
        [
            "조치를 실행했지만 해결되지 않았다. 아래 자료는 조치한 뒤에 다시 모은 것이다.",
            "## 앞의 진단\n" + _lines({"원인": conclusion.cause, "근거": conclusion.evidence}),
            "## 실행한 조치\n" + _lines(result),
            opening(evidence, max_steps),
        ]
    )


def brief(
    evidence: str,
    conclusion: Conclusion,
    max_steps: int,
    action: ActionRecord | None = None,  # 실행했지만 해결하지 못한 조치. 조치한 적이 없으면 None
    verified: CheckResult | None = None,
) -> str:
    """ 2차 조사를 시작할 때 LLM 에 넘기는 글. 자료와 1차 진단, 조치했으면 그 결과까지 """
    parts = [
        evidence,
        "## 1차 진단\n" + _lines({"원인": conclusion.cause, "근거": conclusion.evidence}),
    ]
    if action is not None:
        result = {
            "조치": f"{action.container} {action.kind}",
            "결과": _ACTION_RESULTS.get(action.status, action.status),
            "오류": action.error or "없음",
            "조치 직후 상태": verified.observed if verified is not None else "확인하지 못함",
        }
        parts.append("## 실행한 조치\n" + _lines(result))
    parts.append(f"## 조사\n명령을 고를 기회는 {max_steps}번이다. 원인을 찾아라.")
    return "\n\n".join(parts)


async def _read(title: str, source: Awaitable[str]) -> str:
    """ 자료 하나를 읽는다. 못 읽으면 그렇게 적고, 나머지 자료로 계속한다 """
    try:
        async with asyncio.timeout(READ_TIMEOUT_S):
            return await source
    except Exception as e:
        log.warning("자료를 읽지 못했다: %s", title, exc_info=True)
        return f"(읽지 못함: {type(e).__name__} {e})"


async def _incident(incident: Incident) -> str:
    return _lines(
        {
            "종류": incident.kind,
            "대상": incident.container or "서버 전체",
            "감지 시각": incident.detected_at.isoformat(timespec="seconds"),
            "관찰값": incident.observed,
        }
    )


async def _container(docker: DockerClient, name: str) -> str:
    info = await docker.inspect(name)
    if info is None:
        return "(컨테이너가 없음. 이미 지워졌다)"
    state, config, host = info["State"], info["Config"], info["HostConfig"]
    health = state.get("Health") or {}
    checks = health.get("Log") or []
    last_check = checks[-1]["Output"].strip()[:HEALTH_CHARS] if checks else ""
    command = " ".join([*(config.get("Entrypoint") or []), *(config.get("Cmd") or [])])
    mounts = [f"{m.get('Source')} -> {m['Destination']}" for m in info.get("Mounts") or []]
    memory = host.get("Memory") or 0
    return _lines(
        {
            "상태": state["Status"],
            "종료 코드": state["ExitCode"],
            "메모리 초과로 죽음": state["OOMKilled"],
            "도커 오류": state.get("Error") or "없음",
            "시작": state["StartedAt"],
            "종료": state["FinishedAt"],
            "재시작 횟수": info.get("RestartCount", 0),
            "재시작 정책": (host.get("RestartPolicy") or {}).get("Name") or "no",
            "메모리 한도": f"{memory // 1024**2}MB" if memory else "없음",
            "헬스체크": health.get("Status", "없음"),
            "마지막 헬스체크 출력": last_check or "없음",
            "이미지": config["Image"],
            "실행 명령": command,
            "빌드 폴더": _build_dir(config.get("Labels") or {}),
            "환경 변수 이름": _env_names(config.get("Env") or []),
            "마운트": mounts,
            "네트워크": list((info.get("NetworkSettings") or {}).get("Networks") or {}),
        }
    )


def _build_dir(labels: dict[str, str]) -> str:
    """ compose 로 띄운 컨테이너의 폴더. 라벨이 없거나 폴더가 사라졌으면 재빌드할 수 없다 """
    path = labels.get("com.docker.compose.project.working_dir")
    return path if path and Path(path).is_dir() else "없음"


def _env_names(env: list[str]) -> list[str]:
    """ 값은 넘기지 않는다. 비어 있는 것은 원인일 수 있어 표시한다 """
    pairs = (item.partition("=") for item in env)
    return [name if value else f"{name}(빈 값)" for name, _, value in pairs]


async def _logs(docker: DockerClient, name: str) -> str:
    text = await docker.logs(name, LOG_LINES)
    if text is None:
        return "(컨테이너가 없음. 이미 지워졌다)"
    return _FRACTION.sub(r"\1Z", text).strip() or "(로그가 비어 있음)"


async def _changes(docker: DockerClient, name: str) -> str:
    changes = await docker.changes(name)
    if changes is None:
        return "(컨테이너가 없음. 이미 지워졌다)"
    # 파일 하나가 달라지면 그 위의 폴더들도 바뀐 것으로 나온다. 폴더는 빼고 파일만 남긴다
    parents = {str(p) for c in changes for p in Path(c["Path"]).parents}
    lines = []
    for kind, title in ((2, "지워짐"), (0, "바뀜"), (1, "추가됨")):
        paths = sorted(c["Path"] for c in changes if c["Kind"] == kind and c["Path"] not in parents)
        if paths:
            more = f" 외 {len(paths) - CHANGED_FILES}개" if len(paths) > CHANGED_FILES else ""
            lines.append(f"{title}: {', '.join(paths[:CHANGED_FILES])}{more}")
    return "\n".join(lines) or "(없음)"


async def _all_containers(docker: DockerClient) -> str:
    containers = await docker.list_containers()
    return "\n".join(f"{c.name} | {c.status} | {c.image}" for c in containers) or "(없음)"


async def _server() -> str:
    disks = {f"디스크 {path}": await asyncio.to_thread(read_disk, path) for path in disk_paths()}
    memory = await asyncio.to_thread(read_memory)
    return _lines({**disks, "메모리": memory or "읽을 수 없음 (리눅스가 아님)"})


def _lines(values: dict[str, Any]) -> str:
    """ 이름: 값 을 한 줄에 하나씩. 목록과 dict 는 JSON 으로 적는다 """
    return "\n".join(
        f"{name}: "
        f"{json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
        for name, v in values.items()
    )


def _tail(text: str, limit: int) -> str:
    """ 길면 앞을 자르고 끝을 남긴다. 잘린 줄은 통째로 버린다 """
    if len(text) <= limit:
        return text
    _, _, rest = text[-limit:].partition("\n")
    return f"(앞부분 생략)\n{rest or text[-limit:]}"
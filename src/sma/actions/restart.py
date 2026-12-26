from sma.actions.base import run
from sma.models import Action, ActionResult
from sma.runtime.docker import DockerClient

# 도커는 먼저 종료를 부탁하고, 보통 10초 안에 안 끝나면 강제로 끈다. 그 시간을 넉넉히 넘긴다
TIMEOUT_S = 120.0


async def restart(docker: DockerClient, target: str) -> ActionResult:
    return await run(Action.RESTART, target, docker.restart(target), TIMEOUT_S)
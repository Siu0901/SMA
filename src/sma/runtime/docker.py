import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import aiodocker

# 감지에 쓰는 사건만 받는다. 헬스체크가 돌 때마다 나오는 exec 사건은 받지 않는다
WATCHED_EVENTS = ["die", "oom", "kill", "stop", "start", "restart", "health_status", "destroy"]


@dataclass(frozen=True)
class ContainerInfo:
    id: str
    name: str
    image: str
    state: str  # running | exited | paused | restarting 등등
    status: str  # Up 3 hours (healthy) 같은 사람이 읽는거
    labels: dict[str, str]


class DockerClient:
    def __init__(self, url: str | None = None) -> None:
        # url 을 비우면 aiodocker 가 현재 도커 컨텍스트와 DOCKER_HOST 를 보고 알아서 찾는다
        self._docker = aiodocker.Docker(url=url)
        self._events: Any = self._docker.events


    async def close(self) -> None:
        await self._events.stop()
        await self._docker.close()


    async def list_containers(self) -> list[ContainerInfo]:
        containers = await self._docker.containers.list(all=True)
        return [_to_info(c._container) for c in containers]


    async def inspect(self, name: str) -> dict[str, Any]:
        container = await self._docker.containers.get(name)
        return await container.show()


    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """
        컨테이너에 일어나는 일을 실시간으로 하나씩 내놓는다.
        도커와의 연결이 끊기면 끝난다. 다시 붙는 것은 부르는 쪽이 한다
        """
        filters = json.dumps({"type": ["container"], "event": WATCHED_EVENTS})
        subscriber = self._events.subscribe(filters=filters)
        while True:
            event: dict[str, Any] | None = await subscriber.get()
            if event is None:
                return
            yield event


def _to_info(raw: dict[str, Any]) -> ContainerInfo:
    names: list[str] = raw.get("Names") or []
    return ContainerInfo(
        id=raw["Id"],
        name=names[0].lstrip("/") if names else raw["Id"][:12],
        image=raw.get("Image", ""),
        state=raw.get("State", ""),
        status=raw.get("Status", ""),
        labels=raw.get("Labels") or {},
    )
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import aiodocker
import aiohttp

from sma.errors import ConfigError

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
    ports: tuple[PublishedPort, ...]  # 서버 밖으로 열어 둔 TCP 포트


@dataclass(frozen=True)
class PublishedPort:
    host: str
    host_port: int  # 서버에서 접속하는 번호
    container_port: int  # 컨테이너 안의 번호


class DockerClient:
    def __init__(self, url: str | None = None) -> None:
        # url 을 비우면 aiodocker 가 현재 도커 컨텍스트와 DOCKER_HOST 를 보고 알아서 찾는다
        self._docker = aiodocker.Docker(url=url)
        self._events: Any = self._docker.events


    @property
    def socket_path(self) -> str:
        """ 지금 접속한 도커의 소켓 파일 """
        connector = self._docker.connector
        if not isinstance(connector, aiohttp.UnixConnector):
            raise ConfigError("도커에 소켓 파일로 접속해야 한다. DOCKER_HOST 를 확인한다.")
        return connector.path


    async def close(self) -> None:
        await self._events.stop()
        await self._docker.close()


    async def list_containers(self) -> list[ContainerInfo]:
        containers = await self._docker.containers.list(all=True)
        return [_to_info(c._container) for c in containers]


    async def inspect(self, name: str) -> dict[str, Any] | None:
        """ 컨테이너의 자세한 정보. 그런 컨테이너가 없으면 None """
        try:
            container = await self._docker.containers.get(name)
            info: dict[str, Any] = await container.show()
        except aiodocker.DockerError as e:
            if e.status == 404:
                return None
            raise
        return info


    async def logs(self, name: str, tail: int) -> str | None:
        """ 로그의 마지막 `tail` 줄. 줄마다 앞에 시각이 붙는다. 그런 컨테이너가 없으면 None """
        try:
            container = await self._docker.containers.get(name)
            chunks = await container.log(stdout=True, stderr=True, tail=tail, timestamps=True)
        except aiodocker.DockerError as e:
            if e.status == 404:
                return None
            raise
        return "".join(chunks)


    async def changes(self, name: str) -> list[dict[str, Any]] | None:
        """
        이미지와 달라진 파일들. Kind 는 0 바뀜, 1 추가, 2 지워짐. 볼륨 안의 파일은 나오지 않는다.
        그런 컨테이너가 없으면 None
        """
        try:
            # aiodocker 에 이 요청을 보내는 함수가 없어 주소로 직접 보낸다
            found: list[dict[str, Any]] | None = await self._docker._query_json(
                f"containers/{name}/changes"
            )
        except aiodocker.DockerError as e:
            if e.status == 404:
                return None
            raise
        return found or []


    async def restart(self, name: str) -> None:
        container = await self._docker.containers.get(name)
        await container.restart()


    async def create(self, name: str, config: dict[str, Any]) -> str:
        """ 컨테이너를 만들고 ID 를 돌려준다. 켜지는 않는다 """
        container = await self._docker.containers.create(config, name=name)
        return container.id


    async def start(self, name: str) -> None:
        await self._docker.containers.container(name).start()


    async def stop(self, name: str) -> None:
        await self._docker.containers.container(name).stop()


    async def rename(self, name: str, new_name: str) -> None:
        await self._docker.containers.container(name).rename(new_name)


    async def remove(self, name: str) -> None:
        """ 켜져 있어도 지운다. 볼륨은 남긴다. 이미 없으면 아무 일도 하지 않는다 """
        try:
            await self._docker.containers.container(name).delete(force=True)
        except aiodocker.DockerError as e:
            if e.status != 404:
                raise


    async def image_id(self, name: str) -> str | None:
        """ 이 이름이 지금 가리키는 이미지의 ID. 그런 이미지가 없으면 None """
        try:
            image: dict[str, Any] = await self._docker.images.inspect(name)
        except aiodocker.DockerError as e:
            if e.status == 404:
                return None
            raise
        return str(image["Id"])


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
        ports=_published_ports(raw.get("Ports") or []),
    )


def _published_ports(raw: list[dict[str, Any]]) -> tuple[PublishedPort, ...]:
    # 같은 포트가 IPv4 와 IPv6 로 두 번 나오므로 집합으로 한 번만 남긴다
    found = {
        (_connect_host(p.get("IP") or ""), p["PublicPort"], p["PrivatePort"])
        for p in raw
        if p.get("Type") == "tcp" and p.get("PublicPort")
    }
    return tuple(PublishedPort(host, port, inner) for host, port, inner in sorted(found))


def _connect_host(ip: str) -> str:
    """접속할 주소를 정한다. 모든 주소에 열어 둔 포트는 이 서버 자신으로 접속한다."""
    return "127.0.0.1" if ip in ("", "0.0.0.0", "::") else ip
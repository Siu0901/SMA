import asyncio
import logging
from typing import Any

from sma.actions.base import run
from sma.errors import SmaError
from sma.models import Action, ActionResult
from sma.runtime.docker import DockerClient

log = logging.getLogger(__name__)

TIMEOUT_S = 120.0


async def recreate(docker: DockerClient, target: str) -> ActionResult:
    return await run(Action.RECREATE, target, _recreate(docker, target), TIMEOUT_S)


async def _recreate(docker: DockerClient, name: str) -> None:
    info = await docker.inspect(name)
    if info is None:
        raise SmaError(f"{name} 컨테이너가 없다")
    if info["HostConfig"].get("AutoRemove"):
        raise SmaError("끄면 저절로 지워지는 컨테이너(--rm)라 되돌릴 수 없어 재생성하지 않는다")

    old_id: str = info["Id"]
    config = _same_config(info, await _image(docker, info))
    await docker.rename(old_id, f"{name}-old-{old_id[:6]}")
    new_id = await docker.create(name, config)
    await docker.stop(old_id)
    await docker.start(new_id)


async def restore_old(docker: DockerClient, name: str, old_id: str) -> None:
    """ 새것을 지우고 옛것을 원래 이름으로 되돌려 켠다. 어디까지 진행했든 불러도 된다 """
    async with asyncio.timeout(TIMEOUT_S):
        old = await docker.inspect(old_id)
        if old is None:
            raise SmaError("옛 컨테이너가 없다")
        current = await docker.inspect(name)
        if current is not None and current["Id"] != old_id:
            await docker.remove(current["Id"])
        if old["Name"].lstrip("/") != name:
            await docker.rename(old_id, name)
        try:
            await docker.start(old_id)
        except Exception:
            log.exception("되돌린 컨테이너가 켜지지 않는다: %s", name)


async def remove_old(docker: DockerClient, old_id: str) -> None:
    """ 새 컨테이너가 정상인 것을 확인했으니 옛것을 지운다. 볼륨은 지우지 않는다 """
    async with asyncio.timeout(TIMEOUT_S):
        await docker.remove(old_id)


async def _image(docker: DockerClient, info: dict[str, Any]) -> str:
    """ 쓸 이미지. 그사이 같은 이름으로 새로 빌드했으면, 이름 대신 원래 이미지의 ID 를 쓴다 """
    name: str = info["Config"]["Image"]
    image_id: str = info["Image"]
    return name if await docker.image_id(name) == image_id else image_id


def _same_config(info: dict[str, Any], image: str) -> dict[str, Any]:
    """ inspect 로 읽은 정보를 컨테이너 만들기 요청으로 바꾼다 """
    short_id = info["Id"][:12]
    config = {**info["Config"], "Image": image}
    host = {**info["HostConfig"], **_volumes(info)}

    shares_network = host.get("NetworkMode", "").startswith("container:")
    if shares_network:
        config.pop("ExposedPorts", None)
    # 따로 정하지 않은 호스트 이름은 옛 컨테이너의 ID 다. 비워 두면 새 ID 로 정해진다
    if shares_network or host.get("UTSMode") == "host" or config.get("Hostname") == short_id:
        config.pop("Hostname", None)

    # 받은 IP 처럼 도커가 정한 값은 빼고, 사용자가 정한 값만 옮긴다
    networks = {
        name: {
            "Aliases": [a for a in net.get("Aliases") or [] if a != short_id],
            "IPAMConfig": net.get("IPAMConfig"),
            "Links": net.get("Links"),
            "DriverOpts": net.get("DriverOpts"),
        }
        for name, net in info["NetworkSettings"]["Networks"].items()
    }
    return {**config, "HostConfig": host, "NetworkingConfig": {"EndpointsConfig": networks}}


def _volumes(info: dict[str, Any]) -> dict[str, Any]:
    """
    이름 없는 볼륨도 새 컨테이너에 그대로 붙인다.
    설정에는 볼륨 이름이 없어서, 그대로 만들면 빈 볼륨이 새로 생기고 데이터가 없는 채로 켜진다
    """
    host = info["HostConfig"]
    binds: list[str] = [b for b in host.get("Binds") or [] if ":" in b]
    mounts: list[dict[str, Any]] = [
        m for m in host.get("Mounts") or [] if m["Type"] != "volume" or m.get("Source")
    ]
    known = {b.split(":")[1].rstrip("/") for b in binds}
    known |= {m["Target"].rstrip("/") for m in mounts}
    for m in info.get("Mounts") or []:
        if m["Type"] == "volume" and m["Destination"].rstrip("/") not in known:
            binds.append(f"{m['Name']}:{m['Destination']}{'' if m['RW'] else ':ro'}")
    return {"Binds": binds, "Mounts": mounts}
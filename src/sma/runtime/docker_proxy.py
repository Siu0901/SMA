import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any
import aiohttp
from aiohttp import web
from yarl import URL

from sma.redact import MASK, redact

DENIED = "읽기 전용이라 허용하지 않는 요청입니다"

_NAME = r"[\w.-]+"
_IMAGE = r"[\w./:@-]+"
# archive 는 컨테이너 안의 파일 읽기(docker cp)다. attach 와 exec 는 입력을 보낼 수 있어 넣지 않는다
_ALLOWED = re.compile(
    r"(/v[\d.]+)?/("
    r"_ping|version|info|events|system/df"
    rf"|containers/json|containers/{_NAME}/(json|logs|top|stats|changes|archive)"
    rf"|images/json|images/{_IMAGE}/(json|history)"
    rf"|networks|networks/{_NAME}|volumes|volumes/{_NAME}"
    r")",
    re.ASCII,
)
# docker inspect 가 받는 답. 환경 변수와 실행 명령이 들어 있어 비밀값을 지우고 넘긴다
_INSPECT = re.compile(r"(/v[\d.]+)?/(containers|images)/.+/json")

_HEADERS = ("Content-Type", "Api-Version", "Ostype", "X-Docker-Container-Path-Stat")


class DockerProxy:
    def __init__(self, docker_socket: str) -> None:
        self._docker_socket = docker_socket
        self._client: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None
        # 포트가 아니라 소켓 파일로 연다. 포트로 열면 서버의 다른 프로그램도 접속할 수 있다
        self._dir = Path(tempfile.mkdtemp(prefix="sma-")).resolve()
        self.socket = self._dir / "docker.sock"


    async def start(self) -> None:
        self._client = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(self._docker_socket, limit=0),
            timeout=aiohttp.ClientTimeout(total=None),
            auto_decompress=False,
        )
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self._forward)
        # docker logs -f 처럼 끝나지 않는 요청은, 명령이 꺼지면 도커 쪽 연결도 함께 끊는다
        self._runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
        await self._runner.setup()
        await web.UnixSite(self._runner, str(self.socket), shutdown_timeout=1).start()
        # 명령은 다른 계정으로 실행되므로 그 계정도 접속할 수 있어야 한다
        self._dir.chmod(0o711)
        self.socket.chmod(0o666)


    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
        if self._client is not None:
            await self._client.close()
        shutil.rmtree(self._dir, ignore_errors=True)


    async def _forward(self, request: web.Request) -> web.StreamResponse:
        assert self._client is not None  # start 가 만들었다
        path = request.raw_path.partition("?")[0]
        allowed = request.method in ("GET", "HEAD") and _ALLOWED.fullmatch(path)
        if not allowed or ".." in path:
            return _refuse(request.method)

        url = URL(f"http://docker{request.raw_path}", encoded=True)
        async with self._client.request(request.method, url, allow_redirects=False) as answer:
            headers = {name: answer.headers[name] for name in _HEADERS if name in answer.headers}
            if _INSPECT.fullmatch(path) and answer.status == 200:
                # 명령이 받기 전에 지운다. 명령이 cut 으로 값만 잘라 내면 비밀값인지 알 수 없다
                body = json.dumps(_hide(await answer.json())).encode()
                return web.Response(body=body, headers=headers)
            response = web.StreamResponse(status=answer.status, headers=headers)
            await response.prepare(request)
            async for chunk in answer.content.iter_any():
                await response.write(chunk)
            await response.write_eof()
            return response


def _hide(data: Any, name: str = "") -> Any:
    """ inspect 결과에서 비밀값을 지운다. 환경 변수는 1차 자료처럼 이름만 남긴다 """
    if isinstance(data, dict):
        return {key: _hide(value, key) for key, value in data.items()}
    if isinstance(data, list):
        if name == "Env":
            pairs = (item.partition("=") for item in data)
            return [f"{key}={MASK if value else ''}" for key, _, value in pairs]
        if data and all(isinstance(item, str) for item in data):
            # ["--requirepass", "값"] 처럼 나뉘어 있어서 한 줄로 이어 붙여야 값인지 안다
            return redact("\t".join(data)).split("\t")
        return [_hide(item) for item in data]
    return redact(data) if isinstance(data, str) else data


def _refuse(method: str) -> web.Response:
    # docker inspect 는 이름을 못 찾으면 컨테이너, 이미지, 플러그인 순으로 계속 찾아본다.
    # 조회는 "없음" 으로 답해야 거기서 멈추지 않고, 마지막에 없는 이름이라고 제대로 알려 준다
    status = 404 if method in ("GET", "HEAD") else 403
    body = json.dumps({"message": DENIED}, ensure_ascii=False).encode()
    return web.Response(body=body, status=status, content_type="application/json")
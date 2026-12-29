"""
읽기 전용 명령 실행기. LLM 이 고른 명령을 실행한다.
명령 내용은 검사하지 않는다. 무엇을 실행하든 쓰기와 접속이 안 되게 운영체제가 막는다
"""

import asyncio
import contextlib
import logging
import os
import signal
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sma.errors import SandboxError
from sma.runtime.docker_proxy import DENIED

log = logging.getLogger(__name__)

MAX_BYTES = 1_000_000  # 출력이 이보다 길면 명령을 멈춘다
KILL_WAIT_S = 5.0

# 맥에서 개인 파일이 LLM 에 넘어가지 않게 읽기도 막는 폴더. 홈의 .ssh 같은 숨은 폴더는 전부 막는다
_MAC_PRIVATE = (
    "Library", "Documents", "Desktop", "Downloads", "Pictures", "Movies", "Music",
)  # fmt: skip


@dataclass(frozen=True)
class CommandResult:
    output: str  # 화면에 나오는 것 전부. 오류 출력도 섞여 있다
    exit_code: int | None  # 도중에 멈췄으면 None
    duration_s: float
    timed_out: bool = False
    truncated: bool = False  # 출력이 너무 길어 도중에 멈췄다


class Sandbox:
    def __init__(
        self,
        docker_socket: Path,  # 중계기의 소켓. 진짜 도커 소켓이 아니다
        *,
        user: str,
        private: Sequence[Path],
        timeout_s: float,
    ) -> None:
        self._docker_socket = docker_socket
        self._user = user  # 리눅스에서 명령을 실행할 계정
        self._private = [p.resolve() for p in private]  # 토큰과 DB. 읽히면 안 되는 것
        self._timeout_s = timeout_s
        self._lock = asyncio.Lock()  # 명령은 한 번에 하나만 실행한다


    async def run(self, command: str) -> CommandResult:
        """ 명령을 끝까지, 또는 시간 제한까지 실행한다. 명령이 실패해도 예외를 내지 않는다 """
        async with self._lock:
            started = time.monotonic()
            process = await asyncio.create_subprocess_exec(
                *self._argv(command),
                stdin=asyncio.subprocess.DEVNULL,  # 입력을 기다리는 명령은 바로 끝난다
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
                cwd="/",
                env={},
            )
            assert process.stdout is not None
            output = bytearray()
            timed_out = truncated = False
            try:
                async with asyncio.timeout(self._timeout_s):
                    while chunk := await process.stdout.read(65536):
                        output += chunk
                        if len(output) >= MAX_BYTES:
                            truncated = True
                            break
                    else:
                        await process.wait()
            except TimeoutError:
                timed_out = True
            finally:
                await self._kill(process)
            return CommandResult(
                output=output[:MAX_BYTES].decode(errors="replace"),
                exit_code=None if timed_out or truncated else process.returncode,
                duration_s=time.monotonic() - started,
                timed_out=timed_out,
                truncated=truncated,
            )


    async def check(self, real_docker_socket: str) -> None:
        """ 정말 읽기만 되는지 직접 해 본다. 하나라도 뚫리면 SandboxError """
        probe = Path.cwd() / f".sma-probe-{os.getpid()}"
        await self.run(f"echo x > '{probe}'")
        if probe.exists():
            probe.unlink()
            raise SandboxError(f"명령이 파일을 만들 수 있다: {probe.parent}")

        for path in self._private:
            read = "ls" if path.is_dir() else "cat"
            if path.exists() and (await self.run(f"{read} '{path}'")).exit_code == 0:
                raise SandboxError(f"명령이 비밀 파일을 읽을 수 있다: {path}")

        if await self._can_connect():
            raise SandboxError("명령이 네트워크에 접속할 수 있다")

        listed = await self.run("docker ps")
        if listed.exit_code != 0:
            raise SandboxError(f"명령에서 도커를 조회하지 못한다: {listed.output.strip()}")
        if DENIED not in (await self.run("docker rm sma-probe")).output:
            raise SandboxError("도커 중계기가 삭제 요청을 거절하지 않는다")
        if (await self.run(f"docker -H 'unix://{real_docker_socket}' ps")).exit_code == 0:
            raise SandboxError("명령이 중계기를 거치지 않고 도커에 접속할 수 있다")


    async def _can_connect(self) -> bool:
        """ 잠깐 포트를 열어 두고, 명령이 거기에 접속할 수 있는지 본다 """
        connected = False

        def on_connect(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal connected
            connected = True
            writer.close()

        server = await asyncio.start_server(on_connect, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            result = await self.run(f"bash -c 'exec 3<>/dev/tcp/127.0.0.1/{port}'")
        return connected or result.exit_code == 0


    def _argv(self, command: str) -> list[str]:
        # 본체의 환경 변수는 하나도 넘기지 않는다. 토큰이 들어 있을 수 있다
        shell = [
            "/usr/bin/env", "-i",
            "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/opt/homebrew/bin",
            "HOME=/nonexistent",
            "LANG=C.UTF-8",
            "PAGER=cat",
            f"DOCKER_HOST=unix://{self._docker_socket}",
            "/bin/sh", "-c", command,
        ]  # fmt: skip
        if sys.platform == "darwin":
            return ["/usr/bin/sandbox-exec", "-p", self._mac_profile(), *shell]
        # /tmp 처럼 누구나 쓸 수 있는 폴더도 있어서, 파일 크기를 0 으로 제한해 내용을 못 쓰게 한다
        limits = ["/usr/bin/prlimit", "--nproc=256:256", "--fsize=0:0"]
        return ["/usr/bin/sudo", "-n", "-u", self._user, "--", *limits, *shell]


    def _mac_profile(self) -> str:
        """ 맥의 sandbox-exec 규칙. 여러 규칙에 걸리면 나중에 적은 것이 이긴다 """
        home = Path.home()
        hidden = [*self._private, *(home / name for name in _MAC_PRIVATE)]
        return "\n".join(
            [
                "(version 1)",
                "(allow default)",
                "(deny file-write*)",
                '(allow file-write* (literal "/dev/null"))',
                f'(deny file-read* (regex #"^{home}/\\."))',
                *(f'(deny file-read* (subpath "{path}"))' for path in hidden),
                "(deny network*)",
                f'(allow network-outbound (literal "{self._docker_socket}"))',
                # 다른 앱을 시켜서 대신 쓰게 하거나, 다른 프로그램을 끄지 못하게 한다
                "(deny mach-lookup)",
                "(deny appleevent-send)",
                "(deny job-creation)",
                "(deny signal)",
                "(allow signal (target same-sandbox))",
            ]
        )


    async def _kill(self, process: asyncio.subprocess.Process) -> None:
        """ 명령과, 명령이 뒤에 남긴 프로그램까지 끈다 """
        if sys.platform == "darwin":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        else:
            # 계정이 달라 직접 끌 수 없다. 그 계정으로 바꿔서 그 계정의 프로그램을 모두 끈다
            killer = await asyncio.create_subprocess_exec(
                "/usr/bin/sudo", "-n", "-u", self._user, "--", "/bin/sh", "-c", "kill -KILL -1",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )  # fmt: skip
            await killer.wait()
        try:
            async with asyncio.timeout(KILL_WAIT_S):
                await process.wait()
        except TimeoutError:
            log.warning("명령이 꺼지지 않는다: %s", process.pid)
import asyncio
import logging
import signal
import sys
import aiosqlite
import discord
from pathlib import Path
from functools import partial

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from sma.models import Source
from sma.recovery import RecoveryWatcher, Check
from sma.config import Config, load
from sma.errors import ConfigError, SmaError
from sma.cleanup import Cleaner
from sma.dispatch import Dispatcher
from sma.llm import Llm, build_model
from sma.tools.terminal import build_terminal
from sma.runtime.docker import DockerClient
from sma.runtime.docker_proxy import DockerProxy
from sma.runtime.sandbox import Sandbox
from sma.agent.incident import IncidentAgent
from sma.agent.state import SAVED_TYPES
from sma.detect.events import EventDetector
from sma.detect.resources import ResourceDetector
from sma.detect.ports import PortDetector
from sma.discord.bot import Bot
from sma.discord.notifier import DiscordNotifier
from sma.discord.views import connect_buttons
from sma.store.audit import AuditStore
from sma.store.db import connect
from sma.store.incidents import IncidentStore
from sma.store.baselines import BaselineStore

log = logging.getLogger(__name__)


async def run(config: Config) -> None:
    docker = DockerClient()
    docker_socket = docker.socket_path
    conn = await connect(config.db_path)
    checkpoints = await aiosqlite.connect(config.checkpoints_path)
    proxy = DockerProxy(docker_socket)
    bot = Bot()
    try:
        # 연결 확인
        try:
            containers = await docker.list_containers()
        except Exception as e:
            raise SmaError(f"도커에 연결하지 못했다. 도커가 켜져 있는지 확인한다. ({e})") from e
        try:
            await bot.login(config.discord_token.get_secret_value())
        except discord.LoginFailure as e:
            raise ConfigError("디스코드 봇 토큰이 틀렸다. SMA_DISCORD_TOKEN 을 확인한다.") from e

        await proxy.start()
        sandbox = Sandbox(
            proxy.socket,
            user=config.sandbox_user,
            private=[Path(".env"), config.data_dir],
            timeout_s=config.command_timeout_s,
        )
        await sandbox.check(docker.socket_path)
        log.info("읽기 전용 실행기를 확인했다")

        incidents = IncidentStore(conn)
        audit = AuditStore(conn)
        secrets = [
            config.discord_token.get_secret_value(),
            config.llm_api_key.get_secret_value(),
        ]
        notifier = DiscordNotifier(bot)
        checks: dict[Source, Check] = {}
        agent = IncidentAgent(
            incidents,
            notifier,
            docker,
            Llm(build_model(config), config.model, audit),
            AsyncSqliteSaver(
                checkpoints,
                serde=JsonPlusSerializer(allowed_msgpack_modules=SAVED_TYPES)
            ),
            checks,
            # 사건 번호만 넣으면 그 사건의 터미널 도구가 나오게 나머지를 미리 채운다
            terminal=partial(
                build_terminal,
                sandbox,
                audit,
                output_limit=config.output_limit_chars,
                secrets=secrets,
            ),
            max_steps=config.max_steps,
            action_cooldown_s=config.action_cooldown_s,
            approval_timeout_s=config.approval_timeout_s,
            secrets=secrets,
        )
        dispatcher = Dispatcher(incidents, notifier, agent.handle)
        detector = EventDetector(
            docker,
            dispatcher.submit,
            restart_loop_count=config.restart_loop_count,
            restart_loop_window_s=config.restart_loop_window_s,
        )
        resources = ResourceDetector(
            dispatcher.submit,
            config.detect_interval_s,
            disk_percent=config.disk_percent,
            memory_percent=config.memory_percent,
        )
        ports = PortDetector(
            docker,
            BaselineStore(conn),
            dispatcher.submit,
            config.detect_interval_s,
            timeout_s=config.port_timeout_s,
            slow_factor=config.slow_factor,
            slow_consecutive=config.slow_consecutive,
        )
        checks.update(
            {
                Source.DOCKER_EVENT: detector.check,
                Source.RESOURCE: resources.check,
                Source.PORT: ports.check,
            }
        )
        recovery = RecoveryWatcher(
            incidents,
            notifier,
            checks,
            config.detect_interval_s,
            confirm_count=config.recovery_confirm_count,
            watch_hours=config.recovery_watch_hours,
        )
        connect_buttons(bot, dispatcher.decide)
        cleaner = Cleaner(incidents, dispatcher)

        tasks = [
            asyncio.create_task(bot.connect(), name="디스코드"),
            asyncio.create_task(dispatcher.run(), name="배차"),
            asyncio.create_task(detector.run(), name="도커 감지"),
            asyncio.create_task(resources.run(), name="자원 감지"),
            asyncio.create_task(ports.run(), name="포트 감지"),
            asyncio.create_task(recovery.run(), name="복구 확인"),
            asyncio.create_task(cleaner.run(), name="승인 기한 확인"),
        ]
        stop = asyncio.create_task(_wait_for_signal(), name="종료 신호")
        try:
            await notifier.report(f"🟢 감시를 시작했습니다. 컨테이너 {len(containers)}개")
            log.info("시작했다. 컨테이너 %d개", len(containers))

            done, _ = await asyncio.wait([stop, *tasks], return_when=asyncio.FIRST_COMPLETED)
            for task in done - {stop}:
                raise SmaError(f"{task.get_name()} 이(가) 멈췄다") from task.exception()
            log.info("종료 신호를 받았다")
        finally:
            for task in [stop, *tasks]:
                task.cancel()
            await asyncio.gather(stop, *tasks, return_exceptions=True)
    finally:
        await bot.close()
        await proxy.close()
        await docker.close()
        await checkpoints.close()
        await conn.close()
        log.info("닫았다")


async def _wait_for_signal() -> None:
    """ 시스템 종료 신호가 올 때까지 기다림 """
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("discord").setLevel(logging.WARNING)
    try:
        asyncio.run(run(load()))
    except SmaError as e:
        print(f"오류: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
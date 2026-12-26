import asyncio
import logging
from typing import Protocol

import discord

log = logging.getLogger(__name__)


class Decide(Protocol):
    """ 승인 요청에 대한 답을 받는 함수. 받아들였으면 True """

    async def __call__(self, incident_id: str, *, approved: bool) -> bool:
        ...


class Bot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())
        self.owner: discord.User | None = None
        self._owner_ready = asyncio.Event()
        self.decide: Decide | None = None


    async def setup_hook(self) -> None:
        app = await self.application_info()
        if app.team is not None and app.team.owner_id is not None:
            self.owner = await self.fetch_user(app.team.owner_id)  # 팀 소유 봇이면 팀장
        else:
            self.owner = app.owner
        self._owner_ready.set()
        log.info("봇 주인: %s", self.owner)


    async def on_ready(self) -> None:
        log.info("디스코드에 접속했다: %s", self.user)


    async def wait_for_owner(self) -> discord.User:
        await self._owner_ready.wait()
        assert self.owner is not None
        return self.owner
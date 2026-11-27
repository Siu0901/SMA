import discord

from sma.discord.bot import Bot
from sma.errors import NotifyError


MESSAGE_LIMIT = 2000


class DiscordNotifier:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot


    async def report(self, text: str) -> None:
        owner = await self._bot.wait_for_owner()
        try:
            for chunk in split_message(text):
                await owner.send(chunk)
        except discord.Forbidden as e:
            raise NotifyError(
                "봇 주인에게 DM 을 보낼 수 없다. 봇과 같은 서버에 있는지, "
                "서버 멤버의 DM 을 허용했는지 확인한다."
            ) from e
        except discord.HTTPException as e:
            raise NotifyError(f"디스코드 전송 실패: {e}") from e


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks
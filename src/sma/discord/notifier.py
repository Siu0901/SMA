import discord

from sma.discord.bot import Bot
from sma.errors import NotifyError


MESSAGE_LIMIT = 2000

CARD_LIMIT = 4096

_COLORS = {
    "🔴": discord.Color.red(),
    "🔍": discord.Color.blue(),
    "🟢": discord.Color.green(),
    "⚠": discord.Color.orange(),
}


class DiscordNotifier:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot
        self._first: dict[str | None, discord.Message] = {}


    async def report(self, text: str, incident_id: str | None = None) -> None:
        head, _, body = text.partition("\n")
        cards = [
            discord.Embed(description=chunk, color=_COLORS.get(head[:1]))
            for chunk in split_message(body.strip(), CARD_LIMIT)
        ]
        content = head[: MESSAGE_LIMIT - 2] + ("\n\u200b" if cards else "")

        first = self._first.get(incident_id) or self._first.get(None)
        reference = first.to_reference(fail_if_not_exists=False) if first else None

        owner = await self._bot.wait_for_owner()
        try:
            message = await owner.send(
                content,
                embeds=cards[:1],
                reference=reference,
            )
            self._first.setdefault(incident_id, message)
            for card in cards[1:]:
                await owner.send(embed=card)
        except discord.Forbidden as e:
            raise NotifyError(
                "봇 주인에게 DM 을 보낼 수 없다. 봇과 같은 서버에 있는지, "
                "서버 멤버의 DM 을 허용했는지 확인한다."
            ) from e
        except discord.HTTPException as e:
            raise NotifyError(f"디스코드 전송 실패: {e}") from e


def split_message(text: str, limit: int) -> list[str]:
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
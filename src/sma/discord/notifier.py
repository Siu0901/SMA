import logging
from typing import Any

import discord

from sma.discord.bot import Bot
from sma.discord.views import approval_view
from sma.errors import NotifyError

log = logging.getLogger(__name__)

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
        await self._send(text, incident_id)


    async def request_approval(self, text: str, incident_id: str) -> str:
        message = await self._send(text, incident_id, approval_view(incident_id))
        return str(message.id)


    async def close_approval(self, message_id: str) -> None:
        owner = await self._bot.wait_for_owner()
        try:
            channel = owner.dm_channel or await owner.create_dm()
            await channel.get_partial_message(int(message_id)).edit(view=None)
        except discord.HTTPException as e:
            # 버튼이 남아도 눌러서 실행되지는 않는다. 이것 때문에 보고까지 멈추지 않게 한다
            log.warning("승인 버튼을 없애지 못했다: %s %s", message_id, e)


    async def _send(
        self, text: str, incident_id: str | None, view: discord.ui.View | None = None
    ) -> discord.Message:
        """ 글을 보내고 마지막 메시지를 돌려준다. 버튼은 마지막 메시지에 붙인다 """
        head, _, body = text.partition("\n")
        cards = [
            discord.Embed(description=chunk, color=_COLORS.get(head[:1]))
            for chunk in split_message(body.strip(), CARD_LIMIT)
        ]
        content = head[: MESSAGE_LIMIT - 2] + ("\n\u200b" if cards else "")

        options: list[dict[str, Any]] = [{"content": content, "embeds": cards[:1]}]
        options += [{"embed": card} for card in cards[1:]]
        first = self._first.get(incident_id) or self._first.get(None)
        if first is not None:
            options[0]["reference"] = first.to_reference(fail_if_not_exists=False)
        if view is not None:
            options[-1]["view"] = view

        owner = await self._bot.wait_for_owner()
        try:
            message = await owner.send(**options[0])
            self._first.setdefault(incident_id, message)
            for option in options[1:]:
                message = await owner.send(**option)
        except discord.Forbidden as e:
            raise NotifyError(
                "봇 주인에게 DM 을 보낼 수 없다. 봇과 같은 서버에 있는지, "
                "서버 멤버의 DM 을 허용했는지 확인한다."
            ) from e
        except discord.HTTPException as e:
            raise NotifyError(f"디스코드 전송 실패: {e}") from e
        return message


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
import re
from typing import Any, Self, cast

import discord

from sma.discord.bot import Bot, Decide


class ApprovalButton(
    discord.ui.DynamicItem[discord.ui.Button[discord.ui.View]],
    template=r"sma:(?P<answer>approve|reject):(?P<incident_id>inc_\w+)",
):
    """
    승인이나 거절 버튼 하나. 사건 번호가 버튼 ID 에 들어 있어서
    프로그램을 껐다 켜도 전에 보낸 버튼이 어느 사건의 것인지 알 수 있다
    """

    def __init__(self, incident_id: str, *, approved: bool) -> None:
        self.incident_id = incident_id
        self.approved = approved
        super().__init__(
            discord.ui.Button(
                label="승인" if approved else "거절",
                style=discord.ButtonStyle.success if approved else discord.ButtonStyle.secondary,
                custom_id=f"sma:{'approve' if approved else 'reject'}:{incident_id}",
            )
        )


    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction[Any],
        item: discord.ui.Item[Any],
        match: re.Match[str],
        /,
    ) -> Self:
        return cls(match["incident_id"], approved=match["answer"] == "approve")


    async def interaction_check(self, interaction: discord.Interaction[Any], /) -> bool:
        """ 봇 주인이 누른 것만 받는다 """
        owner = cast(Bot, interaction.client).owner
        return owner is not None and interaction.user.id == owner.id


    async def callback(self, interaction: discord.Interaction[Any]) -> None:
        decide = cast(Bot, interaction.client).decide
        assert decide is not None  # connect_buttons 가 넣었다
        if await decide(self.incident_id, approved=self.approved):
            await interaction.response.edit_message(view=_answered_view(self.approved))
        else:
            await interaction.response.send_message(
                "이미 답하셨거나 기한이 지난 요청입니다.", ephemeral=True
            )


def connect_buttons(bot: Bot, decide: Decide) -> None:
    """ 버튼을 누르면 decide 를 부르게 한다. 전에 보낸 메시지의 버튼도 포함한다 """
    bot.decide = decide
    bot.add_dynamic_items(ApprovalButton)


def approval_view(incident_id: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ApprovalButton(incident_id, approved=True))
    view.add_item(ApprovalButton(incident_id, approved=False))
    return view


def _answered_view(approved: bool) -> discord.ui.View:
    """ 답한 뒤에 버튼 자리에 남기는 표시. 누를 수 없다 """
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="승인함" if approved else "거절함", disabled=True))
    view.stop()  # 누를 일이 없으니 discord.py 가 기억해 두지 않게 한다
    return view
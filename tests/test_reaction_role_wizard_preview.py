"""Régression : Discord refuse une option de menu dont la valeur est vide."""

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")
from cogs.reaction_role_wizard import ReactionRoleWizard


def items(view):
    return [
        item
        for child in view.children[0].children
        if isinstance(child, discord.ui.ActionRow)
        for item in child.children
    ]


@pytest.mark.asyncio
async def test_channel_selection_opens_publish_preview_with_valid_ping_options():
    wizard = ReactionRoleWizard(SimpleNamespace(), SimpleNamespace(id=1), 42)
    wizard.mappings = [("unicode:🎉", "🎉", 10)]
    wizard.stage = "channel"
    wizard.build()
    picker = next(item for item in items(wizard) if isinstance(item, discord.ui.ChannelSelect))
    picker._values = [SimpleNamespace(id=77)]
    interaction = SimpleNamespace(
        response=SimpleNamespace(is_done=lambda: False, defer=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
    await picker.callback(interaction)
    assert wizard.stage == "preview"
    assert wizard.channel_id == 77
    interaction.edit_original_response.assert_awaited_once_with(view=wizard)
    select = next(item for item in items(wizard) if isinstance(item, discord.ui.Select))
    assert [option.value for option in select.options] == ["none", "everyone", "here"]
    assert all(1 <= len(option.value) <= 100 for option in select.options)
    assert select.options[0].default
    assert any(isinstance(item, discord.ui.Button) and item.label == "Publier" for item in items(wizard))
    select._values = ["everyone"]
    await select.callback(interaction)
    assert wizard.ping == "everyone"
    select = next(item for item in items(wizard) if isinstance(item, discord.ui.Select))
    select._values = ["none"]
    await select.callback(interaction)
    assert wizard.ping == ""
    channel = SimpleNamespace(send=AsyncMock())
    assert await wizard.ghost_ping(channel) == ""
    channel.send.assert_not_awaited()
    wizard.stop()

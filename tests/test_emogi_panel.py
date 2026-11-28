"""+emogi : le panneau d'export passe par Components V2 sans perdre ses garanties
(auteur seul, confirmation privée, envoi en MP, panneau désactivé après envoi)."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord

from cogs.utility import EmojiExportView
from utils import sentrix_panels as panels


def _emoji(name: str, emoji_id: int, animated: bool):
    return SimpleNamespace(name=name, id=emoji_id, animated=animated)


def _interaction(user_id: int):
    interaction = MagicMock()
    interaction.user.id = user_id
    interaction.response.edit_message = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    interaction.message.edit = AsyncMock()
    return interaction


class EmogiPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        guild = SimpleNamespace(
            name="Serveur test",
            emojis=[_emoji("feu", 111, False), _emoji("danse", 222, True)],
        )
        self.view = EmojiExportView(SimpleNamespace(id=1), guild)
        self.panel = panels.avec_composants(
            panels.depuis_embed(discord.Embed(title="Envoyer les emojis")), self.view
        )

    async def test_seul_l_auteur_peut_utiliser_le_panneau(self):
        intruder = _interaction(user_id=2)
        self.assertFalse(await self.panel.interaction_check(intruder))
        intruder.response.send_message.assert_awaited_once()
        self.assertTrue(await self.panel.interaction_check(_interaction(user_id=1)))

    async def test_choisir_un_membre_reaffiche_le_panneau_sans_content(self):
        member = MagicMock(spec=discord.Member)
        member.bot = False
        member.mention = "<@5>"
        interaction = _interaction(user_id=1)
        with patch.object(type(self.view.member_select), "values", new_callable=PropertyMock, return_value=[member]):
            await self.view._select_member(interaction)

        kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertNotIn("content", kwargs)
        self.assertIs(kwargs["view"], self.panel)
        self.assertFalse(self.view.send_export.disabled)
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])

    async def test_envoyer_la_liste_part_en_mp_puis_desactive_le_panneau(self):
        member = MagicMock()
        member.send = AsyncMock()
        self.view.member = member
        interaction = _interaction(user_id=1)

        await self.view.send_export.callback(interaction)

        sent = "\n".join(call.args[0] for call in member.send.await_args_list)
        self.assertIn("<a:danse:222>", sent)
        self.assertIn("<:feu:111>", sent)
        self.assertIs(interaction.message.edit.await_args.kwargs["view"], self.panel)
        self.assertTrue(self.view.send_export.disabled)
        self.assertTrue(self.view.member_select.disabled)


if __name__ == "__main__":
    unittest.main()

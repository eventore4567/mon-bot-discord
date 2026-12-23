"""23/12/2026, « le truc giveaway se supprime tout seul » : +clear effaçait le panneau d'un
giveaway en cours, et rien ne traçait sa publication."""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs import moderation
from cogs.giveaway_v2 import GiveawayBuilderView, GiveawayV2
from database.db import Database


def _message(mid):
    return SimpleNamespace(id=mid, pinned=False, created_at=discord.utils.utcnow(), content="x",
                           delete=AsyncMock(), author=SimpleNamespace(id=1))


def test_clear_garde_les_giveaways_en_cours_et_efface_les_termines(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / "g.db"))
        await db.connect()
        bot = SimpleNamespace(db=db)
        giveaway = GiveawayV2.__new__(GiveawayV2)
        giveaway.bot, giveaway._schema_ready = bot, False
        await giveaway.ensure_schema()
        for mid, etat in ((10, "actif"), (11, "termine")):
            await db.execute(
                "INSERT INTO giveaways_v2 (guild_id,channel_id,message_id,prize,end_at,status,created_by,created_at) "
                "VALUES (1,5,?,'Nitro',9999999999,?,1,1)", (mid, etat))
        bot.get_cog = lambda nom: giveaway if nom == "GiveawayV2" else None
        historique = [_message(mid) for mid in (13, 12, 11, 10, 9, 8)]

        class Salon:
            id = 5
            effaces: list[int] = []

            async def history(self, *, limit):
                for message in historique[:limit]:
                    yield message

            async def delete_messages(self, messages):
                self.effaces += [m.id for m in messages]
        ctx = SimpleNamespace(channel=Salon(), interaction=None, message=_message(99), guild=SimpleNamespace(id=1))
        cog = moderation.Moderation.__new__(moderation.Moderation)
        cog.bot, cog._typing_silencieux, cog._terminer_clear = bot, AsyncMock(), AsyncMock()
        try:
            with patch.object(moderation.panels, "texte_court", AsyncMock()) as dit:
                await cog._clear_salon(ctx, 5)
        finally:
            await db._conn.close()  # sinon un échec laisse le processus de test ouvert
        return ctx.channel.effaces, dit.await_args.args[1]
    effaces, texte = asyncio.run(scenario())
    assert effaces == [13, 12, 11, 9, 8, 99]
    assert texte == "5 message(s) supprimé(s). Le giveaway en cours est conservé."


def test_le_panneau_de_creation_expire_le_dit():
    async def scenario(url):
        vue = GiveawayBuilderView.__new__(GiveawayBuilderView)
        vue.message, vue._published_url = object(), url
        with patch("cogs.giveaway_v2.panels.editer", AsyncMock()) as editer:
            await vue.on_timeout()
        return editer.await_count
    assert asyncio.run(scenario(None)) == 1
    assert asyncio.run(scenario("https://discord.com/x")) == 0

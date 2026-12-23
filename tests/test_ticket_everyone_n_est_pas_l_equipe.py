"""23/12/2026 : @everyone choisi comme équipe donnait à tout le serveur les droits du staff."""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402

from cogs import integrity_hardening, ticket_claim_security, tickets  # noqa: E402
from database.db import Database  # noqa: E402
from services import ticket_transcript_staff_button as transcript  # noqa: E402

GID = 900
TOUS = SimpleNamespace(id=GID)


def _monde():
    guild = MagicMock(spec=discord.Guild, id=GID, owner_id=1, default_role=TOUS)
    guild.get_role = lambda rid: TOUS if rid == GID else None
    membre = MagicMock(spec=discord.Member, id=5, guild=guild, roles=[TOUS],
                       guild_permissions=discord.Permissions.none())
    return guild, membre


def test_everyone_n_ouvre_aucun_droit_du_staff():
    guild, membre = _monde()
    ligne = {"staff_role_id": GID}
    assert not transcript.staff_may_view(membre, guild, GID)

    async def scenario():
        db = SimpleNamespace(fetchone=AsyncMock(return_value=ligne), get_guild_config=AsyncMock(return_value=None))
        bot, ticket = SimpleNamespace(db=db), {"type_id": 3}
        assert not await integrity_hardening._ticket_staff_allowed(
            bot, SimpleNamespace(guild=guild, user=membre), ticket)
        salon = MagicMock(guild=guild, set_permissions=AsyncMock())
        with patch.object(ticket_claim_security, "_ticket_type", AsyncMock(return_value=ligne)), \
                patch.object(tickets, "get_button_settings", AsyncMock(return_value={})):
            cog = SimpleNamespace(bot=bot)
            assert not await ticket_claim_security._authorized_staff(
                cog, SimpleNamespace(guild=guild, user=membre), ticket, "claim")
            await ticket_claim_security._set_staff_role_visibility(cog, salon, ticket, visible=True)
            salon.set_permissions.assert_not_awaited()
            await ticket_claim_security._set_staff_role_visibility(cog, salon, ticket, visible=False)
        salon.set_permissions.assert_awaited_once()  # un ancien ticket public se referme
        assert salon.set_permissions.await_args.args[0] is TOUS
        assert salon.set_permissions.await_args.kwargs["overwrite"].view_channel is False

    asyncio.run(scenario())


def test_everyone_n_est_jamais_enregistre(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        try:
            await db.execute("INSERT INTO ticket_types (id, panel_id, guild_id, name) VALUES (3, 1, ?, 'Aide')", (GID,))
            cog = SimpleNamespace(bot=SimpleNamespace(db=db))
            for role, attendu in ((GID, None), (42, 42), (GID, 42)):
                await tickets.Tickets.reglages_communs(cog, 1, role)
                assert (await db.fetchone("SELECT staff_role_id r FROM ticket_types"))["r"] == attendu
        finally:
            await db.close()

    asyncio.run(scenario())

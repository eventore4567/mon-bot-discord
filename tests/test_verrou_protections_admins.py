"""29/12/2026 : « quand on met sanctionner les admins, les protections restent pour eux,
ils n'ont pas le droit de désactiver quand c'est activé »."""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import pytest  # noqa: E402

from cogs import security_verification_v71  # noqa: E402
from cogs.automod import AutoMod  # noqa: E402
from database.db import Database  # noqa: E402
from utils.checks import BotPermissionError  # noqa: E402
from utils.sentrix_trace import ACTOR  # noqa: E402

SERVEUR, PROPRIETAIRE, ADMIN, ROLE = 900000000000000001, 900000000000000002, 900000000000000003, 900000000000000004


def test_un_admin_ne_coupe_plus_les_protections_en_mode_strict(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        guild = SimpleNamespace(id=SERVEUR, owner_id=PROPRIETAIRE)
        bot = SimpleNamespace(db=db, user=None, get_guild=lambda i: guild if i == SERVEUR else None)
        automod = AutoMod(bot)

        async def agir(acteur, action):
            jeton = ACTOR.set((acteur, "menu") if acteur else None)
            try:
                await action()
            finally:
                ACTOR.reset(jeton)

        async def valeur():
            return (await db.get_automod(SERVEUR))["antinuke"]

        def couper():
            return db.set_automod(SERVEUR, "antinuke", 0)

        portes = (
            couper,
            lambda: db.add_automod_exempt_role(SERVEUR, ROLE),
            lambda: db.set_security_filter_policy(SERVEUR, "antispam", role_ids=[ROLE]),
            lambda: db.execute(
                "INSERT OR IGNORE INTO antinuke_whitelist (guild_id, user_id) VALUES (?, ?)", (SERVEUR, ADMIN)
            ),
            lambda: automod.definir_admins_soumis(SERVEUR, False, ADMIN),
            # Codex (PR 831) : intensité anti-raid, honeypot et seuil de vérification passaient encore.
            lambda: security_verification_v71.update_setting(bot, SERVEUR, "raid_intensity", "low", ADMIN),
            # Codex (PR 831) : le CAPTCHA se coupait encore depuis l'écran de vérification.
            lambda: db.set_guild_config(SERVEUR, "verify_captcha_enabled", 0),
            lambda: db.execute("DELETE FROM sentrix_spam_thresholds WHERE guild_id = ?", (SERVEUR,)),
            lambda: db.execute("DELETE FROM blacklist_words WHERE guild_id = ? AND word = ?", (SERVEUR, "x")),
            lambda: db.execute("UPDATE module_settings SET enabled=0 WHERE guild_id=? AND module=?", (SERVEUR, "security")),
        )
        try:
            # Option coupée : un admin règle les protections comme avant.
            await db.set_automod(SERVEUR, "antinuke", 1)
            await agir(ADMIN, couper)
            assert await valeur() == 0

            await db.set_automod(SERVEUR, "antinuke", 1)
            await agir(PROPRIETAIRE, lambda: automod.definir_admins_soumis(SERVEUR, True, PROPRIETAIRE))
            for porte in portes:
                with pytest.raises(BotPermissionError):
                    await agir(ADMIN, porte)
            assert await valeur() == 1 and await automod.admins_soumis(SERVEUR)
            assert not await db.list_automod_exempt_roles(SERVEUR)

            # Lecture, SentriX lui-même et propriétaire : rien ne change.
            await agir(ADMIN, lambda: db.get_automod(SERVEUR))
            await agir(ADMIN, lambda: db.set_guild_config(SERVEUR, "welcome_message", "Bonjour"))
            await agir(ADMIN, lambda: security_verification_v71.settings(bot, SERVEUR))
            # Durcir la liste de mots reste permis à un admin.
            await agir(ADMIN, lambda: db.execute(
                "INSERT INTO blacklist_words (guild_id, word) VALUES (?, ?)", (SERVEUR, "x")
            ))
            await agir(None, lambda: db.set_automod(SERVEUR, "antiraid", 1))
            await agir(PROPRIETAIRE, couper)
            assert await valeur() == 0
        finally:
            await db.close()

    asyncio.run(scenario())


def test_celui_qui_clique_voit_le_refus_meme_si_l_ecran_avale_l_erreur():
    from unittest.mock import AsyncMock, Mock

    import discord

    from cogs import trace as cog_trace
    from utils import sentrix_trace, verrou_protections

    cog_trace._install_actor_on_components()

    async def scenario():
        interaction = Mock(spec=discord.Interaction)
        interaction.user = SimpleNamespace(id=ADMIN)
        interaction.response = SimpleNamespace(is_done=lambda: True)
        interaction.followup = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(id=SERVEUR, owner_id=PROPRIETAIRE)
        automod = SimpleNamespace(
            bot=SimpleNamespace(get_guild=lambda i: guild), admins_soumis=AsyncMock(return_value=True),
            peut_changer_mode_strict=AutoMod.peut_changer_mode_strict,
        )

        class Vue(discord.ui.View):
            async def interaction_check(self, _):
                return True

        async def avale(_):
            assert sentrix_trace.ACTOR.get() == (ADMIN, "menu")
            try:
                await verrou_protections.verifier(automod, (0, SERVEUR))
            except Exception:
                pass

        bouton = discord.ui.Button(label="x")
        bouton.callback = avale
        vue = Vue()
        vue.add_item(bouton)
        await vue._scheduled_task(bouton, interaction)
        interaction.followup.send.assert_awaited_once()
        assert "propriétaire du serveur" in interaction.followup.send.await_args.args[0]

    asyncio.run(scenario())


def test_le_dashboard_repond_403_et_la_commande_affiche_le_motif():
    import json
    from unittest.mock import AsyncMock, patch

    from discord.ext import commands

    import main
    from utils import verrou_protections
    from web import dashboard

    async def scenario():
        async def handler(_requete):
            assert ACTOR.get() == (ADMIN, "dashboard")
            raise BotPermissionError(verrou_protections.MESSAGE)

        requete = SimpleNamespace(method="POST", path="/api/x")
        with patch.object(dashboard, "_require_session", return_value=({"user": {"id": str(ADMIN)}}, None)):
            reponse = await dashboard.config_actor(requete, handler)
        assert reponse.status == 403
        assert "propriétaire du serveur" in json.dumps(json.loads(reponse.text), ensure_ascii=False)

        # discord.py enveloppe l'erreur levée dans une commande.
        ctx = SimpleNamespace(send=AsyncMock())
        erreur = commands.CommandInvokeError(BotPermissionError(verrou_protections.MESSAGE))
        classe = next(c for c in vars(main).values() if isinstance(c, type) and "on_command_error" in vars(c))
        await classe.on_command_error(SimpleNamespace(), ctx, erreur)
        assert "propriétaire du serveur" in ctx.send.await_args.args[0]

    asyncio.run(scenario())


def test_la_base_se_charge_sans_le_bot():
    """Les outils ouvrent la base sans jeton Discord : le verrou ne doit rien leur imposer."""
    import subprocess
    import sys

    code = "import sys, database.db; sys.exit('utils' in sys.modules)"
    env = {k: v for k, v in os.environ.items() if k != "DISCORD_TOKEN"}
    assert subprocess.run([sys.executable, "-c", code], env=env, cwd=os.getcwd()).returncode == 0

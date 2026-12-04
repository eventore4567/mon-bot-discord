"""04/12/2026 : raid réel par un bot invité avec « Administrateur ».

1. Il passait l'anti-bot : l'immunité « accès total » couvrait aussi les bots.
2. Ses « @everyone @here discord.gg/… » ne passaient par aucun filtre.
3. Son ban échouait (rôle au-dessus de SentriX) et la restauration se relançait
   toutes les 20 s pendant qu'il continuait : salons en double.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402

from cogs.antinuke_emergency_v55 import AntiNukeEmergencyV55  # noqa: E402
from cogs.automod import AutoMod  # noqa: E402

OWNER, SENTRIX, RAIDER = 1, 2, 666


def _guild():
    guild = Mock(spec=discord.Guild)
    guild.id = 10
    guild.owner_id = OWNER
    guild.owner = None
    guild.name = "Serveur"
    return guild


def _bot_admin(guild):
    bot = Mock(spec=discord.Member)
    bot.id = RAIDER
    bot.bot = True
    bot.guild = guild
    bot.roles = []
    bot.guild_permissions = SimpleNamespace(administrator=True, manage_guild=True)
    return bot


def _cog():
    bot = SimpleNamespace(user=SimpleNamespace(id=SENTRIX), db=SimpleNamespace(fetchone=AsyncMock(return_value=None)))
    cog = AutoMod(bot)
    cog.get_automod_cached = AsyncMock(return_value={"antibot": 1, "antinuke": 1, "antiraid": 0})
    cog._bot_is_allowlisted = AsyncMock(return_value=False)
    return cog


def test_un_bot_administrateur_qui_arrive_est_expulse():
    guild = _guild()
    raider = _bot_admin(guild)
    raider.kick = AsyncMock()
    cog = _cog()
    cog._recent_raid_joins = SimpleNamespace(first_join=lambda *_a: True)
    cog.get_audit_actor = AsyncMock(return_value=None)
    cog.add_risk_signal = AsyncMock()
    cog._journal_arrivee = AsyncMock()
    asyncio.run(cog.on_member_join(raider))
    raider.kick.assert_awaited_once()


def test_message_de_raid_d_un_bot_supprime_et_sanctionne():
    guild = _guild()
    raider = _bot_admin(guild)
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    message = SimpleNamespace(
        id=5, guild=guild, author=raider, webhook_id=None, mention_everyone=True,
        content="@everyone @here https://discord.gg/A5qswUUweE", delete=AsyncMock(),
    )
    assert asyncio.run(cog._message_de_bot_raideur(message)) is True
    message.delete.assert_awaited_once()
    cog.punish_nuker.assert_awaited_once()


def test_un_bot_autorise_peut_pinguer():
    guild = _guild()
    cog = _cog()
    cog._bot_is_allowlisted = AsyncMock(return_value=True)
    cog.punish_nuker = AsyncMock()
    message = SimpleNamespace(
        id=5, guild=guild, author=_bot_admin(guild), webhook_id=None, mention_everyone=True,
        content="@everyone https://discord.gg/abc", delete=AsyncMock(),
    )
    assert asyncio.run(cog._message_de_bot_raideur(message)) is False
    message.delete.assert_not_awaited()


def test_pas_de_restauration_tant_que_l_auteur_est_present_puis_apres_son_ban():
    guild = _guild()
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=False)  # ban et kick refusés
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur.restore_burst = AsyncMock()
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    import cogs.security_v2_runtime as sv2

    ancien, sv2._write_incident = sv2._write_incident, AsyncMock()
    try:
        asyncio.run(cog.punish_nuker(guild, RAIDER, "Création massive de salons"))
    finally:
        sv2._write_incident = ancien
    restaurateur.restore_burst.assert_not_awaited()

    # Le propriétaire bannit le bot à la main : la restauration part, une fois.
    restaurateur._context = AsyncMock(return_value=(None, None))
    asyncio.run(restaurateur.on_member_ban(guild, SimpleNamespace(id=RAIDER)))
    asyncio.run(restaurateur.on_member_remove(SimpleNamespace(guild=guild, id=RAIDER)))
    restaurateur.restore_burst.assert_awaited_once()


def test_everyone_en_texte_brut_sans_vraie_mention_n_est_pas_sanctionne():
    guild = _guild()
    cog = _cog()
    cog.punish_nuker = AsyncMock()
    message = SimpleNamespace(
        id=5, guild=guild, author=_bot_admin(guild), webhook_id=None, mention_everyone=False,
        content="`@everyone` https://discord.gg/abc", delete=AsyncMock(),
    )
    assert asyncio.run(cog._message_de_bot_raideur(message)) is False
    cog.punish_nuker.assert_not_awaited()


def test_auteur_deja_parti_restauration_immediate():
    guild = _guild()
    guild.get_member = Mock(return_value=None)
    cog = _cog()
    cog.is_antinuke_exempt = AsyncMock(return_value=False)
    cog._sanctionner_nuker = AsyncMock(return_value=False)
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur.restore_burst = AsyncMock()
    cog.bot.get_cog = lambda nom: restaurateur if nom == "AntiNukeEmergencyV55" else None
    import cogs.security_v2_runtime as sv2

    ancien, sv2._write_incident = sv2._write_incident, AsyncMock()
    try:
        asyncio.run(cog.punish_nuker(guild, RAIDER, "Création massive de salons"))
    finally:
        sv2._write_incident = ancien
    restaurateur.restore_burst.assert_awaited_once()


def _entree(cible_id, age_s=0):
    import datetime as dt

    return SimpleNamespace(
        user=SimpleNamespace(id=RAIDER),
        created_at=discord.utils.utcnow() - dt.timedelta(seconds=age_s),
        target=SimpleNamespace(id=cible_id),
    )


def test_rafale_de_20_salons_chaque_salon_retrouve_son_auteur():
    """Le salon n°3 d'une rafale de 20 est la 18e entrée de l'audit log."""
    guild = _guild()
    entrees = [_entree(1000 + i, age_s=20) for i in reversed(range(20))]

    def audit_logs(limit, action):
        async def gen():
            for e in entrees[:limit]:
                yield e
        return gen()

    guild.audit_logs = audit_logs
    cog = _cog()
    acteur = asyncio.run(cog.get_audit_actor(guild, discord.AuditLogAction.channel_create, 1002))
    assert acteur is not None and acteur.id == RAIDER


def test_salon_cree_sans_auteur_immediat_rattrape_plus_tard():
    guild = _guild()
    restaurateur = AntiNukeEmergencyV55(SimpleNamespace())
    restaurateur._context = AsyncMock(return_value=(None, None))
    restaurateur._schedule_late_record = Mock()
    salon = SimpleNamespace(guild=guild, id=77, name="nuked", type=discord.ChannelType.text)
    asyncio.run(restaurateur.on_guild_channel_create(salon))
    restaurateur._schedule_late_record.assert_called_once()


def test_ancienne_entree_sur_la_meme_cible_n_accuse_personne():
    guild = _guild()
    vieille = _entree(1002, age_s=600)

    def audit_logs(limit, action):
        async def gen():
            yield vieille
        return gen()

    guild.audit_logs = audit_logs
    cog = _cog()
    assert asyncio.run(cog.get_audit_actor(guild, discord.AuditLogAction.channel_update, 1002)) is None


def test_dix_ecouteurs_pour_un_salon_une_seule_lecture_audit_log():
    """Chaque lecture en trop rapprochait SentriX de la limite globale Discord."""
    guild = _guild()
    appels = []

    def audit_logs(limit, action):
        appels.append(action)

        async def gen():
            yield _entree(1002)
        return gen()

    guild.audit_logs = audit_logs
    cog = _cog()

    async def scenario():
        return await asyncio.gather(*[
            cog.get_audit_actor(guild, discord.AuditLogAction.channel_create, 1002) for _ in range(10)
        ])

    acteurs = asyncio.run(scenario())
    assert all(a is not None and a.id == RAIDER for a in acteurs)
    assert len(appels) == 1


def test_onboarding_lu_une_fois_pour_vingt_salons():
    from sentrix_verification_v96 import VerificationConfigV96

    cog = VerificationConfigV96(SimpleNamespace())
    guild = SimpleNamespace(
        id=10,
        onboarding=AsyncMock(return_value=SimpleNamespace(default_channels=[], prompts=[])),
        rules_channel=None, public_updates_channel=None,
    )

    async def scenario():
        for _ in range(20):
            await cog._onboarding_protected_ids(guild)

    asyncio.run(scenario())
    assert guild.onboarding.await_count == 1

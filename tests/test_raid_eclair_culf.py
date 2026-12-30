"""30/12/2026 : raid « culf » du serveur de test, 37 salons rasés en 3 s.

Journaux de production : chaque salon faisait relire le journal d'audit par plusieurs
écouteurs, Discord répondait 429 à tout le bot, chaque action comptée attendait quatre
requêtes en base, puis les salons du raid partaient un par un avant toute restauration
(39 s). Et l'événement « wrecked by culf » restait affiché.
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import pytest  # noqa: E402

from cogs import antinuke_emergency_v55 as v55, security_v2_runtime  # noqa: E402
from cogs.automod import AutoMod  # noqa: E402
from database.pg_backend import PgConnection  # noqa: E402
from tests.test_antinuke_lent_et_bots import AUTEUR, SENTRIX, Base, JOUR, _id  # noqa: E402
from utils import audit_correlation, audit_entries  # noqa: E402

SUPPRESSION = discord.AuditLogAction.channel_delete


class BaseLente(Base):
    """Une base chargée par le raid : 50 ms par requête."""

    async def execute(self, q, a=()):
        await asyncio.sleep(0.05)
        return await super().execute(q, a)

    async def fetchone(self, q, a=()):
        await asyncio.sleep(0.05)
        return await super().fetchone(q, a)


@pytest.fixture(autouse=True)
def _memoire_vide():
    # getattr : la preuve sur l'ancien code doit échouer sur le comportement, pas ici.
    getattr(audit_entries, "_recues", {}).clear()


def _monde():
    lien = SimpleNamespace(db=BaseLente(), user=SimpleNamespace(id=SENTRIX))
    automod = AutoMod(lien)
    lien.get_cog = {"Automod": automod}.get
    v55._patch_audit_actor(lien)
    security_v2_runtime._patch_dynamic_counter(lien)
    raideur = SimpleNamespace(id=AUTEUR, bot=True, name="culf")
    lectures = []

    async def audit_refuse(**k):
        lectures.append(k)
        raise discord.HTTPException(SimpleNamespace(status=429, reason="x"), "limite")
        yield

    guild = SimpleNamespace(
        id=10, name="Serveur de k", channels=[], get_member=lambda _i: raideur, audit_logs=audit_refuse,
        me=SimpleNamespace(guild_permissions=discord.Permissions.all()),
    )
    automod.get_automod_cached = AsyncMock(return_value={"antinuke": 1})
    automod.is_antinuke_exempt = AsyncMock(return_value=False)
    automod._bot_is_allowlisted = AsyncMock(return_value=False)
    return automod, guild, raideur, lectures


def _entree(guild, auteur, cible, action=SUPPRESSION):
    return SimpleNamespace(
        guild=guild, action=action, user=auteur, user_id=auteur.id, _target_id=cible, created_at=discord.utils.utcnow()
    )


def test_raideur_trouve_en_direct_meme_quand_discord_refuse_le_journal():
    automod, guild, raideur, lectures = _monde()
    debut = time.monotonic()
    sanctions = []

    async def punir(*_a, **_k):
        sanctions.append(time.monotonic() - debut)

    automod.punish_nuker = punir

    async def un_salon(n):
        cible = _id(30 * JOUR, n)
        await asyncio.sleep(n * 0.03)
        ecouteur = asyncio.create_task(
            automod.on_guild_channel_delete(SimpleNamespace(id=cible, name="salon", guild=guild))
        )
        await asyncio.sleep(0.1)  # Discord envoie l'entrée juste après
        await automod.on_audit_log_entry_create(_entree(guild, raideur, cible))
        await ecouteur

    async def scenario():
        nonlocal debut
        debut = time.monotonic()
        await asyncio.gather(*(un_salon(n) for n in range(37)))
        await asyncio.sleep(0.2)

    asyncio.run(scenario())
    assert sanctions and sanctions[0] < 0.5, sanctions[:1]
    # Seule lecture permise : « ce bot a-t-il créé ces salons ? », une fois pour tout le raid.
    assert len(lectures) <= 1


def test_logs_et_entrees_directes(monkeypatch):
    monkeypatch.setattr(audit_entries, "ATTENTE_S", 0.05)
    _automod, guild, raideur, lectures = _monde()

    async def scenario():
        audit_entries.noter(_entree(guild, raideur, 5))
        trouve = await audit_correlation.correlate_audit_entry(guild, SUPPRESSION, target_id=5)
        assert trouve.actor is raideur and not lectures
        # Autre salon, autre serveur, auteur inconnu : jamais deviné.
        assert await audit_entries.attendre(10, SUPPRESSION, 6) is None
        assert await audit_entries.attendre(11, SUPPRESSION, 5) is None
        inconnu = _entree(guild, raideur, 7)
        inconnu.user = None
        audit_entries.noter(inconnu)
        assert await audit_entries.attendre(10, SUPPRESSION, 7) is None
        # Rôles d'un membre : l'entrée gardée peut être celle d'avant, le journal décide.
        role = discord.AuditLogAction.member_role_update
        audit_entries.noter(_entree(guild, raideur, 8, role))
        assert (await audit_correlation.correlate_audit_entry(guild, role, target_id=8)).actor is None
        assert lectures and not audit_entries._attentes

    asyncio.run(scenario())


def test_webhooks_du_raid_lus_en_direct(monkeypatch):
    monkeypatch.setattr(audit_entries, "ATTENTE_S", 0.02)
    _automod, guild, raideur, lectures = _monde()
    creation, retrait = discord.AuditLogAction.webhook_create, discord.AuditLogAction.webhook_delete

    async def lire(action, limite=2):
        return [e._target_id async for e in audit_entries.webhooks(guild, action, limite)]

    async def scenario():
        with pytest.raises(discord.HTTPException):
            await lire(creation)  # rien reçu en direct : le journal, comme avant
        lectures.clear()
        for cible in (1, 2, 3):
            audit_entries.noter(_entree(guild, raideur, cible, creation))
        assert await lire(creation) == [3, 2] and await lire(retrait) == [] and not lectures

    asyncio.run(scenario())


def test_seuil_change_pris_en_compte_aussitot():
    lien = SimpleNamespace(db=Base())
    lien.db.c.executescript(
        "DROP TABLE antinuke_policy; CREATE TABLE antinuke_policy(guild_id INTEGER PRIMARY KEY, "
        "action_threshold, window_seconds, updated_by, updated_at);"
    )

    async def scenario():
        assert (await security_v2_runtime._policy_en_cache(lien, 10))["action_threshold"] == 3
        await security_v2_runtime.set_policy(lien, 10, threshold=5, window=20, updated_by=1)
        assert (await security_v2_runtime._policy_en_cache(lien, 10))["action_threshold"] == 5

    asyncio.run(scenario())


def test_ban_avant_le_retrait_des_roles(monkeypatch):
    lien = SimpleNamespace(db=Base(), user=SimpleNamespace(id=SENTRIX))
    automod = AutoMod(lien)
    ordre = []
    role = SimpleNamespace(managed=False, permissions=discord.Permissions(administrator=True))
    membre = SimpleNamespace(id=AUTEUR, roles=[role], remove_roles=AsyncMock(side_effect=lambda *a, **k: ordre.append("rôles")))
    guild = SimpleNamespace(
        id=10, name="S", owner=None, owner_id=1, default_role=object(), get_member=lambda _i: membre,
        ban=AsyncMock(side_effect=lambda *a, **k: ordre.append("ban")),
    )
    journal = asyncio.Event()

    async def journal_lent(*_a, **_k):
        await journal.wait()

    automod._journal_securite = journal_lent

    async def scenario():
        # Rend la main sans attendre le journal : la restauration peut commencer.
        return await asyncio.wait_for(automod._sanctionner_nuker(guild, AUTEUR, "raid"), 1)

    assert asyncio.run(scenario()) is True
    assert ordre == ["ban"]


def _restaurateur():
    r = v55.AntiNukeEmergencyV55(SimpleNamespace(db=Base(), user=SimpleNamespace(id=SENTRIX)))
    return r


def test_evenement_du_raideur_supprime_pas_celui_des_autres():
    maintenant = discord.utils.utcnow()

    def evenement(createur, bot, age_s):
        return SimpleNamespace(
            id=1, creator_id=createur, creator=SimpleNamespace(bot=bot),
            created_at=maintenant - timedelta(seconds=age_s), delete=AsyncMock(),
        )

    raid, ancien_du_bot = evenement(AUTEUR, True, 5), evenement(AUTEUR, True, 9000)
    autre, compte_vole = evenement(7, False, 5), evenement(8, False, 9000)
    refuse = evenement(AUTEUR, True, 5)
    refuse.delete.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="x"), "non")
    guild = SimpleNamespace(id=10, scheduled_events=[refuse, raid, ancien_du_bot, autre, compte_vole])
    r, depuis = _restaurateur(), int(time.time()) - 180
    asyncio.run(r._supprimer_evenements(guild, AUTEUR, depuis))
    asyncio.run(r._supprimer_evenements(guild, 8, depuis))
    raid.delete.assert_awaited_once()
    ancien_du_bot.delete.assert_awaited_once()
    autre.delete.assert_not_awaited()
    compte_vole.delete.assert_not_awaited()


def test_salons_du_raid_retires_ensemble():
    en_cours = pic = 0

    async def supprimer(**_k):
        nonlocal en_cours, pic
        en_cours += 1
        pic = max(pic, en_cours)
        await asyncio.sleep(0.01)
        en_cours -= 1

    salons = {n: SimpleNamespace(id=n, name="culf", delete=supprimer) for n in range(1, 25)}

    async def audit(**_k):
        for n in salons:
            yield SimpleNamespace(action=discord.AuditLogAction.channel_create, target=SimpleNamespace(id=n))

    guild = SimpleNamespace(id=10, get_channel=salons.get, audit_logs=audit)
    bilan = asyncio.run(_restaurateur()._balayage_audit(guild, AUTEUR, int(time.time()), {}))
    assert bilan["channels_deleted"] == 24 and pic == v55.SUPPRESSIONS_PARALLELES


@pytest.mark.parametrize("nombre,ensemble", [(60, True), (490, False)])
def test_vrais_salons_recrees_sans_attendre_le_menage(nombre, ensemble):
    r, ordre = _restaurateur(), []

    async def menage(*_a, **_k):
        ordre.append("ménage")
        await asyncio.sleep(0.02)
        ordre.append("fin du ménage")
        return {}

    async def recreer(*_a, **_k):
        ordre.append("salons")
        return {}

    r._balayage_audit, r._restaurer_depuis_empreinte = menage, recreer
    r._rollback_once = AsyncMock(return_value={})
    r._reconcile_restored_channels = r._send_summary = AsyncMock()
    guild = SimpleNamespace(id=10, channels=[None] * nombre, scheduled_events=[])
    asyncio.run(r.restore_burst(guild, AUTEUR, "raid"))
    # Presque plein (500 salons au plus) : Discord refuserait les nouveaux, on fait d'abord de la place.
    assert (ordre.index("salons") < ordre.index("fin du ménage")) is ensemble


def test_creation_en_rafale_comptee_avant_la_base():
    r, ordre = _restaurateur(), []
    r._surveiller_rafale_creations = Mock(side_effect=lambda *_a: ordre.append("compte"))
    r.bot.db.execute = AsyncMock(side_effect=lambda *_a: ordre.append("base"))
    asyncio.run(r._record(SimpleNamespace(id=10), AUTEUR, "channel_create", 5))
    assert ordre[0] == "compte" and "base" in ordre


def test_table_deja_creee_plus_retraduite(monkeypatch):
    connexion = PgConnection.__new__(PgConnection)
    connexion._tx, connexion._ddl_idempotents = None, {"CREATE TABLE IF NOT EXISTS t (a INTEGER)"}
    monkeypatch.setattr("database.pg_dialect.translate", Mock(side_effect=AssertionError("retraduite")))
    asyncio.run(connexion.execute("CREATE TABLE IF NOT EXISTS t (a INTEGER)"))

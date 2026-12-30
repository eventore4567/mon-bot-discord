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
        id=cible, guild=guild, action=action, user=auteur, user_id=auteur.id, _target_id=cible, target=SimpleNamespace(id=cible), created_at=discord.utils.utcnow()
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


def test_webhooks_du_raid_une_lecture_pour_tous():
    creation, lectures = discord.AuditLogAction.webhook_create, []

    async def journal(**k):
        lectures.append(k)
        for n in (3, 2, 1):
            yield SimpleNamespace(id=n)

    guild = SimpleNamespace(id=10, audit_logs=journal)

    async def lire(limite):
        return [e.id async for e in audit_entries.webhooks(guild, creation, limite)]

    async def scenario():
        assert await asyncio.gather(*(lire(2) for _ in range(20)), lire(25)) == [[3, 2]] * 20 + [[3, 2, 1]]
        assert len(lectures) == 1
        await lire(2)  # un webhook créé après a sa propre lecture
        assert len(lectures) == 2

    asyncio.run(scenario())


def test_entree_precedente_jamais_reutilisee_pour_une_modification():
    """Alerte de sécurité : un rôle modifié par SentriX, puis par le raideur dans la foulée."""
    _automod, guild, raideur, _lectures = _monde()
    sentrix = SimpleNamespace(id=SENTRIX, bot=True, name="SentriX")
    ban, unban = discord.AuditLogAction.ban, discord.AuditLogAction.unban

    async def scenario():
        for action in (discord.AuditLogAction.role_update, discord.AuditLogAction.channel_update):
            audit_entries.noter(_entree(guild, sentrix, 5, action))
            assert await audit_entries.attendre(10, action, 5) is None
        # Même membre banni, débanni, puis rebanni par un autre.
        audit_entries.noter(_entree(guild, sentrix, 6, ban))
        assert audit_entries.recue(10, ban, 6).user is sentrix
        audit_entries.noter(_entree(guild, raideur, 6, unban))
        assert audit_entries.recue(10, ban, 6) is None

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
    def evenement(createur, bot, age_s):
        # spec : un attribut absent de discord.py doit faire échouer le test.
        e = Mock(spec=discord.ScheduledEvent)
        e.id, e.creator_id = _id(age_s), createur
        e.creator = None if bot is None else SimpleNamespace(bot=bot)
        e.delete = AsyncMock()
        return e

    raid, ancien_du_bot = evenement(AUTEUR, True, 5), evenement(AUTEUR, True, 9000)
    autre, compte_vole, du_vole = evenement(7, False, 5), evenement(8, False, 9000), evenement(8, None, 5)
    refuse = evenement(AUTEUR, True, 5)
    refuse.delete.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="x"), "non")
    casse = evenement(AUTEUR, True, 5)
    casse.delete.side_effect = RuntimeError("connexion coupée")  # ne doit rien interrompre
    guild = SimpleNamespace(id=10, scheduled_events=[refuse, casse, raid, ancien_du_bot, autre, compte_vole, du_vole])
    r, depuis = _restaurateur(), int(time.time()) - 180
    asyncio.run(r._supprimer_evenements(guild, AUTEUR, depuis))
    asyncio.run(r._supprimer_evenements(guild, 8, depuis))
    for supprime in (raid, ancien_du_bot, du_vole):
        supprime.delete.assert_awaited_once()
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


def test_un_webhook_compte_une_fois_et_pour_son_auteur():
    """La lecture partagée ne doit pas compter dix fois la dernière entrée, celle d'un innocent."""
    from cogs import bot_mastery_runtime as mastery

    innocent = SimpleNamespace(id=7, bot=False)
    raideur = SimpleNamespace(id=AUTEUR, bot=True)

    def entree(n, auteur, salon):
        return SimpleNamespace(
            id=n, user=auteur, created_at=discord.utils.utcnow(), target=SimpleNamespace(id=n, channel_id=salon)
        )

    async def journal(*, action, **_k):
        if action is discord.AuditLogAction.webhook_create:
            for e in (entree(9, innocent, 99), *(entree(n, raideur, 50) for n in (3, 2, 1))):
                yield e

    guild = SimpleNamespace(id=10, audit_logs=journal, get_member=lambda _i: None)
    automod = SimpleNamespace(
        get_automod_cached=AsyncMock(return_value={"antinuke": 1}), is_antinuke_exempt=AsyncMock(return_value=False)
    )
    cog = SimpleNamespace(
        bot=SimpleNamespace(get_cog=lambda _n: automod), _webhooks_comptes=__import__("collections").deque(maxlen=500),
        _record_nuke=AsyncMock(return_value=False), _trigger_nuke=AsyncMock(), _record_runtime_error=AsyncMock(),
    )
    ecouteur = next(
        c for c in vars(mastery).values() if isinstance(c, type) and "on_webhooks_update" in vars(c)
    ).on_webhooks_update

    async def scenario():
        await asyncio.gather(*(ecouteur(cog, SimpleNamespace(id=50, guild=guild)) for _ in range(5)))

    asyncio.run(scenario())
    cog._record_runtime_error.assert_not_awaited()
    assert sorted(a.args[1:4:2] for a in cog._record_nuke.await_args_list) == [(AUTEUR, 1), (AUTEUR, 2), (AUTEUR, 3)]


def test_actions_deja_comptees_ne_comptent_pas_deux_fois():
    """Codex, PR 834 : écrites après la remise à zéro, elles relançaient une sanction."""
    automod, guild, _raideur, _lectures = _monde()

    async def scenario():
        trois = await asyncio.gather(*(automod.record_nuke_action(guild, 77) for _ in range(3)))
        await asyncio.sleep(1)
        assert sorted(trois) == [False, False, True]
        assert automod.bot.db.c.execute("SELECT COUNT(*) FROM antinuke_events").fetchone()[0] == 0
        assert await automod.record_nuke_action(guild, 77) is False
        # Quatre d'un coup, puis deux : la quatrième ouvre un nouveau compte, la sixième le remplit.
        quatre = await asyncio.gather(*(automod.record_nuke_action(guild, 78) for _ in range(4)))
        assert sorted(quatre) == [False, False, False, True]
        assert await automod.record_nuke_action(guild, 78) is False
        assert await automod.record_nuke_action(guild, 78) is True
        # Redémarrage en plein raid : deux actions déjà en base, puis trois d'un coup.
        await asyncio.sleep(0.5)  # la remise à zéro précédente rend le verrou
        automod.bot.db.c.executemany("INSERT INTO antinuke_events VALUES (10, 79, ?)", [(int(time.time()),)] * 2)
        trois = await asyncio.gather(*(automod.record_nuke_action(guild, 79) for _ in range(3)))
        assert sorted(trois) == [False, False, True]
        assert [await automod.record_nuke_action(guild, 79) for _ in range(3)] == [False, False, True]
        # Et une seule action de plus suffit quand la base en connaît déjà deux.
        automod.bot.db.c.executemany("INSERT INTO antinuke_events VALUES (10, 80, ?)", [(int(time.time()),)] * 2)
        assert await automod.record_nuke_action(guild, 80) is True

    asyncio.run(scenario())


def test_seuil_change_depuis_le_dashboard_pris_en_compte_aussitot(monkeypatch):
    """Codex, PR 834 : le dashboard écrivait à côté, l'ancien seuil restait 30 s en mémoire."""
    from aiohttp import web

    from web import setup_center_security_v2 as page

    monkeypatch.setattr(page, "_INSTALLED", False)
    proprietaire = SimpleNamespace(owner_id=1)
    tableau = SimpleNamespace(
        build_app=lambda _bot: web.Application(), _require_csrf=lambda *_a: None,
        _manageable_guild=AsyncMock(return_value=({"user": {"id": "1"}}, proprietaire, None)),
        _json_error=lambda message, code: web.json_response({"erreur": message}, status=code),
    )
    page.install(tableau, SimpleNamespace(SETUP_CENTER_HTML="", SETUP_CENTER_JS=""))
    app = tableau.build_app(None)
    modifier = next(r.handler for r in app.router.routes() if r.method == "PUT")
    lien = SimpleNamespace(db=Base())
    lien.db.c.execute("DROP TABLE antinuke_policy")
    requete = SimpleNamespace(
        app={"bot": lien}, match_info={"guild_id": "10"},
        json=AsyncMock(return_value={"action_threshold": 9, "window_seconds": 20}),
    )

    async def scenario():
        await page._ensure_dashboard_tables(lien)
        assert (await security_v2_runtime._policy_en_cache(lien, 10))["action_threshold"] == 3
        assert (await modifier(requete)).status == 200
        assert (await security_v2_runtime._policy_en_cache(lien, 10))["action_threshold"] == 9

    asyncio.run(scenario())


def test_role_modifie_deux_fois_chacun_son_auteur():
    """Alerte de sécurité : l'ancien cache rendait le premier auteur, exempté, pour l'attaquant."""
    automod, guild, raideur, _lectures = _monde()
    exempte = SimpleNamespace(id=1, bot=False)
    auteurs = []

    async def journal(*, action, **_k):
        for auteur in reversed(auteurs):
            yield _entree(guild, auteur, 5, action)

    guild.audit_logs = journal

    async def scenario():
        for action in (discord.AuditLogAction.role_update, discord.AuditLogAction.channel_update):
            auteurs[:] = [exempte]
            assert await automod.get_audit_actor(guild, action, 5) is exempte
            auteurs.append(raideur)
            assert await automod.get_audit_actor(guild, action, 5) is raideur
        ban = discord.AuditLogAction.ban
        auteurs[:] = [exempte]
        assert await automod.get_audit_actor(guild, ban, 5) is exempte
        audit_entries.noter(_entree(guild, raideur, 5, discord.AuditLogAction.unban))
        auteurs.append(raideur)
        assert await automod.get_audit_actor(guild, ban, 5) is raideur
        # Débanni PUIS rebanni avant la question : l'entrée la plus récente passe avant le cache.
        auteurs[:] = [exempte]
        audit_entries._recues.clear()
        assert await automod.get_audit_actor(guild, ban, 5) is raideur  # encore en cache
        audit_entries.noter(_entree(guild, raideur, 5, discord.AuditLogAction.unban))
        audit_entries.noter(_entree(guild, exempte, 5, ban))
        assert await automod.get_audit_actor(guild, ban, 5) is exempte

    asyncio.run(scenario())


def test_tous_les_webhooks_du_raid_notes_pour_etre_retires(monkeypatch):
    notes = []

    async def noter(_bot, _guild, auteur, _type, cible, _details):
        notes.append((auteur, cible))

    monkeypatch.setattr(security_v2_runtime, "_record_rollback", noter)
    lectures = []

    async def journal(**k):
        lectures.append(k)
        for n, auteur, salon in ((9, 7, 50), (8, AUTEUR, 99), (3, AUTEUR, 50), (2, AUTEUR, 50)):
            yield SimpleNamespace(
                id=n, user=SimpleNamespace(id=auteur), created_at=discord.utils.utcnow(),
                target=SimpleNamespace(id=n, channel_id=salon), action=k["action"],
            )

    guild = SimpleNamespace(id=10, audit_logs=journal)
    automod = SimpleNamespace(
        get_automod_cached=AsyncMock(return_value={"antinuke": 1}),
        is_antinuke_exempt=AsyncMock(side_effect=lambda _g, a: a.id == 7),
    )
    cog = SimpleNamespace(bot=SimpleNamespace(
        get_cog=lambda _n: automod, db=SimpleNamespace(fetchone=AsyncMock(return_value=None))
    ))
    asyncio.run(security_v2_runtime.SecurityV2Runtime.on_webhooks_update(cog, SimpleNamespace(id=50, guild=guild)))
    assert notes == [(AUTEUR, 3), (AUTEUR, 2)]


def test_webhooks_simultanes_partagent_la_lecture_de_l_antinuke():
    from cogs import security_runtime_hardening as durci

    lectures = []

    async def journal(**k):
        lectures.append(k)
        return
        yield

    automod = SimpleNamespace(get_automod_cached=AsyncMock(return_value={"antinuke": 1}))
    classe = next(c for c in vars(durci).values() if isinstance(c, type) and "on_webhooks_update" in vars(c))
    cog = SimpleNamespace(
        bot=SimpleNamespace(get_cog=lambda _n: automod), _seen_webhook_audit={},
        _webhook_audit_locks=__import__("collections").defaultdict(asyncio.Lock),
    )
    guild = SimpleNamespace(id=10, audit_logs=journal)

    async def scenario():
        await asyncio.gather(*(classe.on_webhooks_update(cog, SimpleNamespace(id=n, guild=guild)) for n in range(10)))

    asyncio.run(scenario())
    assert len(lectures) == 3

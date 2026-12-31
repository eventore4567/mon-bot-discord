"""27/12/2026 : nuke lent et bots de raid.

« Même si je supprime tous les salons un par un il ne fait rien ; et des nukes avec
des bots moins forts, il ne fait rien. » Mesuré : un salon toutes les 16 s n'était
jamais sanctionné, et le seuil de 2 des bots était écrasé par le compteur de production.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import pytest  # noqa: E402

from cogs import antinuke_emergency_v55 as v55, raid_mode, security_runtime_hardening, security_v2_runtime  # noqa: E402
from cogs.automod import AutoMod  # noqa: E402

AUTEUR, SENTRIX = 666, 2
JOUR = 86400


def _id(age_s: float, n: int = 0) -> int:
    return discord.utils.time_snowflake(
        discord.utils.utcnow() - __import__("datetime").timedelta(seconds=age_s)
    ) + n


class Base:
    def __init__(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(
            "CREATE TABLE antinuke_events(guild_id, actor_id, created_at);"
            "CREATE TABLE security_events(guild_id, actor_id, event_type, detail, created_at);"
            "CREATE TABLE antinuke_policy(guild_id, action_threshold, window_seconds);"
            "CREATE TABLE tickets(channel_id INTEGER);"
        )

    async def execute(self, q, a=()):
        return self.c.execute(q, a)

    async def fetchone(self, q, a=()):
        return self.c.execute(q, a).fetchone()

    async def fetchall(self, q, a=()):
        return self.c.execute(q, a).fetchall()


def _monde(*, bot=False, creations=(), autorise=False):
    """AutoMod avec les compteurs de PRODUCTION installés par-dessus, et le module V55."""
    lien = SimpleNamespace(db=Base(), user=SimpleNamespace(id=SENTRIX))
    automod = AutoMod(lien)
    restaurateur = v55.AntiNukeEmergencyV55(lien)
    cogs = {"Automod": automod, "AntiNukeEmergencyV55": restaurateur}
    lien.get_cog = cogs.get
    security_runtime_hardening._install_persistent_antinuke(lien)
    security_v2_runtime._patch_dynamic_counter(lien)
    auteur = SimpleNamespace(id=AUTEUR, bot=bot)

    async def audit(**_k):
        for cible in creations:
            yield SimpleNamespace(_target_id=cible, target=None)

    guild = SimpleNamespace(id=10, channels=[SimpleNamespace(id=_id(30 * JOUR, 500 + n)) for n in range(40)], name="Serveur", get_member=lambda _i: auteur, audit_logs=Mock(side_effect=audit))
    automod.get_automod_cached = AsyncMock(return_value={"antinuke": 1})
    automod.get_audit_actor = AsyncMock(return_value=auteur)
    automod.is_antinuke_exempt = AsyncMock(return_value=False)
    automod._bot_is_allowlisted = AsyncMock(return_value=autorise)
    automod.punish_nuker = AsyncMock()
    return lien, automod, restaurateur, guild


def _supprimer(monde, cibles):
    _lien, automod, _r, guild = monde

    async def scenario():
        for cible in cibles:
            await automod.on_guild_channel_delete(SimpleNamespace(id=cible, name="salon", guild=guild))

    asyncio.run(scenario())
    return automod.punish_nuker.await_count


def test_bot_sanctionne_a_sa_deuxieme_suppression_avec_les_compteurs_de_production():
    assert _supprimer(_monde(bot=True), [_id(30 * JOUR, n) for n in range(2)]) == 1
    # Le reste ne bouge pas : humain et bot autorisé à la 3e, un bot peut créer deux salons.
    assert _supprimer(_monde(), [_id(30 * JOUR, n) for n in range(2)]) == 0
    assert _supprimer(_monde(), [_id(30 * JOUR, n) for n in range(3)]) == 1
    assert _supprimer(_monde(bot=True, autorise=True), [_id(30 * JOUR, n) for n in range(2)]) == 0
    _l, automod, _r, guild = _monde(bot=True)

    async def creations():
        return [await automod.record_nuke_action(guild, AUTEUR) for _ in range(3)]

    assert asyncio.run(creations()) == [False, False, True]


def test_bot_qui_renomme_puis_supprime_un_seul_salon_n_est_pas_sanctionne():
    """Codex (PR 831) : les deux actions comptaient pour deux suppressions."""
    monde = _monde(bot=True)
    _l, automod, _r, guild = monde
    assert asyncio.run(automod.record_nuke_action(guild, AUTEUR)) is False
    assert _supprimer(monde, [_id(30 * JOUR, 1)]) == 0
    assert _supprimer(monde, [_id(30 * JOUR, 2)]) == 1


def _renommer(monde, nombre, *, permissions=False):
    """Rang du renommage qui sanctionne, ou None."""
    _l, automod, _r, guild = monde

    def salon(n, nom, regles):
        return SimpleNamespace(id=n, name=nom, guild=guild, overwrites=regles, category_id=None, edit=AsyncMock())

    async def scenario():
        for n in range(1, nombre + 1):
            await automod.on_guild_channel_update(salon(n, "ticket", {}), salon(n, "closed", {1: 1} if permissions else {}))
            if automod.punish_nuker.await_count:
                return n

    return asyncio.run(scenario())


def test_une_personne_est_sanctionnee_au_sixieme_renommage_de_salon():
    """31/12/2026 : trois renommages en 30 s ont fait bannir, sans doute à tort, quelqu'un qui ferme des tickets."""
    assert _renommer(_monde(), 8) == 6
    # Le reste ne bouge pas : bot, permissions changées, suppression après deux renommages, mode raid.
    assert _renommer(_monde(bot=True), 8) == 3
    assert _renommer(_monde(), 8, permissions=True) == 3
    monde = _monde()
    assert _renommer(monde, 2) is None
    assert _supprimer(monde, [_id(30 * JOUR, 1)]) == 1
    monde = _monde()  # et dans l'autre ordre
    assert _supprimer(monde, [_id(30 * JOUR, n) for n in range(2)]) == 0
    assert _renommer(monde, 1) == 1
    with patch.object(raid_mode, "actif", return_value=True):
        assert _renommer(_monde(), 8) == 2


@pytest.mark.parametrize("reglage,attendu", [(2, 2), (3, 6), (4, 4), (9, 9)])
def test_le_seuil_choisi_par_le_serveur_reste_respecte(reglage, attendu):
    monde = _monde()
    monde[0].db.c.execute("INSERT INTO antinuke_policy VALUES (10, ?, 30)", (reglage,))
    assert _renommer(monde, 12) == attendu


@pytest.mark.parametrize("fenetre,rang", [(120, 1), (30, 6)])
def test_une_suppression_compte_sur_toute_la_duree_reglee(fenetre, rang):
    """Deux suppressions 60 s plus tôt : le renommage est la 3e action en 120 s, la 1re en 30 s."""
    monde = _monde()
    monde[0].db.c.execute("INSERT INTO antinuke_policy VALUES (10, 3, ?)", (fenetre,))
    maintenant = time.time()
    with patch.object(time, "time", return_value=maintenant - 60):
        assert _supprimer(monde, [_id(30 * JOUR, n) for n in range(2)]) == 0
    assert _renommer(monde, 8) == rang


@pytest.mark.parametrize("bot,raid,rang", [(False, False, 3), (True, False, 3), (False, True, 2)])
def test_un_changement_de_permissions_compte_une_seule_fois(bot, raid, rang):
    """31/12/2026 : AutoMod et AntiNukeRollback le comptaient tous les deux, ban au deuxième."""
    from cogs.antinuke_rollback import AntiNukeRollback

    lien, automod, _r, guild = _monde(bot=bot)
    rollback = AntiNukeRollback(lien)
    rollback._record = AsyncMock()
    role = discord.Object(1)

    def salon(n, regles):
        return SimpleNamespace(id=n, name="salon", guild=guild, overwrites=regles, category_id=None, edit=AsyncMock())

    async def scenario():
        for n in range(1, 6):
            avant, apres = salon(n, {}), salon(n, {role: discord.PermissionOverwrite(send_messages=False)})
            await automod.on_guild_channel_update(avant, apres)
            await rollback.on_guild_channel_update(avant, apres)
            if automod.punish_nuker.await_count:
                return n

    with patch.object(raid_mode, "actif", return_value=raid), patch(
        "cogs.antinuke_rollback._update_snapshot", return_value={}
    ):
        assert asyncio.run(scenario()) == rang
    assert rollback._record.await_count == rang  # l'état d'avant reste noté, pour la restauration


@pytest.mark.parametrize("bot,raid,rang", [(False, False, 3), (True, False, 3), (False, True, 2)])
def test_un_changement_de_nom_du_serveur_compte_une_seule_fois(bot, raid, rang):
    """31/12/2026 : AutoMod et Security V2 le comptaient tous les deux, ban au deuxième."""
    lien, automod, _r, guild = _monde(bot=bot)
    v2 = SimpleNamespace(bot=lien)

    def serveur(nom):
        return SimpleNamespace(**{**vars(guild), "name": nom})

    async def scenario():
        for n in range(1, 6):
            avant, apres = serveur(f"nom {n}"), serveur(f"nom {n + 1}")
            await automod.on_guild_update(avant, apres)
            await security_v2_runtime.SecurityV2Runtime.on_guild_update(v2, avant, apres)
            if automod.punish_nuker.await_count:
                return n

    with patch.object(raid_mode, "actif", return_value=raid), patch.object(
        security_v2_runtime, "_record_rollback", AsyncMock()
    ) as journal:
        assert asyncio.run(scenario()) == rang
    assert journal.await_count == rang  # l'ancien nom reste noté, pour la restauration


def test_bot_de_tickets_qui_ferme_ses_propres_salons_n_est_pas_sanctionne():
    siens = [_id(30 * JOUR, n) for n in range(15)]
    assert _supprimer(_monde(bot=True, creations=siens), siens) == 0
    # Mais un bot qui a construit le serveur ne peut pas le raser, même vite.
    assert _lent(_monde(bot=True, creations=siens), siens[:14], pas=1).await_count == 0
    assert _lent(_monde(bot=True, creations=siens), siens, pas=1).await_count == 1
    # Petit serveur : 6 salons sur 12 suffisent.
    petit = _monde(bot=True, creations=siens)
    petit[3].channels = [SimpleNamespace(id=_id(30 * JOUR, 500 + n)) for n in range(6)]
    # Des salons tout neufs ne font pas passer le serveur pour un grand.
    petit[3].channels += [SimpleNamespace(id=_id(60, n)) for n in range(50)]
    assert _lent(petit, siens[:6], pas=1).await_count == 1


def test_pendant_un_raid_le_seuil_de_production_se_durcit():
    _l, automod, _r, guild = _monde()

    async def scenario():
        return [await automod.record_nuke_action(guild, AUTEUR) for _ in range(2)]

    with patch.object(raid_mode, "actif", return_value=True):
        assert asyncio.run(scenario()) == [False, True]


def test_audit_log_illisible_la_suppression_compte():
    monde = _monde(bot=True)
    monde[3].audit_logs = Mock(side_effect=discord.HTTPException(Mock(status=429), "limite"))
    assert _supprimer(monde, [_id(30 * JOUR, n) for n in range(2)]) == 1
    assert monde[3].audit_logs.call_count == 1  # pas une attente par salon


def _lent(monde, cibles, *, action="channel_delete", pas=60, payload=None):
    """Une action toutes les ``pas`` secondes, comme le vrai enregistrement des dégâts."""
    lien, automod, restaurateur, guild = monde
    depart = time.time() - pas * len(cibles)

    async def scenario():
        await v55._ensure_table(lien)
        for n, cible in enumerate(cibles, 1):
            with patch.object(v55.time, "time", return_value=depart + n * pas):
                await restaurateur._record(guild, AUTEUR, action, cible, payload or {})
                await asyncio.gather(*list(restaurateur._late_tasks))

    asyncio.run(scenario())
    return automod.punish_nuker


@pytest.mark.parametrize("action", ["channel_delete", "role_delete"])
def test_suppressions_une_par_minute_sanctionnees_a_la_cinquieme(action):
    vieux = [_id(30 * JOUR, n) for n in range(5)]
    assert _lent(_monde(), vieux[:4], action=action).await_count == 0
    punir = _lent(_monde(), vieux, action=action)
    assert punir.await_count == 1
    # La restauration doit remonter avant la première suppression (4 min plus tôt).
    assert punir.await_args.kwargs["depuis"] <= time.time() - 5 * 60
    # Le ménage normal n'est pas un nuke.
    assert _lent(_monde(), [_id(3600, n) for n in range(8)]).await_count == 0  # tickets du jour
    assert _lent(_monde(creations=vieux), vieux).await_count == 0  # ses propres salons
    tous = [_id(30 * JOUR, n) for n in range(15)]
    assert _lent(_monde(creations=tous), tous, pas=30).await_count == 1  # mais pas tout le serveur
    assert _lent(_monde(), vieux, pas=200).await_count == 0  # étalé sur plus de 10 min
    assert _lent(_monde(autorise=True), vieux).await_count == 0
    assert _lent(_monde(), vieux, action="role_delete", payload={"managed": True}).await_count == 0
    for autre in ("ban", "channel_update", "role_update", "role_create"):
        assert _lent(_monde(), vieux, action=autre).await_count == 0, autre
    monde = _monde()
    monde[0].db.c.executemany("INSERT INTO tickets VALUES (?)", [(c,) for c in vieux])
    assert _lent(monde, vieux).await_count == 0  # vieux tickets SentriX fermés à la main


def test_la_premiere_suppression_d_un_nuke_lent_est_restauree():
    """La sanction transmet le début de l'attaque ; la restauration relit ce premier dégât."""
    lien, automod, restaurateur, guild = _monde()
    del automod.punish_nuker
    guild.get_member = lambda _i: None
    automod._sanctionner_nuker = AsyncMock(return_value=True)
    automod._neutraliser_webhooks = automod._purger_messages_raideur = AsyncMock()
    automod._restaurer_identite_serveur = AsyncMock()
    lus = []

    async def restore_burst(_g, _a, _r, *, depuis=None):
        lus.extend(await restaurateur.bot.db.fetchall(
            f"SELECT target_id FROM {v55._TABLE} WHERE created_at >= ?",
            (depuis or int(time.time()) - v55.DAMAGE_WINDOW_SECONDS,),
        ))

    restaurateur.restore_burst = restore_burst
    vieux = [_id(30 * JOUR, n) for n in range(5)]
    with patch.object(security_v2_runtime, "_write_incident", AsyncMock()):
        lien2 = (lien, SimpleNamespace(punish_nuker=None), restaurateur, guild)
        _lent(lien2, vieux)
    assert [l["target_id"] for l in lus] == vieux


def test_restauration_differee_garde_le_debut_de_l_attaque():
    restaurateur = v55.AntiNukeEmergencyV55(SimpleNamespace())

    async def scenario():
        restaurateur.differer_restauration(SimpleNamespace(id=10), AUTEUR, depuis=123)
        for tache in list(restaurateur._late_tasks):
            tache.cancel()

    asyncio.run(scenario())
    assert restaurateur._restaurations_differees[(10, AUTEUR)] == 123

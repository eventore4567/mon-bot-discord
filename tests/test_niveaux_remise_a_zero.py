"""Demande du 23/12/2026 : « je définis mon XP à 0, SentriX confirme, mais je reste au niveau 9 ».

Vraie base SQLite, vrai cog Levels, vraie API du dashboard ; seuls le serveur et les rôles
Discord sont simulés."""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
import pytest_asyncio

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from aiohttp import web

from cogs.levels import Levels
from database.db import Database
from services import levels as levels_service
from utils import classements, stats_service
from web import dashboard_api_community as api

SERVEUR = 1


INCONNU = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")


class Role:
    def __init__(self, rid, position=1):
        self.id, self.position, self.managed, self.members = rid, position, False, []
        self.name = f"role{rid}"

    def __ge__(self, autre):
        return self.position >= autre.position


class Membre:
    def __init__(self, uid, *roles, administrator=False):
        self.id, self.bot, self.mention, self.display_name = uid, False, f"<@{uid}>", f"m{uid}"
        self.guild_permissions = SimpleNamespace(administrator=administrator, manage_guild=True)
        self.roles = []
        for role in roles:
            self._poser(role)

    def _poser(self, role):
        self.roles.append(role)
        role.members.append(self)

    async def add_roles(self, *roles, reason=None):
        for role in roles:
            self._poser(role)

    async def remove_roles(self, *roles, reason=None):
        for role in roles:
            self.roles.remove(role)
            role.members.remove(self)

    @property
    def ids(self):
        return {role.id for role in self.roles}


@pytest_asyncio.fixture
async def monde(tmp_path):
    db = Database(str(tmp_path / "n.db"))
    await db.connect()
    roles = {rid: Role(rid) for rid in (5, 10, 99)}
    membres = {}
    guild = SimpleNamespace(
        id=SERVEUR, owner_id=100, default_role=SimpleNamespace(id=SERVEUR), get_role=roles.get,
        get_member=lambda uid: membres.get(uid), fetch_member=AsyncMock(side_effect=INCONNU), get_channel=lambda _c: None,
        me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True), top_role=Role(0, 50)))
    bot = SimpleNamespace(db=db)
    cog = Levels(bot)
    bot.get_cog = lambda nom: cog if nom == "Levels" else None
    for palier in (5, 10):  # rôle 5 au niveau 5, rôle 10 au niveau 10 ; 99 n'est pas une récompense
        await db.execute("INSERT INTO level_roles (guild_id, level, role_id) VALUES (?, ?, ?)", (SERVEUR, palier, palier))

    async def membre(uid, niveau, *ids, **droits):
        await db.ensure_level(SERVEUR, uid)
        await db.execute("UPDATE levels SET level = ?, xp = 7 WHERE user_id = ?", (niveau, uid))
        membres[uid] = Membre(uid, *(roles[i] for i in ids), **droits)
        return membres[uid]

    async def niveau(uid):
        ligne = await db.get_level(SERVEUR, uid)
        return ligne["level"], ligne["xp"]
    yield SimpleNamespace(db=db, bot=bot, cog=cog, guild=guild, membre=membre, niveau=niveau, roles=roles,
                          ctx=SimpleNamespace(guild=guild, author=Membre(100), interaction=None, send=AsyncMock()))
    await db._conn.close()


@pytest.mark.asyncio
async def test_xp_a_zero_ramene_au_niveau_zero_et_retire_les_recompenses(monde):
    membre = await monde.membre(42, 9, 5, 99)
    await monde.cog.set_xp.callback(monde.cog, monde.ctx, membre, 0)
    assert await monde.niveau(42) == (0, 0)
    assert membre.ids == {99}  # les autres rôles restent
    assert await classements.lire(monde.bot, SERVEUR, "niveaux") == []


@pytest.mark.asyncio
async def test_xp_fixee_donne_le_niveau_et_le_role_qui_vont_avec(monde):
    membre = await monde.membre(42, 0)
    total = stats_service.total_xp_for(7, 12)
    await monde.cog.set_xp.callback(monde.cog, monde.ctx, membre, total)
    assert await monde.niveau(42) == (7, 12) and membre.ids == {5}
    await monde.db.set_stats_settings(SERVEUR, {"level_keep_old_roles": True})
    await monde.cog.set_xp.callback(monde.cog, monde.ctx, membre, stats_service.total_xp_for(10, 0))
    assert membre.ids == {5, 10}


@pytest.mark.asyncio
async def test_un_saut_de_niveaux_donne_le_palier_franchi(monde):
    membre = await monde.membre(42, 6)
    await monde.cog._assign_level_role(monde.guild, membre, await monde.db.get_stats_settings(SERVEUR))
    assert membre.ids == {5}
    await monde.db.execute("UPDATE levels SET level = 12 WHERE user_id = 42")
    await monde.cog._assign_level_role(monde.guild, membre, await monde.db.get_stats_settings(SERVEUR))
    assert membre.ids == {10}


@pytest.mark.asyncio
async def test_recompenses_desactivees(monde):
    await monde.db.set_stats_settings(SERVEUR, {"level_rewards_enabled": False})
    membre = await monde.membre(42, 6)
    await monde.cog._assign_level_role(monde.guild, membre, await monde.db.get_stats_settings(SERVEUR))
    assert membre.ids == set()
    ancien = await monde.membre(43, 12, 10)
    await monde.cog.fixer_xp(monde.guild, ancien, 0)
    assert ancien.ids == set()


@pytest.mark.asyncio
async def test_remise_a_zero_du_serveur_sans_toucher_a_l_economie(monde):
    un, deux = await monde.membre(42, 9, 5, 99), await monde.membre(43, 12, 10)
    await monde.db.ensure_economy(SERVEUR, 42)
    avant = tuple(await monde.db.fetchone("SELECT * FROM economy WHERE user_id = 42"))
    await monde.cog.reinitialiser(monde.ctx)
    await asyncio.gather(*monde.cog._taches)
    assert await monde.niveau(42) == await monde.niveau(43) == (0, 0)
    assert un.ids == {99} and deux.ids == set()
    assert tuple(await monde.db.fetchone("SELECT * FROM economy WHERE user_id = 42")) == avant


@pytest.mark.asyncio
@pytest.mark.parametrize("reglages, attendu", [
    ({}, (10, 25, 60)), ({"xp_min": 5000, "xp_max": 5000, "xp_cooldown": 0}, (10, 25, 60)),
    ({"xp_rate": [5, 8, 30]}, (5, 8, 30)), ({"xp_rate": [9000, 1, 0]}, (100, 100, 10)),
    ({"xp_rate": ["x"]}, (10, 25, 60)),
])
async def test_gain_du_serveur_borne(reglages, attendu):
    assert levels_service.bareme(reglages) == attendu


async def _api(monde, nom, membre, payload):
    app = web.Application()
    app["bot"] = monde.bot

    async def gerable(_request, _gid):  # comme en production : rien n'est posé sur la requête
        return {"user": {"id": str(membre.id)}}, monde.guild, None
    from web import dashboard
    faux = SimpleNamespace(
        _manageable_guild=gerable, _require_csrf=lambda *_a: None,
        _administrator_member=AsyncMock(return_value=membre),
        _dashboard_access_level=dashboard._dashboard_access_level,
        _json_error=lambda message, status: web.json_response({"error": message}, status=status))
    api.register(app, faux)
    methode, chemin = nom
    for route in app.router.routes():
        if route.method == methode and route.resource.canonical == "/api/guilds/{guild_id}" + chemin:
            class Requete(dict):
                match_info = {"guild_id": str(SERVEUR)}

                async def json(self):
                    return payload
            reponse = await route.handler(Requete())
            return reponse.status, json.loads(reponse.text)
    raise AssertionError(f"route absente : {nom}")


@pytest.mark.asyncio
async def test_dashboard_remet_a_zero_avec_les_droits_de_discord(monde):
    cible = await monde.membre(42, 9, 5)
    gestion, admin, proprio = Membre(7), Membre(8, administrator=True), Membre(100)
    reset = ("POST", "/levels/reset")
    assert (await _api(monde, reset, gestion, {"user_id": "42"}))[0] == 403
    assert (await _api(monde, reset, admin, {"scope": "server"}))[0] == 403
    assert (await _api(monde, reset, admin, {}))[0] == 404  # rien de précisé : rien n'est effacé
    assert await monde.niveau(42) == (9, 7)
    assert (await _api(monde, reset, admin, {"user_id": "42"}))[0] == 200
    assert await monde.niveau(42) == (0, 0) and cible.ids == set()
    autre = await monde.membre(43, 12, 10)
    assert (await _api(monde, reset, proprio, {"scope": "server"}))[0] == 200
    await asyncio.gather(*monde.cog._taches)
    assert await monde.niveau(43) == (0, 0) and autre.ids == set()


@pytest.mark.asyncio
async def test_dashboard_regle_le_gain_et_refuse_les_valeurs_folles(monde):
    admin = Membre(8, administrator=True)
    put, get = ("PUT", "/levels"), ("GET", "/levels")
    for faux in ({"xp_min": 0, "xp_max": 5, "xp_cooldown": 60}, {"xp_min": 9, "xp_max": 5, "xp_cooldown": 60},
                 {"xp_min": 1, "xp_max": 5000, "xp_cooldown": 60}, {"xp_min": 1, "xp_max": 5, "xp_cooldown": 0},
                 {"xp_min": 5}):
        assert (await _api(monde, put, admin, faux))[0] == 400
    assert (await _api(monde, put, admin, {"xp_min": "3", "xp_max": "6", "xp_cooldown": "30"}))[0] == 200
    _, lu = await _api(monde, get, admin, {})
    assert (lu["xp_min"], lu["xp_max"], lu["xp_cooldown"], lu["level_rewards_enabled"]) == (3, 6, 30, True)


@pytest.mark.asyncio
async def test_un_gain_commence_pendant_la_remise_a_zero_ne_rend_pas_l_ancien_niveau():
    """Relecture du 23/12/2026 : un membre sans verrou connu passait à côté de la remise à zéro."""
    import asyncio

    from services import levels

    ligne = {"xp": 3, "level": 9}
    lu = asyncio.Event()

    class Base:
        async def ensure_level(self, *_a):
            pass

        async def get_level(self, *_a):
            avant = dict(ligne)
            lu.set()
            await asyncio.sleep(0.02)
            return avant

        async def execute(self, requete, params):
            ligne.update(xp=0, level=0) if "xp = 0" in requete else ligne.update(xp=params[0], level=params[1])

    verrous: dict = {}
    base = Base()
    occupe = asyncio.create_task(levels.apply_xp_delta(base, verrous, 1, 7, 10))
    await lu.wait()  # un autre membre est en cours : la remise à zéro attend
    remise = asyncio.create_task(levels.reset_guild(base, verrous, 1))
    await asyncio.sleep(0.01)  # le gain suivant lira avant la remise à zéro et écrira après
    gain = asyncio.create_task(levels.apply_xp_delta(base, verrous, 1, 8, 10))
    await asyncio.wait_for(asyncio.gather(occupe, remise, gain), 2)
    assert ligne["level"] == 0


async def _monter(monde, membre, pendant):
    """Un membre passe au niveau 9 ; ``pendant`` s'exécute à l'étape choisie de l'attribution."""
    message = SimpleNamespace(guild=monde.guild, author=membre, channel=SimpleNamespace(id=1))
    monde.cog._send_level_announcement = pendant
    await monde.db.execute("UPDATE levels SET level = 8, xp = ? WHERE user_id = ?",
                           (stats_service.xp_required_for_level(8) - 1, membre.id))
    reglages = {**await monde.db.get_stats_settings(SERVEUR), "level_announce_enabled": True, "level_announce_opt_in": True}
    await monde.cog._process_xp(message, reglages, None)


@pytest.mark.asyncio
async def test_une_recompense_en_attente_ne_revient_pas_apres_la_remise_a_zero(monde):
    """Relecture du 23/12/2026 : l'annonce retardait le rôle, donné ensuite avec l'ancien niveau."""
    membre = await monde.membre(42, 8)

    async def remise(*_a, **_k):
        await monde.cog.reinitialiser(monde.ctx, membre)
    await _monter(monde, membre, remise)
    assert await monde.niveau(42) == (0, 0) and membre.ids == set()


@pytest.mark.asyncio
async def test_une_remise_a_zero_pendant_l_ajout_du_role_le_retire(monde):
    membre = await monde.membre(42, 8)
    poser = membre.add_roles

    async def add_roles(*roles, reason=None):
        await monde.cog.reinitialiser(monde.ctx)  # tout le serveur, avant que Discord réponde
        await asyncio.gather(*monde.cog._taches)
        await poser(*roles)
    membre.add_roles = add_roles
    await _monter(monde, membre, AsyncMock())
    assert await monde.niveau(42) == (0, 0) and membre.ids == set()


@pytest.mark.asyncio
async def test_dashboard_remet_a_zero_un_membre_absent_du_cache(monde):
    membre = await monde.membre(42, 9, 5)
    monde.guild.get_member = lambda _uid: None
    monde.guild.fetch_member = AsyncMock(return_value=membre)
    statut, _ = await _api(monde, ("POST", "/levels/reset"), Membre(8, administrator=True), {"user_id": "42"})
    assert statut == 200 and await monde.niveau(42) == (0, 0) and membre.ids == set()

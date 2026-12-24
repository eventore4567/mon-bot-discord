"""24/12/2026 : « ça me dit de me connecter alors que je suis connecté » (session coupée
2 h après la connexion) et « la vérif, fais que ça ping les admins »."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import web.dashboard as dashboard
from web import persistent_dashboard_sessions as ha


async def _appeler(memoire, redis, monkeypatch, client=None):
    """Une requête /api/me à travers le vrai middleware de session, avec un Redis simulé."""
    monkeypatch.setattr(ha, "_INSTALLED", False)
    faux = SimpleNamespace(
        SESSION_COOKIE=dashboard.SESSION_COOKIE, build_app=lambda bot: web.Application(),
        handle_login=None, handle_callback=None, handle_logout=None,
    )
    ha.install(faux)
    app = faux.build_app(None)
    for etapes in (app.on_startup, app.on_cleanup):
        etapes.clear()
    monkeypatch.setattr(ha, "_load_session", AsyncMock(return_value=redis))
    monkeypatch.setattr(ha, "_store_session", AsyncMock())
    app["bot"] = SimpleNamespace(is_owner=AsyncMock(return_value=False), is_ready=lambda: True)
    app[ha._REDIS_APP_KEY], app[ha._SYNC_APP_KEY] = client, {}
    if client is not None:  # déconnexion faite depuis l'autre instance
        await ha._delete_session(app, "sid")
    app["sessions"] = {"sid": memoire} if memoire else {}

    async def page(request):
        return dashboard._require_session(request)[1] or web.json_response({})

    app.router.add_get("/api/me", page)
    async with TestClient(TestServer(app)) as client:
        reponse = await client.get("/api/me", cookies={dashboard.SESSION_COOKIE: "sid"})
        return reponse.status, app["sessions"].get("sid")


def _session(expire_dans, **extra):
    return {"user": {"id": "1"}, "csrf": "c", "guilds": [], "expires_at": time.time() + expire_dans, **extra}


def test_chaque_requete_prolonge_la_session(monkeypatch):
    statut, session = asyncio.run(_appeler(_session(60), None, monkeypatch))
    assert statut == 200
    assert session["expires_at"] > time.time() + 11 * 3600


def test_copie_perimee_en_memoire_relit_la_session_prolongee_par_le_pair(monkeypatch):
    statut, _ = asyncio.run(_appeler(_session(-5), _session(3600), monkeypatch))
    assert statut == 200


def test_session_expiree_ou_trop_ancienne_reste_refusee(monkeypatch):
    assert asyncio.run(_appeler(_session(-5), None, monkeypatch))[0] == 401
    vieille = _session(60, created_at=time.time() - 8 * 24 * 3600)
    assert asyncio.run(_appeler(vieille, None, monkeypatch))[0] == 401


class _Redis(ha.Redis):
    def __init__(self):  # noqa: D107 — en mémoire, sans connexion
        self.cles = {}

    async def set(self, cle, valeur, ex=None):
        self.cles[cle] = valeur

    async def delete(self, cle):
        self.cles.pop(cle, None)

    async def exists(self, cle):
        return int(cle in self.cles)

    def __del__(self):
        pass


def test_deconnexion_sur_une_instance_coupe_aussi_la_copie_de_l_autre(monkeypatch):
    statut, session = asyncio.run(_appeler(_session(3600), _session(3600), monkeypatch, _Redis()))
    assert statut == 401 and session is None


@pytest.mark.parametrize("statut, coupee", [(403, False), (200, True)])
def test_seule_une_deconnexion_acceptee_coupe_la_session(monkeypatch, statut, coupee):
    monkeypatch.setattr(ha, "_INSTALLED", False)
    supprimer = AsyncMock()
    monkeypatch.setattr(ha, "_delete_session", supprimer)
    faux = SimpleNamespace(
        SESSION_COOKIE="s", build_app=None, handle_login=None, handle_callback=None,
        handle_logout=AsyncMock(return_value=web.json_response({}, status=statut)),
    )
    ha.install(faux)
    asyncio.run(faux.handle_logout(SimpleNamespace(cookies={"s": "sid"}, app={})))
    assert supprimer.await_count == int(coupee)


class _Salon(discord.TextChannel):
    __slots__ = ("send",)

    def __init__(self, send):  # noqa: D107 — pas d'état Discord pour ce test
        self.id, self.send = 5, send


def _membre(guild, uid, *, admin=False, bot=False):
    return SimpleNamespace(
        id=uid, bot=bot, mention=f"<@{uid}>", guild=guild,
        guild_permissions=SimpleNamespace(administrator=admin),
    )


@pytest.fixture
def alerte():
    from utils import alerte_verification as module

    module._serveurs.clear()
    module._membres.clear()
    return module


def _serveur(send):
    guild = SimpleNamespace(id=1, owner_id=10)
    guild.get_channel = lambda cid: _Salon(send) if cid == 5 else None
    guild.members = [
        _membre(guild, 11, admin=True), _membre(guild, 10, admin=True),
        _membre(guild, 12, admin=True, bot=True), _membre(guild, 13), _membre(guild, 14),
    ]
    return guild


def test_membre_bloque_mentionne_les_admins_une_seule_fois(alerte):
    send = AsyncMock()
    guild = _serveur(send)

    async def scenario():
        return await asyncio.gather(*(
            alerte.prevenir_admins(None, guild.members[i], 12.3, 16, log_channel_id=5, verifie_id=7, non_verifie_id=8)
            for i in (3, 3, 4)
        ))

    # Même membre deux fois, puis un autre pendant la pause anti-raid du serveur.
    assert asyncio.run(scenario()) == [True, False, False]
    texte = send.await_args.args[0]
    assert texte.startswith("<@10> <@11>\n") and "<@12>" not in texte and "<@13>" in texte
    mentions = send.await_args.kwargs["allowed_mentions"]
    assert [m.id for m in mentions.users] == [10, 11] and not mentions.roles and not mentions.everyone


def test_envoi_rate_sera_retente(alerte):
    send = AsyncMock(side_effect=[RuntimeError("panne"), None])
    guild = _serveur(send)
    essai = lambda: asyncio.run(alerte.prevenir_admins(None, guild.members[3], 1, 16, log_channel_id=5))  # noqa: E731
    assert essai() is False
    assert essai() is True


def test_le_blocage_au_test_previent_les_admins():
    import inspect

    from cogs import automatic_verification_v5 as v5
    from web import public_verification_v120 as web_verif

    fin = inspect.getsource(web_verif._complete_verification).split("if not security_passed", 1)[1]
    assert "prevenir_admins(" in fin.split('code="security_review"', 1)[0]
    refus = inspect.getsource(v5).split('"low_score")', 1)[1].split("return score, False", 1)[0]
    assert "prevenir_admins(" in refus

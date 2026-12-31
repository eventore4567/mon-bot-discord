"""+lock / +hide ferment le salon à tous, et +unlock / +unhide remettent l'état exact.

31/12/2026 : seul @everyone était refusé. Un rôle « Membre » ou un membre autorisé
explicitement continuait de voir et d'écrire dans le salon.
"""
from __future__ import annotations

import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord
import pytest

from cogs.moderation import Moderation

OW = discord.PermissionOverwrite


def _role(ident, *, staff=False, bot=False):
    role = Mock(spec=discord.Role, id=ident, managed=bot, permissions=discord.Permissions(manage_messages=staff))
    role.name = f"role{ident}"
    role.is_bot_managed.return_value = bot
    return role


def _membre(ident, *roles, admin=False, bot=False):
    m = Mock(spec=discord.Member, id=ident, roles=list(roles), bot=bot,
             guild_permissions=discord.Permissions(administrator=admin))
    m.name = f"membre{ident}"
    return m


class _Base:
    def __init__(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.mod_role = 0

    async def execute(self, sql, args=()):
        self.c.execute(sql, args)

    async def fetchall(self, sql, args=()):
        return self.c.execute(sql, args).fetchall()

    async def get_guild_config(self, _guild_id):
        return {"mod_role": self.mod_role}


class _Salon:
    id, mention = 500, "<#500>"

    def __init__(self, guild, regles):
        self.guild, self.regles, self.refuse = guild, dict(regles), {}

    @property
    def overwrites(self):
        return {c: OW.from_pair(*r.pair()) for c, r in self.regles.items()}

    def overwrites_for(self, cible):
        return self.overwrites.get(cible, OW())

    async def set_permissions(self, cible, *, overwrite, reason=None):
        if cible in self.refuse:
            raise self.refuse[cible]
        if overwrite is None:
            self.regles.pop(cible, None)
        else:
            self.regles[cible] = overwrite

    def permissions_for(self, _membre):
        return discord.Permissions.all()


def _monde(droit, everyone=None):
    """Salon avec @everyone, Membre (autorisé), Muet (refusé), Staff, un bot et un membre autorisés."""
    m = SimpleNamespace(
        everyone=_role(1), membre=_role(2), muet=_role(3), staff=_role(4, staff=True), role_bot=_role(5, bot=True),
        moi=_membre(90, admin=True, bot=True),
    )
    m.invite = _membre(91, m.membre)
    m.auteur = _membre(92, m.staff)
    roles = {r.id: r for r in (m.everyone, m.membre, m.muet, m.staff, m.role_bot)}
    membres = {x.id: x for x in (m.moi, m.invite, m.auteur)}
    guild = SimpleNamespace(id=1, owner_id=99, me=m.moi, default_role=m.everyone, roles=list(roles.values()),
                            get_role=roles.get, get_member=membres.get)
    m.salon = _Salon(guild, {
        m.everyone: OW(**{droit: everyone}), m.membre: OW(**{droit: True, "attach_files": True}),
        m.muet: OW(**{droit: False}), m.staff: OW(**{droit: True}), m.role_bot: OW(**{droit: True}),
        m.invite: OW(**{droit: True}),
    })
    m.db = _Base()
    m.cog = object.__new__(Moderation)
    m.cog.bot = SimpleNamespace(db=m.db)
    m.cog._ack, m.cog._reply, m.cog.log_simple = AsyncMock(), AsyncMock(), AsyncMock()
    m.auteur.guild = guild
    m.ctx = SimpleNamespace(guild=guild, channel=m.salon, author=m.auteur, command=SimpleNamespace(name="x"))
    m.lit = lambda cible: getattr(m.salon.overwrites_for(cible), droit)
    m.lance = lambda nom, **k: getattr(Moderation, nom).callback(m.cog, m.ctx, **k)
    return m


CAS = [("lock", "unlock", "send_messages"), ("hide", "show", "view_channel")]


@pytest.mark.asyncio
@pytest.mark.parametrize("fermer,ouvrir,droit", CAS)
async def test_ferme_a_tous_sauf_staff_et_bots(fermer, ouvrir, droit):
    m = _monde(droit)
    await m.lance(fermer)
    assert [m.lit(c) for c in (m.everyone, m.membre, m.muet, m.invite)] == [False] * 4
    assert m.lit(m.staff) is True and m.lit(m.role_bot) is True
    assert m.salon.overwrites_for(m.membre).attach_files is True


@pytest.mark.asyncio
@pytest.mark.parametrize("fermer,ouvrir,droit", CAS)
@pytest.mark.parametrize("everyone", [None, True, False])
async def test_deux_fermetures_puis_ouverture_rendent_l_etat_exact(fermer, ouvrir, droit, everyone):
    """Un salon privé (@everyone refusé) reste privé, le rôle Muet reste muet."""
    m = _monde(droit, everyone)
    avant = m.salon.overwrites
    await m.lance(fermer)
    await m.lance(fermer)
    assert m.lit(m.membre) is False
    await m.lance(ouvrir)
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_l_auteur_et_sentrix_gardent_l_acces_pour_rouvrir():
    m = _monde("view_channel")
    m.moi.guild_permissions = discord.Permissions(manage_channels=True)
    m.salon.regles.pop(m.staff)
    avant = m.salon.overwrites
    await m.lance("hide")
    assert m.lit(m.auteur) is True and m.lit(m.moi) is True and m.lit(m.everyone) is False
    await m.lance("show")
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_role_staff_configure_epargne():
    m = _monde("send_messages")
    m.db.mod_role = m.membre.id
    await m.lance("lock")
    assert m.lit(m.membre) is True and m.lit(m.everyone) is False
    m.db.mod_role = 0
    await m.lance("lock")
    assert m.lit(m.membre) is False


@pytest.mark.asyncio
async def test_salon_ferme_avant_la_mise_a_jour_se_rouvre():
    m = _monde("send_messages", False)
    await m.lance("unlock")
    assert m.lit(m.everyone) is None and m.lit(m.membre) is True
    await m.lance("lock")
    assert m.lit(m.membre) is False


@pytest.mark.asyncio
async def test_bouton_d_urgence_du_staff_ferme_aussi_a_tous(monkeypatch):
    from cogs import staff_suite

    m = _monde("send_messages")
    avant = m.salon.overwrites
    monkeypatch.setattr(staff_suite.discord, "TextChannel", _Salon)
    m.salon.guild.get_channel = lambda _id: m.salon
    m.auteur.guild_permissions = discord.Permissions(manage_channels=True)
    interaction = SimpleNamespace(
        guild=m.salon.guild, user=m.auteur, followup=SimpleNamespace(send=AsyncMock()),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
    )
    monkeypatch.setattr(staff_suite.panels, "texte_court", AsyncMock())
    for action, attendu in (("lock", False), ("unlock", True)):
        vue = staff_suite.EmergencyConfirmView(SimpleNamespace(bot=m.cog.bot), m.auteur.id, 500, action)
        await vue.confirm.callback(interaction)
        assert m.lit(m.membre) is attendu
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_refus_de_discord_est_dit_et_ne_laisse_rien_a_moitie():
    m = _monde("view_channel")
    erreur = discord.Forbidden(SimpleNamespace(status=403, reason="x"), "non")
    m.salon.refuse = {m.membre: erreur}
    await m.lance("hide")
    assert "role2" in m.cog._reply.await_args.args[1]
    m = _monde("view_channel")
    avant = m.salon.overwrites
    m.salon.refuse = {m.everyone: erreur}
    await m.lance("hide")
    assert "Gérer les rôles" in m.cog._reply.await_args.args[1]
    assert m.salon.overwrites == avant and not await m.db.fetchall("SELECT * FROM salons_fermes")


def test_unhide_existe_en_plus_et_en_slash():
    from utils import slash_catalog

    assert "unhide" in Moderation.show.aliases
    chemins = {e.path: e.source for e in slash_catalog.CATALOG}
    assert chemins["moderation unhide"] == "show" and chemins["moderation unlock"] == "unlock"


def test_la_raison_de_lock_garde_toute_la_phrase():
    import inspect

    assert inspect.signature(Moderation.lock.callback).parameters["raison"].kind is inspect.Parameter.KEYWORD_ONLY

"""+lock / +hide ferment le salon à tous, et +unlock / +unhide remettent l'état exact.

31/12/2026 : seul @everyone était refusé. Un rôle « Membre » ou un membre autorisé
explicitement continuait de voir et d'écrire dans le salon.
"""
from __future__ import annotations

import asyncio
import copy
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
    role.members = []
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

    def lire(_id):
        """Comme Discord : une photo du salon, que les modifications suivantes ne changent pas."""
        photo = copy.copy(m.salon)
        photo.regles = dict(m.salon.regles)
        photo.set_permissions = lambda *a, **k: m.salon.set_permissions(*a, **k)
        return photo

    guild.fetch_channel = AsyncMock(side_effect=lire)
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
    m.auteur.roles = []
    avant = m.salon.overwrites
    await m.lance("hide")
    assert m.lit(m.auteur) is True and m.lit(m.moi) is True and m.lit(m.everyone) is False
    await m.lance("show")
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_second_auteur_ne_rend_pas_permanent_l_acces_du_premier():
    m = _monde("view_channel")
    m.auteur.roles = []  # rôle autorisé dans /setup, sans permission de staff
    avant = m.salon.overwrites
    await m.lance("hide")
    premier, m.ctx.author = m.auteur, _membre(93)
    m.ctx.author.guild = m.salon.guild
    membres = {93: m.ctx.author, 92: premier, 91: m.invite, 90: m.moi}
    m.salon.guild.get_member = membres.get
    await m.lance("hide")
    assert m.lit(premier) is False and m.lit(m.ctx.author) is True
    await m.lance("show")
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_verrouiller_ne_donne_pas_un_droit_que_l_auteur_n_a_pas():
    m = _monde("send_messages")
    m.auteur.roles = []
    m.salon.permissions_for = lambda x: discord.Permissions(manage_channels=True, send_messages=x is m.moi)
    await m.lance("lock")
    assert m.auteur not in m.salon.overwrites and m.lit(m.membre) is False


@pytest.mark.asyncio
async def test_changement_fait_a_la_main_garde_et_membre_parti_nettoye():
    m = _monde("view_channel")
    m.auteur.roles = []
    await m.lance("hide")
    assert m.lit(m.membre) is False
    m.salon.regles[m.invite] = OW(view_channel=None, attach_files=False)  # accès retiré à la main
    m.salon.guild.get_member = {90: m.moi, 91: m.invite}.get  # l'auteur a quitté le serveur
    m.cog.bot.fetch_user = AsyncMock(return_value=m.auteur)
    await m.lance("show")
    assert m.lit(m.invite) is None and m.lit(m.membre) is True
    assert m.auteur not in m.salon.overwrites


@pytest.mark.asyncio
async def test_staff_qui_n_avait_acces_que_par_un_role_ferme_le_garde():
    """Salon privé ouvert à « Membre » : le rôle staff seul n'y a rien (Codex, PR 835)."""
    m = _monde("view_channel", False)
    m.salon.regles.pop(m.staff)
    m.salon.regles.pop(m.role_bot)
    m.staff.members, m.role_bot.members = [m.auteur, _membre(95, m.staff)], [_membre(96, m.role_bot, bot=True)]
    m.salon.permissions_for = lambda x: discord.Permissions(manage_channels=True, view_channel=x is not m.staff)
    avant = m.salon.overwrites
    await m.lance("hide")
    assert m.lit(m.membre) is False and m.lit(m.staff) is True and m.lit(m.role_bot) is True
    await m.lance("show")
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_un_moderateur_muet_ne_retrouve_pas_la_parole():
    """Discord applique les autorisations de rôle après les refus : autoriser le rôle staff démuterait."""
    m = _monde("send_messages")
    m.salon.regles.pop(m.staff)
    puni = _membre(94, m.staff, m.muet)
    m.staff.members = [m.auteur, puni]
    m.salon.permissions_for = lambda x: discord.Permissions(manage_channels=True, send_messages=x is not puni)
    membres = {94: puni, 92: m.auteur, 91: m.invite, 90: m.moi}
    m.salon.guild.get_member = membres.get
    avant = m.salon.overwrites
    await m.lance("lock")
    assert m.staff not in m.salon.overwrites and puni not in m.salon.overwrites
    assert m.lit(m.auteur) is True and m.lit(m.membre) is False
    await m.lance("unlock")
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
async def test_commandes_collees_malgre_un_cache_en_retard():
    """Le salon en cache reste figé : seule la lecture chez Discord dit vrai (Codex, PR 835)."""
    m = _monde("send_messages")
    avant = m.salon.overwrites
    m.ctx.channel = _Salon(m.salon.guild, m.salon.regles)
    m.ctx.channel.set_permissions = m.salon.set_permissions
    await m.lance("lock")
    assert m.lit(m.membre) is False
    await m.lance("unlock")
    assert m.salon.overwrites == avant and not await m.db.fetchall("SELECT * FROM salons_fermes")


@pytest.mark.asyncio
async def test_membre_parti_avec_une_autorisation_est_ferme_aussi():
    m = _monde("view_channel")
    parti = Mock(spec=discord.User, id=97, bot=False)
    m.cog.bot.fetch_user = AsyncMock(return_value=parti)
    objet = discord.Object(97, type=discord.User)
    m.salon.regles[objet] = OW(view_channel=True)
    poser = m.salon.set_permissions
    m.salon.set_permissions = lambda c, **k: poser(objet if c is parti else c, **k)
    lire = m.salon.overwrites_for
    m.salon.overwrites_for = lambda c: lire(objet if c is parti else c)
    avant = m.salon.overwrites
    await m.lance("hide")
    assert m.salon.overwrites[objet].view_channel is False
    await m.lance("show")
    assert m.salon.overwrites == avant
    # Compte supprimé depuis : la commande ne doit pas annoncer un échec à chaque fois.
    m.cog.bot.fetch_user.side_effect = discord.NotFound(SimpleNamespace(status=404, reason="x"), "non")
    await m.lance("hide")
    assert "caché" in m.cog._reply.await_args.args[1]


@pytest.mark.asyncio
async def test_ouverture_lancee_pendant_la_fermeture():
    """Sans attente, +unlock effaçait l'origine de « Membre » avant sa fermeture (Codex, PR 835)."""
    m = _monde("send_messages")
    avant, poser = m.salon.overwrites, m.salon.set_permissions

    membre_en_cours, continuer = asyncio.Event(), asyncio.Event()

    async def bloque_sur_membre(cible, **k):
        if cible is m.membre and k["overwrite"].send_messages is False:
            membre_en_cours.set()
            await continuer.wait()
        await poser(cible, **k)

    m.salon.set_permissions = bloque_sur_membre
    fermeture = asyncio.create_task(m.lance("lock"))
    await asyncio.wait_for(membre_en_cours.wait(), 10)
    ouverture = asyncio.create_task(m.lance("unlock"))
    for _ in range(50):
        await asyncio.sleep(0)  # laisse +unlock aller aussi loin qu'il le peut
    continuer.set()
    await asyncio.gather(fermeture, ouverture)
    assert m.salon.overwrites == avant
    await m.lance("lock")
    assert m.lit(m.membre) is False


@pytest.mark.asyncio
async def test_sentrix_garde_l_acces_tant_que_tout_n_est_pas_rouvert():
    m = _monde("view_channel")
    m.moi.guild_permissions = discord.Permissions(manage_channels=True)
    avant = m.salon.overwrites
    await m.lance("hide")
    m.salon.refuse = {m.membre: discord.Forbidden(SimpleNamespace(status=403, reason="x"), "non")}
    await m.lance("show")
    assert m.lit(m.membre) is False and m.lit(m.moi) is True
    m.salon.refuse = {}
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
    # SentriX ne verrait plus le salon : rien n'est fermé.
    m.moi.guild_permissions = discord.Permissions(manage_channels=True)
    m.salon.refuse = {m.moi: erreur}
    await m.lance("hide")
    assert m.salon.overwrites == avant and not await m.db.fetchall("SELECT * FROM salons_fermes")


@pytest.mark.asyncio
@pytest.mark.parametrize("fermer,ouvrir,droit", CAS)
async def test_role_staff_refuse_mais_membre_autorise_garde_son_acces(fermer, ouvrir, droit):
    """Sur Discord, l'autorisation de « Membre » l'emporte sur le refus du rôle staff (Codex, PR 835)."""
    m = _monde(droit)
    modo = _membre(95, m.staff, m.membre)
    m.staff.members = [modo]
    m.salon.regles[m.staff] = OW(**{droit: False})
    lire_membre, m.salon.guild.get_member = m.salon.guild.get_member, lambda i: modo if i == 95 else lire_membre(i)
    avant = m.salon.overwrites
    await m.lance(fermer)
    assert m.lit(m.membre) is False and m.lit(m.staff) is False and m.lit(modo) is True
    await m.lance(ouvrir)
    assert m.salon.overwrites == avant


@pytest.mark.asyncio
@pytest.mark.parametrize("cible", ["moi", "everyone"])
async def test_second_hide_refuse_laisse_le_salon_cache(cible):
    m = _monde("view_channel")
    m.moi.guild_permissions = discord.Permissions(manage_channels=True)
    origine = m.salon.overwrites
    await m.lance("hide")
    m.salon.regles[getattr(m, cible)] = OW()  # accès de SentriX retiré, ou @everyone rouvert, à la main
    m.ctx.author = _membre(94)  # reçoit un accès avant l'échec sur @everyone
    avant = m.salon.overwrites
    lignes = [tuple(l) for l in await m.db.fetchall("SELECT * FROM salons_fermes ORDER BY role_id")]
    m.salon.refuse = {getattr(m, cible): discord.Forbidden(SimpleNamespace(status=403, reason="x"), "non")}
    await m.lance("hide")
    assert m.salon.overwrites == avant and m.lit(m.membre) is False
    assert [tuple(l) for l in await m.db.fetchall("SELECT * FROM salons_fermes ORDER BY role_id")] == lignes
    m.salon.refuse = {}
    await m.lance("show")
    assert m.lit(m.membre) is True and m.lit(m.everyone) is origine[m.everyone].view_channel


@pytest.mark.asyncio
@pytest.mark.parametrize("fermer,ouvrir,droit", CAS)
async def test_l_anti_nuke_ne_punit_pas_l_auteur_du_verrouillage(fermer, ouvrir, droit):
    """Le journal attribue la modification au dernier qui a renommé le salon : le modérateur."""
    from cogs.antinuke_emergency_v55 import AntiNukeEmergencyV55
    from cogs.antinuke_rollback import AntiNukeRollback
    from cogs.automod import AutoMod
    from utils import fermeture_salon

    fermeture_salon._recents.clear()  # les autres tests ferment le même salon 500
    m = _monde(droit)
    etat = lambda nom="g": SimpleNamespace(  # noqa: E731
        id=500, guild=m.salon.guild, name=nom, category_id=None, overwrites=m.salon.overwrites, edit=AsyncMock(),
    )
    automod = Mock(
        get_automod_cached=AsyncMock(return_value={"antinuke": 1, "security_permissions": 1}),
        get_audit_actor=AsyncMock(return_value=m.auteur), is_antinuke_exempt=AsyncMock(return_value=False),
        add_risk_signal=AsyncMock(), record_nuke_action=AsyncMock(return_value=True), punish_nuker=AsyncMock(),
    )
    contexte = dict(_record=AsyncMock(), _schedule_late_record=Mock())
    rollback = Mock(_antinuke_context=AsyncMock(return_value=(automod, m.auteur)), **contexte)
    v55 = Mock(_context=AsyncMock(return_value=(automod, m.auteur)), **contexte)

    async def prevenir(avant, apres):
        await AutoMod.on_guild_channel_update(automod, avant, apres)
        await AntiNukeRollback.on_guild_channel_update(rollback, avant, apres)
        await AntiNukeEmergencyV55.on_guild_channel_update(v55, avant, apres)

    poser = m.salon.set_permissions

    async def poser_et_prevenir(cible, **k):
        avant = etat()
        await poser(cible, **k)
        await prevenir(avant, etat())

    m.salon.set_permissions = poser_et_prevenir
    await m.lance(fermer)
    await m.lance(ouvrir)
    # Mêmes événements annoncés par Discord seulement après les deux commandes.
    recus, prevenir_vrai = [], prevenir

    async def noter(avant, apres):
        recus.append((avant, apres))

    prevenir = noter
    await m.lance(fermer)
    await m.lance(ouvrir)
    prevenir = prevenir_vrai
    assert recus
    for avant, apres in recus:
        await prevenir(avant, apres)
    automod.punish_nuker.assert_not_awaited()
    contexte["_record"].assert_not_awaited()

    # Le même changement refait à la main dans les 15 s est jugé.
    avant, apres = recus[0]
    await prevenir(copy.copy(avant), apres)
    automod.punish_nuker.assert_awaited()
    assert contexte["_record"].await_count == 2
    automod.punish_nuker.reset_mock()
    contexte["_record"].reset_mock()

    # Une fermeture refusée par Discord ne couvre pas la même faite à la main.
    m.salon.refuse = {m.membre: discord.Forbidden(SimpleNamespace(status=403, reason="x"), "non")}
    await m.lance(fermer)
    m.salon.refuse = {}
    avant = etat()
    regle = m.salon.overwrites_for(m.membre)
    setattr(regle, droit, False)
    m.salon.regles[m.membre] = regle
    contexte["_record"].reset_mock()
    await prevenir(avant, etat())
    assert contexte["_record"].await_count == 2
    automod.punish_nuker.reset_mock()
    contexte["_record"].reset_mock()

    # Un raideur qui touche une autre permission juste après reste compté.
    avant = etat()
    m.salon.regles[m.everyone] = OW(mention_everyone=True)
    await prevenir(avant, etat())
    automod.punish_nuker.assert_awaited()
    assert contexte["_record"].await_count == 2
    automod.punish_nuker.reset_mock()

    # Un vrai renommage dans le même salon aussi.
    await prevenir(etat(), etat("nuked"))
    automod.punish_nuker.assert_awaited()
    assert contexte["_record"].await_count == 4


def test_unhide_existe_en_plus_et_en_slash():
    from utils import slash_catalog

    assert "unhide" in Moderation.show.aliases
    chemins = {e.path: e.source for e in slash_catalog.CATALOG}
    assert chemins["moderation unhide"] == "show" and chemins["moderation unlock"] == "unlock"


def test_la_raison_de_lock_garde_toute_la_phrase():
    import inspect

    assert inspect.signature(Moderation.lock.callback).parameters["raison"].kind is inspect.Parameter.KEYWORD_ONLY

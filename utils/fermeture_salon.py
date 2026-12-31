"""+lock / +hide pour tout le monde, et leur annulation exacte (31/12/2026).

Avant, seul @everyone était refusé : un rôle « Membre » ou un membre autorisé
explicitement dans le salon continuait de voir et d'écrire. L'état d'origine de
chaque cible est gardé en base, pour que +unlock / +unhide le remettent tel quel.
"""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict

import discord

from utils.channel_profiles import is_staff_role

# ``channel_id`` et ``role_id`` : ces noms suivent les salons et rôles recréés après un raid.
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS salons_fermes ("
    "guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, droit TEXT NOT NULL, "
    "role_id INTEGER NOT NULL, avant INTEGER NOT NULL, pose INTEGER NOT NULL, "
    "PRIMARY KEY (guild_id, channel_id, droit, role_id))"
)
_CLE = "guild_id=? AND channel_id=? AND droit=? AND role_id=?"


#: Un +unlock lancé pendant un +lock effaçait l'origine d'un rôle pas encore fermé.
_verrous: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
#: (salon, cible, droit) -> (valeur posée, heure)
_recents: dict[tuple[int, int, str], tuple[bool | None, float]] = {}
_RECENT_S = 15.0


def vient_de_sentrix(avant, apres) -> bool:
    """Ce changement de permissions est-il exactement celui que SentriX vient de faire ?

    L'anti-nuke attribue un changement de permissions au dernier ``channel_update`` du
    journal : le modérateur qui a renommé le salon avant son +lock passait pour un raideur.
    Toute autre cible, permission ou valeur reste jugée par l'anti-nuke.
    """
    if avant.name != apres.name or getattr(avant, "category_id", None) != getattr(apres, "category_id", None):
        return False
    a, b = ({(c.id, d): v for c, r in s.overwrites.items() for d, v in r if v is not None} for s in (avant, apres))
    changes = [cle for cle in a.keys() | b.keys() if a.get(cle) is not b.get(cle)]
    limite = time.monotonic() - _RECENT_S

    def pose_ici(cle) -> bool:
        valeur, heure = _recents.get((apres.id, *cle), (None, -1e9))
        return heure >= limite and valeur is b.get(cle)

    return bool(changes) and all(map(pose_ici, changes))


def _marquer(salon_id: int, cible_id: int, droit: str, valeur: bool | None) -> None:
    # discord.py énumère « view_channel » sous le nom « read_messages ».
    droit = next(nom for nom, actif in discord.Permissions(**{droit: True}) if actif)
    maintenant = time.monotonic()
    for ancienne in [c for c, (_, t) in _recents.items() if maintenant - t > _RECENT_S]:
        del _recents[ancienne]
    _recents[(salon_id, cible_id, droit)] = (valeur, maintenant)


async def _poser(salon, cible, droit: str, valeur: bool | None, raison: str) -> None:
    regle = salon.overwrites_for(cible)
    setattr(regle, droit, valeur)
    # Une règle devenue vide est retirée, sauf @everyone qui existe toujours.
    vide = regle.is_empty() and cible != salon.guild.default_role
    _marquer(salon.id, cible.id, droit, valeur)
    await salon.set_permissions(cible, overwrite=None if vide else regle, reason=raison)
    _marquer(salon.id, cible.id, droit, valeur)  # l'appel a pu attendre une limite Discord


async def _cache_a_jour(salon, droit: str, attendus: list) -> None:
    """Attend (2 s au plus) que Discord nous ait renvoyé nos changements : la commande suivante lit ce cache."""
    limite = time.monotonic() + 2
    while time.monotonic() < limite and any(
        getattr(salon.overwrites_for(cible), droit) is not valeur for cible, valeur in attendus
    ):
        await asyncio.sleep(0.05)


async def _staff(bot, guild) -> set[int]:
    conf = await bot.db.get_guild_config(guild.id)
    mod_role = int((conf["mod_role"] if conf else 0) or 0)
    return {r.id for r in guild.roles if r.id != guild.id and (r.is_bot_managed() or r.id == mod_role or is_staff_role(r))}


async def _lignes(bot, salon, droit: str) -> list:
    return await bot.db.fetchall(
        "SELECT role_id, avant, pose FROM salons_fermes WHERE guild_id=? AND channel_id=? AND droit=?",
        (salon.guild.id, salon.id, droit),
    )


async def fermer(bot, salon, auteur: discord.Member, droit: str, raison: str) -> list:
    """Refuse ``droit`` à tous sauf au staff et aux bots ; renvoie les cibles que Discord a refusées.

    Lève l'erreur Discord si @everyone lui-même ne peut pas être modifié.
    """
    async with _verrous[salon.id]:
        return await _fermer(bot, salon, auteur, droit, raison)


async def rouvrir(bot, salon, droit: str, raison: str) -> list:
    """Remet chaque cible dans son état d'avant ; renvoie celles que Discord a refusées."""
    async with _verrous[salon.id]:
        return await _rouvrir(bot, salon, droit, raison)


async def _fermer(bot, salon, auteur: discord.Member, droit: str, raison: str) -> list:
    guild = salon.guild
    everyone = guild.default_role
    staff = await _staff(bot, guild)

    def a_le_droit(cible) -> bool:
        return getattr(salon.permissions_for(cible), droit)

    def garde_acces(membre) -> bool:
        return membre.id == guild.owner_id or membre.guild_permissions.administrator or any(
            getattr(salon.overwrites_for(c), droit) for c in (membre, *(r for r in membre.roles if r.id in staff))
        )

    # Le staff qui n'avait accès que par @everyone ou « Membre » le perdrait avec eux. Une
    # autorisation de rôle l'emporte sur un refus : si un seul de ses membres est privé du
    # droit (rôle Muet), le rôle n'est pas autorisé, seuls ceux qui l'avaient le sont.
    a_garder: dict = {}
    for role in guild.roles:
        if role.id not in staff or role.is_bot_managed() or getattr(salon.overwrites_for(role), droit) is not None:
            continue
        menaces = [m for m in role.members if a_le_droit(m) and not garde_acces(m)]
        if menaces and all(a_le_droit(m) for m in role.members):
            a_garder[role] = None
        else:
            a_garder.update(dict.fromkeys(menaces))

    # SentriX et l'auteur gardent l'accès qu'ils ont, sinon personne ne pourrait rouvrir d'ici.
    # shortcut: un auteur retiré du staff garde cet accès jusqu'à la réouverture du salon.
    cibles = [
        (m, True) for m in (guild.me, auteur)
        if a_le_droit(m) and not garde_acces(m) and not any(c in a_garder for c in (m, *m.roles))
    ]
    cibles.append((everyone, False))
    for cible, regle in salon.overwrites.items():
        if not getattr(regle, droit) or cible in (everyone, guild.me, auteur) or cible in a_garder:
            continue
        if isinstance(cible, discord.Role):
            exempte = cible.id in staff
        elif isinstance(cible, discord.Member):
            exempte = cible.bot or any(r.id in staff for r in cible.roles)
        else:
            continue  # membre parti du serveur
        if not exempte:
            cibles.append((cible, False))
    cibles += [(role, True) for role in a_garder]

    await bot.db.execute(_SCHEMA)
    refusees = []
    lignes = {int(l["role_id"]): l for l in await _lignes(bot, salon, droit)}
    for cible, voulu in cibles:
        cle = (guild.id, salon.id, droit, cible.id)
        actuel = getattr(salon.overwrites_for(cible), droit)
        ligne = lignes.get(cible.id)
        if actuel is voulu and (ligne or cible != everyone):
            continue
        # Encore dans l'état posé par un +lock précédent : l'origine en base reste la bonne.
        origine = int(ligne["avant"]) if ligne and actuel is bool(ligne["pose"]) else (-1 if actuel is None else int(actuel))
        await bot.db.execute(
            "INSERT INTO salons_fermes (guild_id, channel_id, droit, role_id, avant, pose) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(guild_id, channel_id, droit, role_id) DO UPDATE SET avant=excluded.avant, pose=excluded.pose",
            (*cle, origine, int(voulu)),
        )
        if actuel is voulu:
            continue  # @everyone déjà refusé avant nous : rien à changer sur Discord
        try:
            await _poser(salon, cible, droit, voulu, raison)
        except discord.HTTPException:
            if ligne:
                await bot.db.execute(f"UPDATE salons_fermes SET pose=? WHERE {_CLE}", (int(ligne["pose"]), *cle))
            else:
                await bot.db.execute(f"DELETE FROM salons_fermes WHERE {_CLE}", cle)
            if cible == everyone:
                await _rouvrir(bot, salon, droit, raison, seulement_memorise=True)
                raise
            refusees.append(cible)
    await _cache_a_jour(salon, droit, [c for c in cibles if c[0] not in refusees])
    return refusees


async def _rouvrir(bot, salon, droit: str, raison: str, *, seulement_memorise: bool = False) -> list:
    guild = salon.guild
    await bot.db.execute(_SCHEMA)
    lignes = await _lignes(bot, salon, droit)
    if not lignes and not seulement_memorise:
        # Fermé avant le 31/12/2026, ou à la main : ancien comportement.
        await _poser(salon, guild.default_role, droit, None, raison)
        return []
    refusees, attendus = [], []
    # @everyone d'abord, SentriX en dernier : il garde l'accès jusqu'au bout.
    for ligne in sorted(lignes, key=lambda l: (int(l["role_id"]) != guild.id, int(l["role_id"]) == guild.me.id)):
        ident, avant = int(ligne["role_id"]), int(ligne["avant"])
        regle = next((r for c, r in salon.overwrites.items() if c.id == ident), None)
        # Changé ou retiré à la main depuis : la décision du staff est gardée. Après un échec
        # à l'instant, le cache n'a pas encore nos propres changements : tout est défait.
        if seulement_memorise or (regle is not None and getattr(regle, droit) is bool(ligne["pose"])):
            cible = guild.get_role(ident) or guild.get_member(ident)
            try:
                # Membre parti : sa règle reste dans le salon et reviendrait avec lui.
                cible = cible or await bot.fetch_user(ident)
                valeur = None if avant < 0 else bool(avant)
                await _poser(salon, cible, droit, valeur, raison)
                attendus.append((cible, valeur))
            except discord.HTTPException:
                refusees.append(cible or discord.Object(ident))
                continue  # la ligne reste : une nouvelle tentative finira le travail
        await bot.db.execute(f"DELETE FROM salons_fermes WHERE {_CLE}", (guild.id, salon.id, droit, ident))
    await _cache_a_jour(salon, droit, attendus)
    return refusees

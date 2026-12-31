"""+lock / +hide pour tout le monde, et leur annulation exacte (31/12/2026).

Avant, seul @everyone était refusé : un rôle « Membre » ou un membre autorisé
explicitement dans le salon continuait de voir et d'écrire. L'état d'origine de
chaque cible est gardé en base, pour que +unlock / +unhide le remettent tel quel.
"""
from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque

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
#: (salon, cible, droit, valeur posée) -> heures des changements que Discord doit encore annoncer.
#: Chacun ne couvre qu'une annonce : refaire le même changement à la main reste jugé.
_recents: dict[tuple[int, int, str, bool | None], list[list[float]]] = {}
#: Les écouteurs de l'anti-nuke reçoivent le même événement : une seule réponse pour tous.
_reponses: deque[tuple[object, bool]] = deque(maxlen=50)
_RECENT_S = 15.0


def vient_de_sentrix(avant, apres) -> bool:
    for vu, reponse in _reponses:
        if vu is avant:
            return reponse
    _reponses.append((avant, _reconnaitre(avant, apres)))
    return _reponses[-1][1]


def _reconnaitre(avant, apres) -> bool:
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
    attendus = [
        [h for h in _recents.get((apres.id, *cle, b.get(cle)), ()) if h[0] >= limite] for cle in changes
    ]
    if not changes or not all(attendus):
        return False
    for cle, heures in zip(changes, attendus):
        _recents[(apres.id, *cle, b.get(cle))] = heures[1:]
    return True


def _marquer(salon_id: int, cible_id: int, droit: str, valeur: bool | None) -> list[float]:
    # discord.py énumère « view_channel » sous le nom « read_messages ».
    droit = next(nom for nom, actif in discord.Permissions(**{droit: True}) if actif)
    maintenant = time.monotonic()
    for cle in [c for c, heures in _recents.items() if not heures or maintenant - heures[-1][0] > _RECENT_S]:
        del _recents[cle]
    heure = [maintenant]
    _recents.setdefault((salon_id, cible_id, droit, valeur), []).append(heure)
    return heure


async def _poser(salon, cible, droit: str, valeur: bool | None, raison: str) -> None:
    regle = salon.overwrites_for(cible)
    if getattr(regle, droit) is valeur:
        return  # Discord n'annoncerait rien
    setattr(regle, droit, valeur)
    # Une règle devenue vide est retirée, sauf @everyone qui existe toujours.
    vide = regle.is_empty() and cible != salon.guild.default_role
    heure = _marquer(salon.id, cible.id, droit, valeur)
    try:
        await salon.set_permissions(cible, overwrite=None if vide else regle, reason=raison)
    except discord.HTTPException:
        heure[0] = float("-inf")  # refusé : aucune annonce ne viendra
        raise
    heure[0] = time.monotonic()  # l'appel a pu attendre une limite Discord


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

    Lève l'erreur Discord, sans rien laisser changé, si @everyone ou SentriX ne peut pas être modifié.
    """
    async with _verrous[salon.id]:
        return await _fermer(bot, salon, auteur, droit, raison)


async def rouvrir(bot, salon, droit: str, raison: str) -> list:
    """Remet chaque cible dans son état d'avant ; renvoie celles que Discord a refusées."""
    async with _verrous[salon.id]:
        return await _rouvrir(bot, salon, droit, raison)


async def _fermer(bot, salon, auteur: discord.Member, droit: str, raison: str) -> list:
    guild = salon.guild
    salon = await guild.fetch_channel(salon.id)  # le cache peut dater d'avant la commande précédente
    everyone = guild.default_role
    staff = await _staff(bot, guild)

    def a_le_droit(cible) -> bool:
        return getattr(salon.permissions_for(cible), droit)

    def garde_acces(membre) -> bool:
        return membre.id == guild.owner_id or membre.guild_permissions.administrator or any(
            getattr(salon.overwrites_for(c), droit) for c in (membre, *(r for r in membre.roles if r.id in staff))
        )

    # Staff et bots qui n'avaient accès que par @everyone ou « Membre » le perdraient avec eux. Une
    # autorisation de rôle l'emporte sur un refus : si un seul de ses membres est privé du
    # droit (rôle Muet), le rôle n'est pas autorisé, seuls ceux qui l'avaient le sont.
    a_garder: dict = {}
    for role in guild.roles:
        if role.id not in staff:
            continue
        menaces = [m for m in role.members if m not in (guild.me, auteur) and a_le_droit(m) and not garde_acces(m)]
        # Un refus posé sur le rôle staff est un choix du serveur : il n'est jamais retiré.
        libre = getattr(salon.overwrites_for(role), droit) is None
        if menaces and libre and all(a_le_droit(m) for m in role.members):
            a_garder[role] = None
        else:
            a_garder.update(dict.fromkeys(menaces))

    # SentriX et l'auteur gardent l'accès qu'ils ont, sinon personne ne pourrait rouvrir d'ici.
    # shortcut: un auteur retiré du staff garde cet accès jusqu'à la réouverture du salon.
    cibles = [(m, True) for m in (guild.me, auteur) if a_le_droit(m) and not garde_acces(m)]
    cibles.append((everyone, False))
    refusees = []
    for cible, regle in salon.overwrites.items():
        if not getattr(regle, droit) or cible in (everyone, guild.me, auteur) or cible in a_garder:
            continue
        if isinstance(cible, discord.Role):
            exempte = cible.id in staff
        elif isinstance(cible, discord.Member):
            exempte = cible.bot or any(r.id in staff for r in cible.roles)
        else:
            # Membre parti : son autorisation l'attendrait à son retour, salon fermé ou non.
            try:
                cible = await bot.fetch_user(cible.id)
            except discord.NotFound:
                continue  # compte supprimé : il ne reviendra pas
            except discord.HTTPException:
                refusees.append(cible)
                continue
            exempte = cible.bot
        if not exempte:
            cibles.append((cible, False))
    cibles += [(role, True) for role in a_garder]

    await bot.db.execute(_SCHEMA)
    lignes = {int(l["role_id"]): l for l in await _lignes(bot, salon, droit)}

    async def remettre_ligne(cible) -> None:
        cle, ligne = (guild.id, salon.id, droit, cible.id), lignes.get(cible.id)
        if ligne:
            await bot.db.execute(
                f"UPDATE salons_fermes SET avant=?, pose=? WHERE {_CLE}", (int(ligne["avant"]), int(ligne["pose"]), *cle)
            )
        else:
            await bot.db.execute(f"DELETE FROM salons_fermes WHERE {_CLE}", cle)

    faits = []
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
            await remettre_ligne(cible)
            if cible in (everyone, guild.me):  # sans son propre accès, SentriX ne pourrait plus rouvrir
                # Seulement ce que cette commande a changé : un salon déjà fermé le reste.
                if faits:
                    salon = await guild.fetch_channel(salon.id)
                for fait, etat in reversed(faits):
                    try:
                        await _poser(salon, fait, droit, etat, raison)
                    except discord.HTTPException:
                        continue  # la ligne reste : +unlock finira le travail
                    await remettre_ligne(fait)
                raise
            refusees.append(cible)
        else:
            faits.append((cible, actuel))
    return refusees


async def _rouvrir(bot, salon, droit: str, raison: str) -> list:
    guild = salon.guild
    salon = await guild.fetch_channel(salon.id)
    await bot.db.execute(_SCHEMA)
    lignes = await _lignes(bot, salon, droit)
    if not lignes:
        # Fermé avant le 31/12/2026, ou à la main : ancien comportement.
        await _poser(salon, guild.default_role, droit, None, raison)
        return []
    refusees = []
    # @everyone d'abord, SentriX en dernier : il garde l'accès jusqu'au bout.
    for ligne in sorted(lignes, key=lambda l: (int(l["role_id"]) != guild.id, int(l["role_id"]) == guild.me.id)):
        ident, avant = int(ligne["role_id"]), int(ligne["avant"])
        if refusees and ident == guild.me.id:
            break  # SentriX garde l'accès : sans lui, la prochaine tentative échouerait
        regle = next((r for c, r in salon.overwrites.items() if c.id == ident), None)
        # Changé ou retiré à la main depuis : la décision du staff est gardée.
        if regle is not None and getattr(regle, droit) is bool(ligne["pose"]):
            cible = guild.get_role(ident) or guild.get_member(ident)
            try:
                # Membre parti : sa règle reste dans le salon et reviendrait avec lui.
                cible = cible or await bot.fetch_user(ident)
                await _poser(salon, cible, droit, None if avant < 0 else bool(avant), raison)
            except discord.NotFound:
                pass  # compte supprimé : plus rien à rendre
            except discord.HTTPException:
                refusees.append(cible or discord.Object(ident))
                continue  # la ligne reste : une nouvelle tentative finira le travail
        await bot.db.execute(f"DELETE FROM salons_fermes WHERE {_CLE}", (guild.id, salon.id, droit, ident))
    return refusees

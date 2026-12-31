"""+lock / +hide pour tout le monde, et leur annulation exacte (31/12/2026).

Avant, seul @everyone était refusé : un rôle « Membre » ou un membre autorisé
explicitement dans le salon continuait de voir et d'écrire. L'état d'origine de
chaque cible est gardé en base, pour que +unlock / +unhide le remettent tel quel.
"""
from __future__ import annotations

import discord

from utils.channel_profiles import is_staff_role

# ``channel_id`` et ``role_id`` : ces noms suivent les salons et rôles recréés après un raid.
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS salons_fermes ("
    "guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, droit TEXT NOT NULL, "
    "role_id INTEGER NOT NULL, avant INTEGER NOT NULL, "
    "PRIMARY KEY (guild_id, channel_id, droit, role_id))"
)
_CLE = "guild_id=? AND channel_id=? AND droit=? AND role_id=?"


async def _poser(salon, cible, droit: str, valeur: bool | None, raison: str) -> None:
    regle = salon.overwrites_for(cible)
    setattr(regle, droit, valeur)
    # Une règle devenue vide est retirée, sauf @everyone qui existe toujours.
    vide = regle.is_empty() and cible != salon.guild.default_role
    await salon.set_permissions(cible, overwrite=None if vide else regle, reason=raison)


async def _staff(bot, guild) -> set[int]:
    conf = await bot.db.get_guild_config(guild.id)
    mod_role = int((conf["mod_role"] if conf else 0) or 0)
    return {r.id for r in guild.roles if r.id != guild.id and (r.is_bot_managed() or r.id == mod_role or is_staff_role(r))}


async def fermer(bot, salon, auteur: discord.Member, droit: str, raison: str) -> list:
    """Refuse ``droit`` à tous sauf au staff et aux bots ; renvoie les cibles que Discord a refusées.

    Lève l'erreur Discord si @everyone lui-même ne peut pas être modifié.
    """
    guild = salon.guild
    everyone = guild.default_role
    staff = await _staff(bot, guild)

    def garde_acces(membre) -> bool:
        return membre.id == guild.owner_id or membre.guild_permissions.administrator or any(
            r.id in staff and getattr(salon.overwrites_for(r), droit) for r in membre.roles
        )

    # SentriX et l'auteur gardent l'accès, sinon personne ne pourrait rouvrir d'ici.
    cibles = [(m, True) for m in (guild.me, auteur) if not garde_acces(m)]
    cibles.append((everyone, False))
    for cible, regle in salon.overwrites.items():
        if not getattr(regle, droit) or cible in (everyone, guild.me, auteur):
            continue
        if isinstance(cible, discord.Role):
            exempte = cible.id in staff
        elif isinstance(cible, discord.Member):
            exempte = cible.bot or any(r.id in staff for r in cible.roles)
        else:
            continue  # membre parti du serveur
        if not exempte:
            cibles.append((cible, False))

    await bot.db.execute(_SCHEMA)
    refusees = []
    for cible, voulu in cibles:
        cle = (guild.id, salon.id, droit, cible.id)
        actuel = getattr(salon.overwrites_for(cible), droit)
        if actuel is voulu:
            # Déjà fermé : soit par nous (l'origine est en base), soit avant nous.
            if cible == everyone:
                await bot.db.execute(
                    "INSERT INTO salons_fermes (guild_id, channel_id, droit, role_id, avant) VALUES (?,?,?,?,0) "
                    "ON CONFLICT(guild_id, channel_id, droit, role_id) DO NOTHING", cle,
                )
            continue
        await bot.db.execute(
            "INSERT INTO salons_fermes (guild_id, channel_id, droit, role_id, avant) VALUES (?,?,?,?,?) "
            "ON CONFLICT(guild_id, channel_id, droit, role_id) DO UPDATE SET avant=excluded.avant",
            (*cle, -1 if actuel is None else int(actuel)),
        )
        try:
            await _poser(salon, cible, droit, voulu, raison)
        except discord.HTTPException:
            await bot.db.execute(f"DELETE FROM salons_fermes WHERE {_CLE}", cle)
            if cible == everyone:
                await rouvrir(bot, salon, droit, raison, seulement_memorise=True)
                raise
            if not voulu:
                refusees.append(cible)
    return refusees


async def rouvrir(bot, salon, droit: str, raison: str, *, seulement_memorise: bool = False) -> list:
    """Remet chaque cible dans son état d'avant ; renvoie celles que Discord a refusées."""
    guild = salon.guild
    await bot.db.execute(_SCHEMA)
    lignes = await bot.db.fetchall(
        "SELECT role_id, avant FROM salons_fermes WHERE guild_id=? AND channel_id=? AND droit=?",
        (guild.id, salon.id, droit),
    )
    if not lignes and not seulement_memorise:
        # Fermé avant le 31/12/2026, ou à la main : ancien comportement.
        await _poser(salon, guild.default_role, droit, None, raison)
        return []
    refusees = []
    # @everyone d'abord, SentriX en dernier : il garde l'accès jusqu'au bout.
    for ligne in sorted(lignes, key=lambda l: (int(l["role_id"]) != guild.id, int(l["role_id"]) == guild.me.id)):
        ident, avant = int(ligne["role_id"]), int(ligne["avant"])
        cible = guild.get_role(ident) or guild.get_member(ident)
        if cible is not None:
            try:
                await _poser(salon, cible, droit, None if avant < 0 else bool(avant), raison)
            except discord.HTTPException:
                refusees.append(cible)
                continue  # la ligne reste : une nouvelle tentative finira le travail
        await bot.db.execute(f"DELETE FROM salons_fermes WHERE {_CLE}", (guild.id, salon.id, droit, ident))
    return refusees

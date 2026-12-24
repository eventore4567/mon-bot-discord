"""Prévenir les admins quand un membre est bloqué à la vérification (24/12/2026).

Le membre lisait « revue staff » mais personne n'était prévenu : il restait bloqué.
"""
from __future__ import annotations

import logging
import time

import discord

logger = logging.getLogger("bot.alerte-verification")

ADMINS_MAX = 10
PAUSE_SERVEUR = 10 * 60  # un raid ne doit pas envoyer cent mentions
PAUSE_MEMBRE = 24 * 60 * 60
_serveurs: dict[int, float] = {}
_membres: dict[tuple[int, int], float] = {}


async def _salon(bot, guild: discord.Guild, log_channel_id) -> discord.TextChannel | None:
    choisi = guild.get_channel(int(log_channel_id or 0))
    if isinstance(choisi, discord.TextChannel):
        return choisi
    from utils import log_service

    for type_log in ("automod", "security"):
        salon, _, _ = await log_service.route_for(bot, guild, type_log)
        if salon is not None:
            return salon
    return None


async def prevenir_admins(
    bot, membre: discord.Member, score: float, seuil: float, *, log_channel_id=None,
    verifie_id=None, non_verifie_id=None,
) -> bool:
    """Mentionne les admins dans le salon des logs. Vrai si le message est parti."""
    guild = membre.guild
    cle = (guild.id, membre.id)
    maintenant = time.monotonic()
    for memoire, duree in ((_serveurs, PAUSE_SERVEUR), (_membres, PAUSE_MEMBRE)):
        for ancien in [k for k, t in memoire.items() if maintenant - t >= duree]:
            del memoire[ancien]
    if guild.id in _serveurs or cle in _membres:
        return False
    # Réservé avant tout await : deux refus simultanés n'envoient qu'un message.
    _serveurs[guild.id] = _membres[cle] = maintenant
    try:
        salon = await _salon(bot, guild, log_channel_id)
        # Des personnes, pas un rôle : Discord ignore la mention d'un rôle non mentionnable.
        admins = sorted(
            (m for m in guild.members if not m.bot and m.guild_permissions.administrator),
            key=lambda m: m.id != guild.owner_id,
        )[:ADMINS_MAX]
        if salon is not None and admins:
            texte = (
                f"{' '.join(m.mention for m in admins)}\n"
                f"**Membre bloqué à la vérification :** {membre.mention} "
                f"({score:.1f}/20, il faut {seuil:.0f})."
            )
            if verifie_id and non_verifie_id:
                texte += (
                    f"\nPour le laisser entrer : donnez-lui <@&{verifie_id}> "
                    f"et retirez-lui <@&{non_verifie_id}>."
                )
            await salon.send(
                texte,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=admins),
            )
            return True
        logger.warning("Vérification bloquée sans salon de logs guild=%s user=%s", *cle)
    except Exception:  # noqa: BLE001 — l'alerte ne doit jamais casser la vérification
        logger.exception("Alerte de vérification impossible guild=%s user=%s", *cle)
    _serveurs.pop(guild.id, None)
    _membres.pop(cle, None)
    return False

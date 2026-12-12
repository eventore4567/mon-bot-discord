"""Logs vocaux lisibles et orientés événement pour SentriX.

Remplace uniquement le listener vocal du cog Logs :
- connexion -> membre + salon ;
- déconnexion -> membre + salon quitté + durée connue ;
- déplacement -> membre + avant/après + modérateur qui l'a déplacé ;
- mute/sourdine imposés par un modérateur -> membre + salon + qui ;
- les changements micro/casque/caméra sans changement de salon ne polluent plus log_voice.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

import discord
from discord.ext import commands

from utils import audit_entries, log_service

logger = logging.getLogger("bot.voice-logs-v2")


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} s"
    return f"{secs} s"


#: (serveur, action) -> {id d'entrée d'audit : unités déjà attribuées}.
_UNITES_CONSOMMEES: dict[tuple[int, str], dict[int, int]] = {}


async def _auteur_vocal(guild, action, membre_id: int, *, salon_id: int | None = None):
    """Le modérateur qui a déplacé, déconnecté ou rendu muet le membre, s'il y en a un.

    12/12/2026 : « ça montre pas qui a move ou qui a mute ». Discord ne note au
    journal d'audit que les actions faites par un AUTRE compte : sans entrée
    récente, le membre a agi lui-même.
    """
    try:
        async for entree in guild.audit_logs(limit=3, action=action):
            if (discord.utils.utcnow() - entree.created_at).total_seconds() > 10:
                break
            auteur = getattr(entree, "user", None)
            if auteur is None or auteur.id == membre_id:
                continue
            # Accesseur sûr : la propriété ``target`` lève TypeError sur certaines entrées (Codex, PR 767).
            cible_id = getattr(audit_entries.cible(entree), "id", None)
            extra = getattr(entree, "extra", None)
            salon = getattr(extra, "channel", None)
            if salon_id is not None and salon is not None and getattr(salon, "id", None) != salon_id:
                continue
            if cible_id is not None:
                if cible_id != membre_id:
                    continue
                return auteur
            # Déplacement/déconnexion : entrée SANS cible, que Discord cumule par
            # modérateur (``count`` augmente). Chaque unité ne sert qu'à UN
            # événement, sinon un départ volontaire juste après passait pour
            # l'œuvre du modérateur (Codex, PR 767).
            vus = _UNITES_CONSOMMEES.setdefault((getattr(guild, "id", 0), str(action)), {})
            entree_id = getattr(entree, "id", None) or id(entree)
            if vus.get(entree_id, 0) >= int(getattr(extra, "count", 1) or 1):
                continue
            vus[entree_id] = vus.get(entree_id, 0) + 1
            if len(vus) > 200:
                vus.pop(next(iter(vus)))
            return auteur
    except (discord.HTTPException, AttributeError):
        return None
    return None


def _seed_existing_sessions(bot: commands.Bot, sessions: dict[tuple[int, int], datetime | None]) -> None:
    """Marque les connexions déjà présentes sans inventer leur heure de début."""
    # discord.py 2.7 n'expose plus ``Guild.voice_states`` publiquement. La source
    # supportée est Member.voice ; elle donne le même résultat sans dépendre d'un
    # attribut interne susceptible de disparaître entre versions.
    for guild in bot.guilds:
        for member in guild.members:
            voice_state = getattr(member, "voice", None)
            if voice_state is not None and voice_state.channel is not None:
                sessions.setdefault((guild.id, int(member.id)), None)


def _remove_official_listener(bot: commands.Bot, logs_cog) -> int:
    listener = getattr(logs_cog, "on_voice_state_update", None)
    if listener is None:
        return 0
    removed = 0
    registered = bot.extra_events.get("on_voice_state_update", [])
    while listener in registered:
        bot.remove_listener(listener, "on_voice_state_update")
        removed += 1
        registered = bot.extra_events.get("on_voice_state_update", [])
    return removed


def install(bot: commands.Bot) -> bool:
    if getattr(bot, "_sentrix_voice_logs_v2", False):
        return True

    logs_cog = bot.get_cog("Logs")
    if logs_cog is None:
        logger.warning("Logs vocaux V2 non installés : cog Logs absent.")
        return False

    sessions: dict[tuple[int, int], datetime | None] = {}
    _seed_existing_sessions(bot, sessions)
    removed = _remove_official_listener(bot, logs_cog)

    async def on_ready() -> None:
        # Un reconnect Discord ne doit pas écraser le vrai début d'une session déjà suivie.
        _seed_existing_sessions(bot, sessions)

    async def on_voice_state_update(
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        # Micro/casque coupés PAR LE MEMBRE, stream, caméra : pas journalisés.
        # Un mute ou une sourdine imposés par un modérateur, si.
        if before.channel == after.channel:
            await _mute_serveur(member, before, after)
            return
        # Les reconnexions de SentriX lui-même (musique persistante, coupures
        # 1006 de Discord) postaient une paire départ/arrivée dans les logs du
        # serveur toutes les ~10 minutes (prod, 25-26/10).
        if getattr(member, "id", None) == getattr(getattr(bot, "user", None), "id", None):
            return

        key_id = (member.guild.id, member.id)
        before_channel = before.channel
        after_channel = after.channel
        now = discord.utils.utcnow()

        if before_channel is None and after_channel is not None:
            sessions[key_id] = now
            title = "Activité vocale — Connexion"
            fields = (
                ("Membre", member.mention, False),
                ("Salon", after_channel.mention, False),
            )
            event_type = "voice_join"

        elif before_channel is not None and after_channel is None:
            started_at = sessions.pop(key_id, None)
            fields_list: list[tuple[str, str, bool]] = [
                ("Membre", member.mention, False),
                ("Salon quitté", before_channel.mention, False),
            ]
            if started_at is not None:
                fields_list.append(
                    ("Durée", _format_duration((now - started_at).total_seconds()), False)
                )
            par = await _auteur_vocal(member.guild, discord.AuditLogAction.member_disconnect, member.id)
            if par is not None:
                fields_list.append(("Déconnecté par", par.mention, False))
            title = "Activité vocale — Déconnexion"
            fields = tuple(fields_list)
            event_type = "voice_leave"

        elif before_channel is not None and after_channel is not None:
            # Si SentriX a démarré pendant la session, garde l'état "durée inconnue".
            sessions.setdefault(key_id, None)
            title = "Activité vocale — Déplacement"
            par = await _auteur_vocal(
                member.guild, discord.AuditLogAction.member_move, member.id, salon_id=after_channel.id,
            )
            fields = (
                ("Membre", member.mention, False),
                ("Avant", before_channel.mention, False),
                ("Après", after_channel.mention, False),
                *((("Déplacé par", par.mention, False),) if par is not None else ()),
            )
            event_type = "voice_move"
        else:
            return

        panel = logs_cog._embed(title, fields=fields)
        event_key = log_service.make_event_key(
            member.guild.id,
            event_type,
            target_id=member.id,
            discriminator=(
                f"{before_channel.id if before_channel else 0}:"
                f"{after_channel.id if after_channel else 0}:"
                f"{int(time.time() // 2)}"
            ),
        )
        await logs_cog._send(
            member.guild,
            # event_type (voice_join/leave/move), pas "log_voice" : ce dernier
            # est un alias de CATEGORIE qui court-circuite canonical_event_type
            # avant qu'il ne puisse reconnaitre l'evenement precis via le titre —
            # narrative_body() tombait donc dans le fallback generique, qui
            # filtre les mentions courtes (Membre, Salon, Duree).
            event_type,
            panel,
            event_key=event_key,
        )

    async def _mute_serveur(member, before, after) -> None:
        changements = []
        if bool(before.mute) != bool(after.mute):
            changements.append("rendu muet" if after.mute else "n'est plus muet")
        if bool(before.deaf) != bool(after.deaf):
            changements.append("mis en sourdine" if after.deaf else "n'est plus en sourdine")
        if not changements or after.channel is None:
            return
        par = await _auteur_vocal(member.guild, discord.AuditLogAction.member_update, member.id)
        fields = (
            ("Membre", member.mention, False),
            ("Salon", after.channel.mention, False),
            ("Changement", " et ".join(changements), False),
            *((("Par", par.mention, False),) if par is not None else ()),
        )
        event_type = "voice_state"  # type précis, jamais l'alias de catégorie « log_voice »
        await logs_cog._send(
            member.guild, event_type, logs_cog._embed("Activité vocale — Micro/casque", fields=fields),
            event_key=log_service.make_event_key(
                member.guild.id, "voice_state", target_id=member.id,
                discriminator=f"{int(bool(after.mute))}{int(bool(after.deaf))}:{int(time.time() // 2)}",
            ),
        )

    bot.add_listener(on_ready, "on_ready")
    bot.add_listener(on_voice_state_update, "on_voice_state_update")
    bot._sentrix_voice_sessions_v2 = sessions
    bot._sentrix_voice_logs_v2_ready_listener = on_ready
    bot._sentrix_voice_logs_v2_listener = on_voice_state_update
    bot._sentrix_voice_logs_v2 = True
    logger.info(
        "Logs vocaux V2 actifs : listener legacy retiré=%s, connexion/déconnexion/déplacement séparés.",
        removed,
    )
    return True


__all__ = ["install"]

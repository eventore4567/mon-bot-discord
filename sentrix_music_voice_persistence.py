"""Persistance des connexions vocales de SentriX.

Une connexion créée par ``/music join`` ou ``/music play`` reste épinglée jusqu'à
``/music leave``. Une file vide, l'absence de membres humains ou la fin d'un titre
ne provoquent jamais de départ automatique. Si l'instance Discord redémarre, perd
sa connexion vocale ou qu'un failover HA a lieu, le salon mémorisé est rejoint de
nouveau dès que l'instance active est prête.

La volonté de rester dans le salon est persistée en SQLite et, lorsqu'il est
configuré, immédiatement checkpointée vers le stockage durable PostgreSQL. Aucun
état de lecture audio n'est inventé : seule la présence dans le salon vocal est
restaurée.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import re
import time
import types
from typing import Any

import discord
from discord.ext import commands

from utils.voix_reception import ClientVocal

logger = logging.getLogger("bot.music-persistence")

_RETRY_SECONDS = 30
_STALE_VOICE_CLIENT_SECONDS = 12
_VOICE_ABNORMAL_CLOSE_CODE = 1006
_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS music_voice_sessions (
    guild_id INTEGER PRIMARY KEY,
    voice_channel_id INTEGER NOT NULL,
    text_channel_id INTEGER,
    updated_at INTEGER NOT NULL
)
"""


class PersistentVoiceState:
    def __init__(self, bot: commands.Bot, cog: Any):
        self.bot = bot
        self.cog = cog
        self._schema_ready = False
        self._restore_lock = asyncio.Lock()
        self._closed = False
        self._watchdog_task: asyncio.Task | None = None
        self._last_abnormal_disconnect_at: dict[int, float] = {}
        # discord.py peut conserver un VoiceClient présent mais déconnecté pendant
        # un handshake mort. Sans horodatage, restore_all le considère "en cours de
        # reconnexion" pour toujours et ne recrée jamais la connexion.
        self._disconnected_since: dict[int, float] = {}

    async def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        await self.bot.db.execute(_TABLE_SQL)
        self._schema_ready = True

    async def _durable_checkpoint(self, reason: str) -> None:
        durable = getattr(self.bot, "sentrix_durable_store", None)
        if durable is None or not getattr(durable, "configured", False):
            return
        try:
            await asyncio.wait_for(
                durable.snapshot(reason=reason, clean_shutdown=False),
                timeout=15,
            )
        except Exception as exc:
            # La connexion vocale reste valide même si le miroir durable est
            # momentanément indisponible ; le prochain snapshot normal la reprendra.
            logger.warning("checkpoint vocal durable impossible: %s", exc)

    async def remember(
        self,
        guild_id: int,
        voice_channel_id: int,
        text_channel_id: int | None = None,
    ) -> None:
        await self.ensure_schema()
        previous = await self.bot.db.fetchone(
            "SELECT voice_channel_id, text_channel_id FROM music_voice_sessions WHERE guild_id = ?",
            (guild_id,),
        )
        changed = (
            previous is None
            or int(previous["voice_channel_id"]) != int(voice_channel_id)
            or (previous["text_channel_id"] if previous["text_channel_id"] is not None else None)
            != (int(text_channel_id) if text_channel_id is not None else None)
        )
        await self.bot.db.execute(
            "INSERT INTO music_voice_sessions "
            "(guild_id, voice_channel_id, text_channel_id, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET "
            "voice_channel_id=excluded.voice_channel_id, "
            "text_channel_id=excluded.text_channel_id, updated_at=excluded.updated_at",
            (guild_id, voice_channel_id, text_channel_id, int(time.time())),
        )
        if changed:
            logger.info(
                "salon vocal épinglé -> guild=%s voice=%s text=%s",
                guild_id,
                voice_channel_id,
                text_channel_id,
            )
            await self._durable_checkpoint("music_voice_pin")

    async def remember_queue(self, queue: Any) -> None:
        vc = getattr(queue, "voice_client", None)
        if vc is None:
            return
        try:
            connected = bool(vc.is_connected())
        except Exception:
            connected = False
        channel = getattr(vc, "channel", None)
        if not connected or channel is None:
            return
        text_channel = getattr(queue, "text_channel", None)
        await self.remember(
            int(queue.guild_id),
            int(channel.id),
            int(text_channel.id) if getattr(text_channel, "id", None) is not None else None,
        )

    async def forget(self, guild_id: int) -> None:
        await self.ensure_schema()
        existing = await self.bot.db.fetchone(
            "SELECT 1 FROM music_voice_sessions WHERE guild_id = ?",
            (guild_id,),
        )
        await self.bot.db.execute(
            "DELETE FROM music_voice_sessions WHERE guild_id = ?",
            (guild_id,),
        )
        self._disconnected_since.pop(int(guild_id), None)
        self._last_abnormal_disconnect_at.pop(int(guild_id), None)
        if existing is not None:
            logger.info("salon vocal désépinglé explicitement -> guild=%s", guild_id)
            await self._durable_checkpoint("music_voice_unpin")

    async def is_pinned(self, guild_id: int) -> bool:
        await self.ensure_schema()
        row = await self.bot.db.fetchone(
            "SELECT 1 FROM music_voice_sessions WHERE guild_id = ?",
            (guild_id,),
        )
        return row is not None

    async def restore_all(self) -> None:
        if self._closed or not self.bot.is_ready() or self.bot.is_closed():
            return
        async with self._restore_lock:
            await self.ensure_schema()

            # Source de vérité : si le système musique est activé dans +setup/dashboard,
            # SentriX DOIT être présent dans le vocal configuré sur chaque serveur.
            # On resynchronise donc les épingles depuis sentrix_music_settings à chaque
            # passage du watchdog, y compris pour les serveurs configurés avant V104.
            try:
                configured = await self.bot.db.fetchall(
                    "SELECT guild_id, voice_channel_id FROM sentrix_music_settings "
                    "WHERE enabled=1 AND voice_channel_id IS NOT NULL ORDER BY guild_id"
                )
            except Exception:
                configured = []

            configured_ids: set[int] = set()
            for item in configured:
                guild_id = int(item["guild_id"])
                voice_channel_id = int(item["voice_channel_id"])
                configured_ids.add(guild_id)
                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    continue
                channel = guild.get_channel(voice_channel_id)
                if channel is None or not hasattr(channel, "connect"):
                    continue
                await self.remember(guild_id, voice_channel_id, voice_channel_id)

            # Les réglages configurés peuvent créer/rafraîchir une épingle, mais leur
            # absence ne doit jamais supprimer une session persistante existante.
            # La désactivation explicite du système musique appelle déjà forget()
            # dans configure_system(); un restart, failover ou migration de schéma
            # ne doit donc pas être interprété comme un /music leave.
            rows = await self.bot.db.fetchall(
                "SELECT guild_id, voice_channel_id, text_channel_id "
                "FROM music_voice_sessions ORDER BY guild_id"
            )
            for row in rows:
                guild_id = int(row["guild_id"])
                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    # Le bot n'est plus dans ce serveur : la cible ne peut plus être
                    # rejointe et l'enregistrement serait définitivement orphelin.
                    await self.forget(guild_id)
                    continue

                voice_channel = guild.get_channel(int(row["voice_channel_id"]))
                if voice_channel is None or not hasattr(voice_channel, "connect"):
                    logger.warning(
                        "salon vocal épinglé introuvable, épingle supprimée -> guild=%s channel=%s",
                        guild_id,
                        row["voice_channel_id"],
                    )
                    await self.forget(guild_id)
                    continue

                queue = self.cog.get_queue(guild_id)
                text_id = row["text_channel_id"]
                if text_id is not None:
                    text_channel = guild.get_channel(int(text_id))
                    if text_channel is not None and hasattr(text_channel, "send"):
                        queue.text_channel = text_channel

                vc = getattr(guild, "voice_client", None)
                if vc is None and queue.voice_client is not None:
                    if queue.voice_client.is_connected():
                        vc = queue.voice_client
                    else:
                        # discord.py a déjà fermé cette connexion (SentriX sorti du salon). La
                        # refermer attendait 30 s une confirmation qui ne vient jamais (25/12/2026).
                        queue.voice_client = None
                if vc is not None:
                    try:
                        if vc.is_connected():
                            self._disconnected_since.pop(guild_id, None)
                            current_channel = getattr(vc, "channel", None)
                            if current_channel is not None and int(current_channel.id) != int(voice_channel.id):
                                # Le vocal choisi dans +setup/dashboard est la source
                                # de vérité. Même si SentriX a été déplacé manuellement,
                                # le watchdog le remet dans le vocal configuré.
                                await vc.move_to(voice_channel)
                            queue.voice_client = vc
                            queue.keep_connected = True
                            if hasattr(self.cog, "ensure_panels_for_current_members"):
                                await self.cog.ensure_panels_for_current_members(guild, voice_channel)
                            resume = getattr(self.cog, "resume_after_voice_reconnect", None)
                            if callable(resume):
                                await resume(queue)
                            continue

                        now = time.monotonic()
                        disconnected_at = self._disconnected_since.setdefault(guild_id, now)
                        if now - disconnected_at < _STALE_VOICE_CLIENT_SECONDS:
                            # Court handshake normal : on laisse discord.py terminer.
                            continue

                        # VoiceClient fantôme : après le délai de grâce on le force à
                        # se fermer puis on recrée une connexion propre. C'est le cas
                        # qui restait bloqué indéfiniment avant la phase 6.
                        logger.warning(
                            "voice client stale -> guild=%s channel=%s age=%.1fs ; reconnexion forcée",
                            guild_id,
                            voice_channel.id,
                            now - disconnected_at,
                        )
                        try:
                            await vc.disconnect(force=True)
                        except TypeError:
                            await vc.disconnect()
                        except Exception:
                            logger.debug(
                                "nettoyage du VoiceClient fantôme ignoré -> guild=%s",
                                guild_id,
                                exc_info=True,
                            )
                        queue.voice_client = None
                    except Exception as exc:
                        logger.warning(
                            "repositionnement vocal différé -> guild=%s channel=%s error=%s",
                            guild_id,
                            voice_channel.id,
                            str(exc)[:180],
                        )
                        continue

                try:
                    queue.voice_client = await voice_channel.connect(timeout=30, reconnect=True)
                    queue.keep_connected = True
                    self._disconnected_since.pop(guild_id, None)
                    if hasattr(self.cog, "ensure_panels_for_current_members"):
                        await self.cog.ensure_panels_for_current_members(guild, voice_channel)
                    resume = getattr(self.cog, "resume_after_voice_reconnect", None)
                    if callable(resume):
                        await resume(queue)
                    abnormal_at = self._last_abnormal_disconnect_at.pop(guild_id, None)
                    if abnormal_at is not None:
                        logger.warning(
                            "connexion vocale restaurée après fermeture websocket %s -> guild=%s channel=%s délai=%.1fs",
                            _VOICE_ABNORMAL_CLOSE_CODE,
                            guild_id,
                            voice_channel.id,
                            max(0.0, time.monotonic() - abnormal_at),
                        )
                    else:
                        logger.info(
                            "connexion vocale persistante restaurée -> guild=%s channel=%s",
                            guild_id,
                            voice_channel.id,
                        )
                except Exception as exc:
                    # Permissions, réseau ou Discord indisponible : on conserve l'épingle
                    # et on réessaie indéfiniment tant que /music leave n'est pas appelé.
                    logger.warning(
                        "reconnexion vocale différée -> guild=%s channel=%s error=%s",
                        guild_id,
                        voice_channel.id,
                        str(exc)[:180],
                    )
                    if guild_id in self._last_abnormal_disconnect_at:
                        logger.info(
                            "reprise vocale %s toujours en attente -> guild=%s channel=%s",
                            _VOICE_ABNORMAL_CLOSE_CODE,
                            guild_id,
                            voice_channel.id,
                        )

    async def note_gateway_disconnect(self, guild_id: int, *, code: int | None, reason: str = "") -> None:
        await self.ensure_schema()
        if int(code or 0) == _VOICE_ABNORMAL_CLOSE_CODE:
            self._last_abnormal_disconnect_at[int(guild_id)] = time.monotonic()
            logger.warning(
                "fermeture websocket voix %s détectée -> guild=%s reason=%s ; reprise sûre programmée",
                _VOICE_ABNORMAL_CLOSE_CODE,
                guild_id,
                reason[:160] if reason else "n/a",
            )
            await self.restore_all()
            return
        logger.info(
            "déconnexion gateway voix observée -> guild=%s code=%s reason=%s",
            guild_id,
            code,
            reason[:160] if reason else "n/a",
        )

    async def on_socket_response(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        event_type = payload.get("t")
        data = payload.get("d") or {}
        if event_type not in {"VOICE_SERVER_UPDATE", "VOICE_STATE_UPDATE"} or not isinstance(data, dict):
            return
        guild_id = data.get("guild_id")
        if guild_id is None:
            return
        code = data.get("code")
        reason = str(data.get("reason") or data.get("close_reason") or "")
        if code is None and reason:
            match = re.search(r"\b1006\b", reason)
            code = _VOICE_ABNORMAL_CLOSE_CODE if match else None
        if code is None:
            return
        try:
            await self.note_gateway_disconnect(int(guild_id), code=int(code), reason=reason)
        except (TypeError, ValueError):
            return

    async def on_ready(self) -> None:
        await self.restore_all()

    async def _noter_sortie(self, guild: Any, salon: Any) -> None:
        """Dit QUI a sorti SentriX : sans cela, une coupure passe pour une panne."""
        if not await self.is_pinned(guild.id):
            return  # /music leave ou désactivation : départ voulu
        from cogs.voice_logs_v2 import _auteur_vocal

        await asyncio.sleep(1)  # le journal d'audit arrive après l'événement vocal
        par = await _auteur_vocal(guild, discord.AuditLogAction.member_disconnect, self.bot.user.id)
        logger.warning(
            "SentriX sorti du vocal -> guild=%s channel=%s par=%s",
            guild.id, salon.id, par.id if par is not None else "inconnu (Discord ou audit illisible)",
        )

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        user = getattr(self.bot, "user", None)
        if user is None or getattr(member, "id", None) != getattr(user, "id", None):
            return
        guild = getattr(member, "guild", None)
        if guild is None:
            return

        # Une arrivée ou un déplacement du bot devient la nouvelle cible persistante.
        # Un départ externe, crash ou failover ne supprime JAMAIS l'épingle : le
        # watchdog rétablira la connexion. Seul /music leave appelle forget().
        channel = getattr(after, "channel", None)
        if channel is None and getattr(before, "channel", None) is not None:
            await self._noter_sortie(guild, before.channel)
        if channel is not None:
            self._disconnected_since.pop(int(guild.id), None)
            queue = self.cog.get_queue(guild.id)
            # La voix de l'IA gère elle-même sa présence : l'épingler la ferait revenir
            # sans fin comme si c'était la musique.
            if isinstance(getattr(guild, "voice_client", None), ClientVocal) and not queue.keep_connected:
                return
            queue.voice_client = getattr(guild, "voice_client", None) or queue.voice_client
            text_channel = getattr(queue, "text_channel", None)
            await self.remember(
                int(guild.id),
                int(channel.id),
                int(text_channel.id) if getattr(text_channel, "id", None) is not None else None,
            )

    async def watchdog(self) -> None:
        try:
            await self.bot.wait_until_ready()
            while not self._closed and not self.bot.is_closed():
                try:
                    await self.restore_all()
                except Exception:
                    logger.exception("watchdog de reconnexion vocale en échec")
                await asyncio.sleep(_RETRY_SECONDS)
        except asyncio.CancelledError:
            return

    def start(self) -> None:
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(
                self.watchdog(),
                name="sentrix-music-persistent-voice",
            )

    def close(self) -> None:
        self._closed = True
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()


def _find_context(args: tuple[Any, ...], kwargs: dict[str, Any]) -> commands.Context | None:
    ctx = kwargs.get("ctx")
    if isinstance(ctx, commands.Context):
        return ctx
    for value in args:
        if isinstance(value, commands.Context):
            return value
    return None


def install_on_cog(bot: commands.Bot, cog: Any) -> PersistentVoiceState:
    """Branche la persistance sur le Cog Music déjà enregistré."""
    existing = getattr(cog, "_sentrix_persistent_voice", None)
    if isinstance(existing, PersistentVoiceState):
        return existing

    state = PersistentVoiceState(bot, cog)
    cog._sentrix_persistent_voice = state

    # 1) Toute connexion/migration réussie via /music join ou /music play est épinglée.
    original_ensure_voice = cog._ensure_voice

    async def _ensure_voice_persistent(self, ctx):
        queue = await original_ensure_voice(ctx)
        if queue is not None:
            await state.remember_queue(queue)
        return queue

    cog._ensure_voice = types.MethodType(_ensure_voice_persistent, cog)

    # 2) Fin de file, salon vide ou /music stop ne doivent plus déclencher de départ.
    def _never_disconnect_for_inactivity(self, queue):
        cancel = getattr(self, "_cancel_disconnect", None)
        if callable(cancel):
            cancel(queue)
        logger.debug("départ automatique ignoré : salon vocal épinglé guild=%s", queue.guild_id)

    cog._schedule_disconnect = types.MethodType(_never_disconnect_for_inactivity, cog)

    # 3) /music leave est l'UNIQUE action qui retire l'épingle. Le wrapper conserve
    # la signature de la commande pour ne pas polluer les audits +/slash.
    leave_command = bot.get_command("music leave")
    if leave_command is not None and not getattr(leave_command, "_sentrix_persistent_leave", False):
        original_callback = leave_command.callback

        @functools.wraps(original_callback)
        async def _leave_with_unpin(*args, **kwargs):
            ctx = _find_context(args, kwargs)
            if ctx is not None and ctx.guild is not None:
                await state.forget(int(ctx.guild.id))
            return await original_callback(*args, **kwargs)

        try:
            _leave_with_unpin.__signature__ = inspect.signature(original_callback)
        except (TypeError, ValueError):
            pass
        leave_command.callback = _leave_with_unpin
        leave_command._sentrix_persistent_leave = True

    # 4) Restaurer immédiatement après READY, puis toutes les 30 s si Discord/Railway
    # a coupé la connexion. Une déconnexion externe ne vaut jamais "leave".
    bot.add_listener(state.on_ready, "on_ready")
    bot.add_listener(state.on_voice_state_update, "on_voice_state_update")
    bot.add_listener(state.on_socket_response, "on_socket_response")

    original_unload = getattr(cog, "cog_unload", None)

    def _cog_unload_persistent():
        state.close()
        try:
            bot.remove_listener(state.on_ready, "on_ready")
            bot.remove_listener(state.on_voice_state_update, "on_voice_state_update")
            bot.remove_listener(state.on_socket_response, "on_socket_response")
        except Exception:
            pass
        if callable(original_unload):
            return original_unload()
        return None

    cog.cog_unload = _cog_unload_persistent
    state.start()
    logger.info(
        "Musique V104 voix persistante active : aucun départ automatique ; "
        "reconnexion après restart/failover jusqu'à /music leave."
    )
    return state


__all__ = ["PersistentVoiceState", "install_on_cog"]

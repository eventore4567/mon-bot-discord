"""Fonctions SentriX Plus : starboard, vocaux temporaires, sticky, annonces planifiées et diagnostic serveur.

Cette extension est volontairement isolée : elle n'altère aucun moteur global de commandes,
aucun transport Discord et aucune couche de style existante.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from weakref import WeakValueDictionary
from typing import Any, Literal

import discord

from utils import embeds
from utils import sentrix_panels as panels
from discord.ext import commands, tasks

logger = logging.getLogger("bot.sentrix-plus")
# Intervalle minimal entre deux republications d'un même sticky : une rafale de
# messages ne provoque qu'une republication par intervalle, et un salon toujours
# actif garde son sticky visible (attendre le silence ne le republierait jamais).
STICKY_REPOST_DELAY_SECONDS = 3.0

STAR_EMOJI = "⭐"
VOICE_CATEGORY_NAME = "SENTRIX — VOCAUX"
VOICE_LOBBY_NAME = "➕・Créer ton vocal"
MAX_SCHEDULE_SECONDS = 30 * 24 * 3600
MIN_SCHEDULE_SECONDS = 60
_DELAY_RE = re.compile(r"^(\d+)(s|m|h|d|w)$", re.I)


def _mentions_for_author(channel: discord.TextChannel, author_id: int) -> discord.AllowedMentions:
    """Ce qu'un message envoyé AU NOM d'un membre a le droit de faire sonner.

    Le bot a presque toujours « Mentionner @everyone » ; s'en servir pour un
    texte écrit par quelqu'un qui ne l'a pas revient à lui prêter ce droit.
    Mesuré le 08/10/2026 : un modérateur (Gérer les messages, sans ce droit)
    programmait « @everyone » et le bot pinguait tout le serveur, ainsi qu'un
    rôle non mentionnable. La règle est celle de Discord, évaluée à l'envoi.
    """
    member = channel.guild.get_member(int(author_id))
    if member is not None and channel.permissions_for(member).mention_everyone:
        return discord.AllowedMentions(everyone=True, roles=True, users=True)
    mentionable = [role for role in channel.guild.roles if role.mentionable]
    return discord.AllowedMentions(everyone=False, roles=mentionable, users=True)


def _parse_delay(value: str) -> int | None:
    match = _DELAY_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    factor = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    seconds = amount * factor
    if seconds < MIN_SCHEDULE_SECONDS or seconds > MAX_SCHEDULE_SECONDS:
        return None
    return seconds


def _human_delay(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 86400:
        days = seconds // 86400
        hours = (seconds % 86400) // 3600
        return f"{days} j {hours} h" if hours else f"{days} j"
    if seconds >= 3600:
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    minutes = max(1, seconds // 60)
    return f"{minutes} min"



def _reponse(titre: str, description: str, *, kind: str = "brand") -> panels.Panneau:
    """Reponse SentriX Plus composee.

    Ce module repondait en texte brut ; il est passe a l'embed canonique, puis au
    panneau. Une description sur PLUSIEURS lignes devient une vraie section : ces
    reponses enumerent souvent ce qui vient de changer, et une enumeration en
    paragraphe se lit mal.
    """
    # Pas de section ici : une confirmation d'une ligne n'a rien a structurer.
    # Ce niveau est l'IDENTITE — banniere, accent, titre. Les ecrans qui ont
    # vraiment de la matiere sont composes a la main, la ou ils sont ecrits.
    resume = " ".join(l.strip() for l in str(description or "").split("\n") if l.strip())
    return panels.Panneau(
        titre=f"SentriX — {titre}",
        sous_titre=resume,
        kind=kind,
        pied="SentriX • Plus",
    )


class SentriXPlus(commands.Cog, name="SentriXPlus"):
    def __init__(self, bot: commands.Bot):
        # Cache negatif : la plupart des salons n'ont aucun sticky.
        self._no_sticky: dict[int, bool] = {}
        self.bot = bot
        self._sticky_locks: dict[int, asyncio.Lock] = {}
        self._voicehub_locks: WeakValueDictionary[tuple[int, int], asyncio.Lock] = WeakValueDictionary()
        # Une seule republication du sticky en attente par salon.
        self._sticky_pending: dict[int, asyncio.Task] = {}

    async def cog_load(self) -> None:
        await self._ensure_tables()
        if not self.scheduled_worker.is_running():
            self.scheduled_worker.start()
        try:
            from . import utility
            utility.CATEGORY_LABELS.setdefault("SentriXPlus", "Extensions SentriX")
        except Exception:
            logger.debug("Impossible d'ajouter SentriXPlus à l'aide.", exc_info=True)

    async def cog_unload(self) -> None:
        if self.scheduled_worker.is_running():
            self.scheduled_worker.cancel()
        for tache in list(self._sticky_pending.values()):
            tache.cancel()
        self._sticky_pending.clear()

    async def _ensure_tables(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS sentrix_starboard_config (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                threshold INTEGER NOT NULL DEFAULT 3
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sentrix_starboard_items (
                source_message_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                source_channel_id INTEGER NOT NULL,
                starboard_message_id INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sentrix_voicehub_config (
                guild_id INTEGER PRIMARY KEY,
                lobby_channel_id INTEGER NOT NULL,
                category_id INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sentrix_temp_voice (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sentrix_sticky (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                message_id INTEGER,
                every_messages INTEGER NOT NULL DEFAULT 5,
                counter INTEGER NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sentrix_scheduled_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                due_at INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            )
            """,
        ]
        for statement in statements:
            await self.bot.db.execute(statement)

    # ------------------------------------------------------------------
    # STARBOARD
    # ------------------------------------------------------------------

    @commands.command(name="starboard-setup", aliases=["starboardsetup"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def starboard_setup(self, ctx: commands.Context, channel: discord.TextChannel, threshold: int = 3):
        """Configure le Starboard : +starboard-setup #best-of 3"""
        threshold = max(2, min(25, int(threshold)))
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO sentrix_starboard_config(guild_id,channel_id,threshold) VALUES(?,?,?)",
            (ctx.guild.id, channel.id, threshold),
        )
        # « étoile » en toutes lettres : la couche de texte sobre retire les emojis,
        # et « réactions . » ne disait plus QUELLE réaction mettre.
        await panels.envoyer(ctx, _reponse("Starboard", f'Starboard activé dans {channel.mention}. Un message y apparaîtra à partir de {threshold} réactions « étoile ».', kind="success"))

    @commands.command(name="starboard-off", help="Désactiver le starboard.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def starboard_off(self, ctx: commands.Context):
        await self.bot.db.execute("DELETE FROM sentrix_starboard_config WHERE guild_id=?", (ctx.guild.id,))
        await panels.envoyer(ctx, _reponse("Starboard", 'Starboard désactivé sur ce serveur.', kind="success"))

    async def _refresh_starboard(self, guild_id: int | None, channel_id: int, message_id: int, emoji: str) -> None:
        if guild_id is None or emoji != STAR_EMOJI:
            return
        config = await self.bot.db.fetchone(
            "SELECT channel_id,threshold FROM sentrix_starboard_config WHERE guild_id=?",
            (guild_id,),
        )
        if not config or int(config["channel_id"]) == int(channel_id):
            return

        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            return
        source_channel = guild.get_channel(int(channel_id))
        board_channel = guild.get_channel(int(config["channel_id"]))
        if not isinstance(source_channel, (discord.TextChannel, discord.Thread)):
            return
        if not isinstance(board_channel, discord.TextChannel):
            return

        try:
            message = await source_channel.fetch_message(int(message_id))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

        count = 0
        for reaction in message.reactions:
            if str(reaction.emoji) == STAR_EMOJI:
                count = int(reaction.count)
                break

        existing = await self.bot.db.fetchone(
            "SELECT starboard_message_id FROM sentrix_starboard_items WHERE source_message_id=?",
            (message.id,),
        )
        threshold = int(config["threshold"])

        if count < threshold:
            if existing:
                try:
                    board_message = await board_channel.fetch_message(int(existing["starboard_message_id"]))
                    await board_message.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
                await self.bot.db.execute(
                    "DELETE FROM sentrix_starboard_items WHERE source_message_id=?",
                    (message.id,),
                )
            return

        embed = discord.Embed(
            description=(message.content[:3500] if message.content else "Message sans texte."),
            colour=discord.Colour.gold(),
            timestamp=message.created_at,
        )
        embed.set_author(
            name=getattr(message.author, "display_name", str(message.author)),
            icon_url=message.author.display_avatar.url,
        )
        embed.add_field(name="Message", value=f"[Ouvrir le message]({message.jump_url})", inline=False)
        embed.set_footer(text=f"{count} étoile(s) • #{getattr(source_channel, 'name', 'salon')}")

        for attachment in message.attachments:
            if str(attachment.content_type or "").startswith("image/"):
                embed.set_image(url=attachment.url)
                break

        content = f"{STAR_EMOJI} **{count}** • {source_channel.mention}"
        if existing:
            try:
                board_message = await board_channel.fetch_message(int(existing["starboard_message_id"]))
                await board_message.edit(content=content, embed=embed)
                return
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.bot.db.execute(
                    "DELETE FROM sentrix_starboard_items WHERE source_message_id=?",
                    (message.id,),
                )

        try:
            sent = await panels.envoyer(board_channel, panels.depuis_embed(embed))
        except (discord.Forbidden, discord.HTTPException):
            return
        await self.bot.db.execute(
            "INSERT OR REPLACE INTO sentrix_starboard_items(source_message_id,guild_id,source_channel_id,starboard_message_id) VALUES(?,?,?,?)",
            (message.id, guild.id, source_channel.id, sent.id),
        )

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        await self._refresh_starboard(payload.guild_id, payload.channel_id, payload.message_id, str(payload.emoji))

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        await self._refresh_starboard(payload.guild_id, payload.channel_id, payload.message_id, str(payload.emoji))

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        row = await self.bot.db.fetchone(
            "SELECT guild_id,starboard_message_id FROM sentrix_starboard_items WHERE source_message_id=?",
            (payload.message_id,),
        )
        if not row:
            return
        config = await self.bot.db.fetchone(
            "SELECT channel_id FROM sentrix_starboard_config WHERE guild_id=?",
            (row["guild_id"],),
        )
        if config:
            guild = self.bot.get_guild(int(row["guild_id"]))
            channel = guild.get_channel(int(config["channel_id"])) if guild else None
            if isinstance(channel, discord.TextChannel):
                try:
                    message = await channel.fetch_message(int(row["starboard_message_id"]))
                    await message.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
        await self.bot.db.execute(
            "DELETE FROM sentrix_starboard_items WHERE source_message_id=?",
            (payload.message_id,),
        )

    # ------------------------------------------------------------------
    # VOICE HUB
    # ------------------------------------------------------------------

    @commands.command(name="voicehub-setup")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def voicehub_setup(self, ctx: commands.Context):
        """Crée un salon vocal qui génère automatiquement des vocaux privés."""
        guild = ctx.guild
        me = guild.me
        if me is None or not me.guild_permissions.manage_channels or not me.guild_permissions.move_members:
            return await panels.envoyer(ctx, _reponse("VoiceHub", 'SentriX a besoin de Gérer les salons et Déplacer des membres pour activer VoiceHub.', kind="danger"))

        category = discord.utils.get(guild.categories, name=VOICE_CATEGORY_NAME)
        if category is None:
            category = await guild.create_category(VOICE_CATEGORY_NAME, reason="SentriX VoiceHub")

        lobby = discord.utils.get(category.voice_channels, name=VOICE_LOBBY_NAME)
        if lobby is None:
            lobby = await guild.create_voice_channel(VOICE_LOBBY_NAME, category=category, reason="SentriX VoiceHub")

        await self.bot.db.execute(
            "INSERT OR REPLACE INTO sentrix_voicehub_config(guild_id,lobby_channel_id,category_id) VALUES(?,?,?)",
            (guild.id, lobby.id, category.id),
        )
        await panels.envoyer(ctx, _reponse("VoiceHub", f'VoiceHub activé : rejoignez {lobby.mention} pour créer automatiquement votre propre salon vocal.', kind="success"))

    @commands.command(name="voicehub-off", help="Désactiver les vocaux temporaires.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def voicehub_off(self, ctx: commands.Context):
        await self.bot.db.execute("DELETE FROM sentrix_voicehub_config WHERE guild_id=?", (ctx.guild.id,))
        await panels.envoyer(ctx, _reponse("VoiceHub", "VoiceHub désactivé. Les vocaux temporaires existants restent actifs jusqu'à ce qu'ils soient vides.", kind="success"))

    async def _owned_voice(self, ctx: commands.Context) -> tuple[discord.VoiceChannel | None, Any | None]:
        voice = getattr(ctx.author, "voice", None)
        channel = getattr(voice, "channel", None)
        if not isinstance(channel, discord.VoiceChannel):
            return None, None
        row = await self.bot.db.fetchone(
            "SELECT owner_id FROM sentrix_temp_voice WHERE channel_id=?",
            (channel.id,),
        )
        if not row or int(row["owner_id"]) != int(ctx.author.id):
            return channel, None
        return channel, row

    @commands.command(name="voice-name", help="Renommer votre vocal temporaire.")
    @commands.guild_only()
    async def voice_name(self, ctx: commands.Context, *, nom: str):
        # « nom » et non « name » : V18 et V76 prennent « name » pour un paramètre
        # interne de wrapper et reconstruisent le parseur à l'appel (audit 28/10/2026).
        channel, row = await self._owned_voice(ctx)
        if channel is None or row is None:
            return await panels.envoyer(ctx, _reponse("Salon vocal", "Vous devez être propriétaire d'un vocal temporaire SentriX.", kind="danger"))
        nom = str(nom).strip()[:90]
        if len(nom) < 2:
            return await panels.envoyer(ctx, _reponse("Salon vocal", 'Choisissez un nom de salon plus long.', kind="danger"))
        await channel.edit(name=nom, reason=f"VoiceHub : renommage par {ctx.author}")
        await panels.envoyer(ctx, _reponse("Salon vocal", f"Votre vocal s'appelle maintenant « {nom} ».", kind="success"))

    @commands.command(name="voice-limit", help="Limiter le nombre de membres dans votre vocal (0 = illimité).")
    @commands.guild_only()
    async def voice_limit(self, ctx: commands.Context, limit: int):
        channel, row = await self._owned_voice(ctx)
        if channel is None or row is None:
            return await panels.envoyer(ctx, _reponse("Salon vocal", "Vous devez être propriétaire d'un vocal temporaire SentriX.", kind="danger"))
        if limit < 0 or limit > 99:
            return await panels.envoyer(ctx, _reponse("Salon vocal", 'La limite doit être comprise entre 0 et 99. 0 signifie illimité.', kind="danger"))
        await channel.edit(user_limit=limit, reason=f"VoiceHub : limite par {ctx.author}")
        await panels.envoyer(ctx, _reponse("Salon vocal", f"Limite du vocal : {('illimitée' if limit == 0 else limit)}.", kind="success"))

    @commands.command(name="voice-lock", help="Empêcher de nouveaux membres de rejoindre votre vocal.")
    @commands.guild_only()
    async def voice_lock(self, ctx: commands.Context):
        channel, row = await self._owned_voice(ctx)
        if channel is None or row is None:
            return await panels.envoyer(ctx, _reponse("Salon vocal", "Vous devez être propriétaire d'un vocal temporaire SentriX.", kind="danger"))
        overwrite = channel.overwrites_for(ctx.guild.default_role)
        overwrite.connect = False
        await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite, reason="VoiceHub : verrouillage")
        owner_overwrite = channel.overwrites_for(ctx.author)
        owner_overwrite.connect = True
        owner_overwrite.manage_channels = True
        owner_overwrite.move_members = True
        await channel.set_permissions(ctx.author, overwrite=owner_overwrite, reason="VoiceHub : propriétaire")
        await panels.envoyer(ctx, _reponse("Salon vocal", 'Votre vocal est maintenant verrouillé.', kind="success"))

    @commands.command(name="voice-unlock", help="Rouvrir votre vocal aux membres.")
    @commands.guild_only()
    async def voice_unlock(self, ctx: commands.Context):
        channel, row = await self._owned_voice(ctx)
        if channel is None or row is None:
            return await panels.envoyer(ctx, _reponse("Salon vocal", "Vous devez être propriétaire d'un vocal temporaire SentriX.", kind="danger"))
        overwrite = channel.overwrites_for(ctx.guild.default_role)
        overwrite.connect = None
        await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite, reason="VoiceHub : déverrouillage")
        await panels.envoyer(ctx, _reponse("Salon vocal", 'Votre vocal est de nouveau ouvert.', kind="success"))

    @commands.command(name="voice-transfer", help="Donner votre vocal temporaire à un autre membre.")
    @commands.guild_only()
    async def voice_transfer(self, ctx: commands.Context, member: discord.Member):
        channel, row = await self._owned_voice(ctx)
        if channel is None or row is None:
            return await panels.envoyer(ctx, _reponse("Salon vocal", "Vous devez être propriétaire d'un vocal temporaire SentriX.", kind="danger"))
        if member.bot or member not in channel.members:
            return await panels.envoyer(ctx, _reponse("Salon vocal", 'Le nouveau propriétaire doit être un membre présent dans votre vocal.', kind="danger"))
        await self.bot.db.execute(
            "UPDATE sentrix_temp_voice SET owner_id=? WHERE channel_id=?",
            (member.id, channel.id),
        )
        old_overwrite = channel.overwrites_for(ctx.author)
        old_overwrite.manage_channels = None
        old_overwrite.move_members = None
        await channel.set_permissions(ctx.author, overwrite=old_overwrite, reason="VoiceHub : transfert")
        new_overwrite = channel.overwrites_for(member)
        new_overwrite.connect = True
        new_overwrite.manage_channels = True
        new_overwrite.move_members = True
        await channel.set_permissions(member, overwrite=new_overwrite, reason="VoiceHub : nouveau propriétaire")
        # La mention etait dans le texte du message et notifiait donc le nouveau
        # proprietaire. Un message Components V2 n'accepte pas de `content` : la
        # mention vit donc dans le panneau, et allowed_mentions decide seul si elle
        # notifie — ouvert sur ce membre, ferme sur @everyone et les roles.
        await panels.envoyer(
            ctx,
            panels.Panneau(
                titre="SentriX — Salon vocal",
                sous_titre=f"{member.mention} est maintenant propriétaire de ce vocal.",
                kind="success",
                sections=[
                    panels.Section(
                        "Ce qui change",
                        [
                            panels.Ligne("Nouveau propriétaire", member.mention),
                            panels.Ligne(
                                "Il peut désormais",
                                "Renommer, limiter, verrouiller le salon",
                                indice="`+voice-name`, `+voice-limit`, `+voice-lock`.",
                            ),
                        ],
                    )
                ],
                pied="SentriX • Plus",
            ),
            mentionner=member,
        )

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or before.channel == after.channel:
            return

        if after.channel is not None:
            config = await self.bot.db.fetchone(
                "SELECT lobby_channel_id,category_id FROM sentrix_voicehub_config WHERE guild_id=?",
                (member.guild.id,),
            )
            if config and int(config["lobby_channel_id"]) == int(after.channel.id):
                def still_in_lobby() -> bool:
                    current_voice = getattr(member, "voice", None)
                    return getattr(getattr(current_voice, "channel", None), "id", None) == after.channel.id

                # Un seul traitement de création/réutilisation par propriétaire
                # dans cette instance ; la référence faible ne retient pas les
                # membres qui ont quitté le traitement.
                lock = self._voicehub_locks.setdefault((member.guild.id, member.id), asyncio.Lock())
                async with lock:
                    if not still_in_lobby():
                        return
                    existing = await self.bot.db.fetchone(
                        "SELECT channel_id FROM sentrix_temp_voice WHERE guild_id=? AND owner_id=?",
                        (member.guild.id, member.id),
                    )
                    if not still_in_lobby():
                        return
                    if existing:
                        channel_id = int(existing["channel_id"])
                        current = member.guild.get_channel(channel_id)
                        if current is None:
                            # Un cache froid ne prouve pas que le salon a disparu.
                            try:
                                current = await member.guild.fetch_channel(channel_id)
                            except discord.NotFound:
                                pass
                            except discord.HTTPException:
                                logger.warning("Salon VoiceHub non vérifiable dans %s", member.guild.id)
                                return
                        if not still_in_lobby():
                            return
                        if isinstance(current, discord.VoiceChannel):
                            try:
                                await member.move_to(current)
                            except discord.HTTPException:
                                logger.warning("Déplacement VoiceHub impossible dans %s", member.guild.id)
                            # Un déplacement refusé ne rend pas le salon inexistant.
                            return
                        if current is not None:
                            return
                        await self.bot.db.execute(
                            "DELETE FROM sentrix_temp_voice WHERE channel_id=?",
                            (channel_id,),
                        )

                    if not still_in_lobby():
                        return
                    category = member.guild.get_channel(int(config["category_id"]))
                    if not isinstance(category, discord.CategoryChannel):
                        return
                    try:
                        channel = await member.guild.create_voice_channel(
                            f"{member.display_name} • vocal"[:100],
                            category=category,
                            reason="SentriX VoiceHub",
                        )
                        owner_overwrite = channel.overwrites_for(member)
                        owner_overwrite.connect = True
                        owner_overwrite.manage_channels = True
                        owner_overwrite.move_members = True
                        await channel.set_permissions(member, overwrite=owner_overwrite, reason="SentriX VoiceHub")
                        await self.bot.db.execute(
                            "INSERT OR REPLACE INTO sentrix_temp_voice(channel_id,guild_id,owner_id) VALUES(?,?,?)",
                            (channel.id, member.guild.id, member.id),
                        )
                        if still_in_lobby():
                            await member.move_to(channel)
                    except (discord.Forbidden, discord.HTTPException):
                        logger.warning("Création VoiceHub impossible dans %s", member.guild.id, exc_info=True)

        if before.channel is not None:
            row = await self.bot.db.fetchone(
                "SELECT channel_id FROM sentrix_temp_voice WHERE channel_id=?",
                (before.channel.id,),
            )
            if row and len(before.channel.members) == 0:
                try:
                    await before.channel.delete(reason="SentriX VoiceHub : salon vide")
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    # Conserver le suivi des salons dont le retrait n'est pas confirmé.
                    logger.warning("Retrait VoiceHub non confirmé dans %s", member.guild.id)
                    return
                await self.bot.db.execute(
                    "DELETE FROM sentrix_temp_voice WHERE channel_id=?",
                    (before.channel.id,),
                )

    # ------------------------------------------------------------------
    # STICKY MESSAGES
    # ------------------------------------------------------------------

    @staticmethod
    def _sticky_decode(stored: str) -> tuple[str, str]:
        value = str(stored or "")
        for prefix, mode in (
            ("__SENTRIX_BANNER__", "banner"),
            ("__SENTRIX_EMBED__", "embed"),
            ("__SENTRIX_TEXT__", "text"),
        ):
            if value.startswith(prefix):
                return mode, value[len(prefix):]
        return "text", value

    @staticmethod
    def _sticky_encode(content: str, mode: str) -> str:
        prefix = {
            "text": "__SENTRIX_TEXT__",
            "embed": "__SENTRIX_EMBED__",
            "banner": "__SENTRIX_BANNER__",
        }.get(mode)
        if prefix is None:
            raise ValueError("Format sticky inconnu.")
        return prefix + content

    async def _sticky_post(self, channel: discord.TextChannel, content: str, mode: str):
        kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
        if mode == "text":
            kwargs["content"] = content
        elif mode == "embed":
            kwargs["embed"] = discord.Embed(description=content)
        elif mode == "banner":
            # Deux embeds distincts : la bande 1200x24 précède réellement le
            # texte, au lieu de se retrouver au bas de l'embed.
            from utils.premium_log_banners import get_premium_log_banner, BANNER_FILENAME
            strip = discord.Embed()
            strip.set_image(url=f"attachment://{BANNER_FILENAME}")
            kwargs["embeds"] = [strip, discord.Embed(description=content)]
            kwargs["file"] = discord.File(str(get_premium_log_banner()), filename=BANNER_FILENAME)
        else:
            raise ValueError("Format sticky inconnu.")
        return await channel.send(**kwargs)

    async def _sticky_store(self, guild_id: int, channel: discord.TextChannel, content: str, mode: str):
        if len(content) > 1700 or not content.strip():
            raise ValueError("Le sticky doit contenir entre 1 et 1700 caractères.")
        lock = self._sticky_locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            old = await self.bot.db.fetchone(
                "SELECT message_id FROM sentrix_sticky WHERE channel_id=? AND guild_id=?",
                (channel.id, guild_id),
            )
            # Publier avant de remplacer l'ancien évite de perdre un sticky si
            # Discord refuse les messages ou les pièces jointes.
            new = await self._sticky_post(channel, content, mode)
            try:
                await self.bot.db.execute(
                    "INSERT OR REPLACE INTO sentrix_sticky"
                    "(channel_id,guild_id,content,message_id,every_messages,counter) "
                    "VALUES(?,?,?,?,1,0)",
                    (channel.id, guild_id, self._sticky_encode(content, mode), new.id),
                )
            except Exception:
                try:
                    await new.delete()
                except discord.HTTPException:
                    pass
                raise
            self._no_sticky.pop(channel.id, None)
            if old and old["message_id"]:
                try:
                    previous = await channel.fetch_message(int(old["message_id"]))
                    await previous.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass


    @commands.group(name="sticky", invoke_without_command=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky(self, ctx: commands.Context):
        """Le préfixe + ouvre un mini setup avec bannière et menus Discord."""
        from .sticky_setup_ui import open_sticky_setup
        await open_sticky_setup(ctx, self)

    @sticky.command(name="add")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_add(
        self, ctx: commands.Context,
        channel: discord.TextChannel,
        format: Literal["texte", "embed", "banniere"],
        message: str,
        channel_2: discord.TextChannel | None = None,
        channel_3: discord.TextChannel | None = None,
        channel_4: discord.TextChannel | None = None,
        channel_5: discord.TextChannel | None = None,
    ):
        """Champs /sticky add : salon, format, message et autres salons facultatifs."""
        await self._sticky_slash_apply(
            ctx, "add", channel, format, message,
            [channel_2, channel_3, channel_4, channel_5],
        )

    @sticky.command(name="edit")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_edit(
        self, ctx: commands.Context,
        channel: discord.TextChannel,
        format: Literal["texte", "embed", "banniere"],
        message: str,
        channel_2: discord.TextChannel | None = None,
        channel_3: discord.TextChannel | None = None,
        channel_4: discord.TextChannel | None = None,
        channel_5: discord.TextChannel | None = None,
    ):
        """Champs /sticky edit : salons, format et nouveau texte."""
        await self._sticky_slash_apply(
            ctx, "edit", channel, format, message,
            [channel_2, channel_3, channel_4, channel_5],
        )

    async def _sticky_slash_apply(
        self, ctx: commands.Context, action: str,
        channel: discord.TextChannel, mode: str, content: str,
        extra_channels: list[discord.TextChannel | None],
    ):
        mode = {"texte": "text", "embed": "embed", "banniere": "banner"}.get(mode, mode)
        channels = list(dict.fromkeys(c for c in [channel, *extra_channels] if c is not None))
        if not channels or len(channels) > 5:
            return await ctx.send("Choisissez entre 1 et 5 salons.", ephemeral=bool(ctx.interaction))
        if not 1 <= len(str(content).strip()) <= 1700:
            return await ctx.send("Le texte doit contenir 1 à 1700 caractères.", ephemeral=bool(ctx.interaction))
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        successes, errors = [], []
        for target in channels:
            if not isinstance(target, discord.TextChannel) or target.guild.id != ctx.guild.id:
                errors.append("Salon invalide")
                continue
            bot_perms = target.permissions_for(ctx.guild.me)
            user_perms = target.permissions_for(ctx.author)
            if not (
                user_perms.manage_messages and bot_perms.view_channel
                and bot_perms.send_messages and bot_perms.manage_messages
                and (mode == "text" or bot_perms.embed_links)
                and (mode != "banner" or bot_perms.attach_files)
            ):
                errors.append(target.mention)
                continue
            try:
                if action == "edit":
                    existing = await self.bot.db.fetchone(
                        "SELECT channel_id FROM sentrix_sticky WHERE guild_id=? AND channel_id=?",
                        (ctx.guild.id, target.id),
                    )
                    if not existing:
                        errors.append(target.mention)
                        continue
                await self._sticky_store(ctx.guild.id, target, str(content).strip(), mode)
                successes.append(target.mention)
            except (ValueError, OSError, discord.HTTPException):
                logger.exception("Échec de mise à jour sticky dans %s", target.id)
                errors.append(target.mention)
        result = f"{len(successes)} salon(s) mis à jour."
        if errors:
            result += "\nÉchec : " + ", ".join(errors)
        await ctx.send(
            result, ephemeral=bool(ctx.interaction),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @sticky.command(name="list", description="Lister les messages épinglés automatiques du serveur.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_list(self, ctx: commands.Context):
        rows = await self.bot.db.fetchall(
            "SELECT channel_id,content FROM sentrix_sticky WHERE guild_id=? ORDER BY channel_id LIMIT 30",
            (ctx.guild.id,),
        )
        lines = []
        for row in rows:
            mode, content = self._sticky_decode(row["content"])
            channel = ctx.guild.get_channel(int(row["channel_id"]))
            name = channel.mention if channel else f"Salon {row['channel_id']}"
            lines.append(f"{name} · {mode} · {content[:70]}")
        await ctx.send(
            "\n".join(lines) if lines else "Aucun sticky configuré.",
            ephemeral=bool(ctx.interaction), allowed_mentions=discord.AllowedMentions.none()
        )

    @sticky.command(name="remove", description="Retirer le message épinglé automatique d'un salon.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_remove(self, ctx: commands.Context, channel: discord.TextChannel):
        if not channel.permissions_for(ctx.author).manage_messages:
            return await ctx.send("Permission insuffisante dans ce salon.", ephemeral=bool(ctx.interaction))
        await self._sticky_delete(ctx.guild.id, channel)
        await ctx.send(
            f"Sticky supprimé dans {channel.mention}.", ephemeral=bool(ctx.interaction),
            allowed_mentions=discord.AllowedMentions.none()
        )

    async def _sticky_delete(self, guild_id: int, channel: discord.TextChannel) -> None:
        lock = self._sticky_locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            row = await self.bot.db.fetchone(
                "SELECT message_id FROM sentrix_sticky WHERE guild_id=? AND channel_id=?",
                (guild_id, channel.id),
            )
            await self.bot.db.execute(
                "DELETE FROM sentrix_sticky WHERE guild_id=? AND channel_id=?",
                (guild_id, channel.id),
            )
            self._no_sticky[int(channel.id)] = True
            if row and row["message_id"]:
                try:
                    await (await channel.fetch_message(int(row["message_id"]))).delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass

    @commands.command(name="sticky-set")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_set(self, ctx: commands.Context, channel: discord.TextChannel, *, message: str):
        """Compatibilité /sticky set et +sticky-set : texte:, embed: ou banner:."""
        raw = str(message or "").strip()
        mode = None
        for prefix, selected in (("banner:", "banner"), ("embed:", "embed"), ("text:", "text")):
            if raw.casefold().startswith(prefix):
                mode, raw = selected, raw[len(prefix):].strip()
                break
        # /sticky set #salon texte n'impose plus le mode texte par défaut :
        # l'utilisateur choisit en boutons, avec ou sans bandeau. En préfixe,
        # +sticky-set #salon texte reste direct (mode texte) : le mini setup
        # interactif s'ouvre avec +sticky.
        if mode is None and raw and ctx.interaction is None:
            mode = "text"
        if mode is None and raw:
            # L'ancien /sticky set ne doit pas exiger un préfixe text:/embed: :
            # le mini panneau permet de choisir explicitement le format.
            from .sticky_setup_ui import StickySetupView
            setup_view = StickySetupView(self, ctx.guild.id, ctx.author.id, default_channel=channel)
            setup_view.content = raw
            panel = panels.Panneau(
                titre="Sticky · format", kind="moderation", banniere=True,
                sous_titre="Choisissez les salons et le format avant la publication.",
                sections=[panels.Section("Texte", texte=raw[:350])],
            )
            return await panels.envoyer(
                ctx, panels.avec_composants(panel, setup_view),
                ephemere=bool(ctx.interaction),
            )
        if not raw or len(raw) > 1700:
            return await ctx.send("Indiquez un message de 1 à 1700 caractères.")
        if not channel.permissions_for(ctx.author).manage_messages:
            return await ctx.send("Permission Gérer les messages requise dans ce salon.")
        try:
            await self._sticky_store(ctx.guild.id, channel, raw, mode)
        except (discord.HTTPException, ValueError, OSError):
            logger.exception("Impossible de configurer le sticky dans %s", channel.id)
            return await ctx.send("Impossible de publier le sticky dans ce salon.")
        await ctx.send(
            f"Sticky configuré dans {channel.mention} ({mode}). "
            "Pour le choix interactif : +sticky.",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="sticky-every")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_every(self, ctx: commands.Context, channel: discord.TextChannel, every: int):
        every = max(1, min(50, int(every)))
        row = await self.bot.db.fetchone("SELECT channel_id FROM sentrix_sticky WHERE channel_id=?", (channel.id,))
        if not row:
            return await ctx.send("Aucun sticky configuré dans ce salon.")
        await self.bot.db.execute(
            "UPDATE sentrix_sticky SET every_messages=?,counter=0 WHERE channel_id=?",
            (every, channel.id),
        )
        await ctx.send(f"Le sticky de {channel.mention} est republié tous les {every} message(s).", allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="sticky-off", description="Retirer le message épinglé automatique de ce salon.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def sticky_off(self, ctx: commands.Context, channel: discord.TextChannel):
        row = await self.bot.db.fetchone("SELECT message_id FROM sentrix_sticky WHERE channel_id=?", (channel.id,))
        if row and row["message_id"]:
            try:
                previous = await channel.fetch_message(int(row["message_id"]))
                await previous.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
        await self.bot.db.execute("DELETE FROM sentrix_sticky WHERE channel_id=?", (channel.id,))
        self._no_sticky[int(channel.id)] = True
        await ctx.send(f"Sticky désactivé dans {channel.mention}.", allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        # Cache NEGATIF : un sticky n'existe que dans quelques salons. Sans ce cache,
        # CHAQUE message de CHAQUE salon interrogeait la table. Seul le cas « aucun
        # sticky ici » est cache ; des qu'un sticky existe on relit a chaque fois, car
        # le compteur doit rester exact.
        channel_id = int(message.channel.id)
        if self._no_sticky.get(channel_id) is True:
            return
        lock = self._sticky_locks.setdefault(channel_id, asyncio.Lock())
        async with lock:
            row = await self.bot.db.fetchone(
                "SELECT content,message_id,every_messages,counter FROM sentrix_sticky WHERE channel_id=?",
                (channel_id,),
            )
            if not row:
                # Borne memoire : ce cache est indexe par SALON, pas par serveur. Sur un bot
                # present sur beaucoup de serveurs il grossirait sans limite.
                if len(self._no_sticky) > 20000:
                    self._no_sticky.clear()
                self._no_sticky[channel_id] = True
                return
            if row["message_id"] and int(row["message_id"]) == int(message.id):
                return

            counter = int(row["counter"]) + 1
            every = max(1, int(row["every_messages"]))
            if counter < every:
                await self.bot.db.execute(
                    "UPDATE sentrix_sticky SET counter=? WHERE channel_id=?",
                    (counter, message.channel.id),
                )
                return

        # 04/11/2026 : une rafale de messages (spam, conversation rapide) relisait,
        # supprimait et republiait le sticky À CHAQUE message — plus de 10 000
        # réponses 429 de Discord en production. La republication est maintenant
        # limitée : au plus une toutes les STICKY_REPOST_DELAY_SECONDS par salon.
        en_attente = self._sticky_pending.get(channel_id)
        if en_attente is not None and not en_attente.done():
            return
        self._sticky_pending[channel_id] = asyncio.create_task(
            self._sticky_repost_later(message.channel)
        )

    async def _sticky_repost_later(self, channel) -> None:
        channel_id = int(channel.id)
        try:
            await asyncio.sleep(STICKY_REPOST_DELAY_SECONDS)
            lock = self._sticky_locks.setdefault(channel_id, asyncio.Lock())
            async with lock:
                row = await self.bot.db.fetchone(
                    "SELECT content,message_id FROM sentrix_sticky WHERE channel_id=?",
                    (channel_id,),
                )
                if not row:
                    return
                if row["message_id"]:
                    try:
                        # Suppression directe : pas de lecture préalable du message.
                        await channel.get_partial_message(int(row["message_id"])).delete()
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass
                try:
                    mode, displayed = self._sticky_decode(row["content"])
                    sticky = await self._sticky_post(channel, displayed, mode)
                except (discord.Forbidden, discord.HTTPException, ValueError):
                    return
                await self.bot.db.execute(
                    "UPDATE sentrix_sticky SET message_id=?,counter=0 WHERE channel_id=?",
                    (sticky.id, channel_id),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Republication du sticky impossible channel=%s", channel_id)
        finally:
            if self._sticky_pending.get(channel_id) is asyncio.current_task():
                self._sticky_pending.pop(channel_id, None)

    # ------------------------------------------------------------------
    # SCHEDULED ANNOUNCEMENTS
    # ------------------------------------------------------------------

    @commands.command(name="schedule-send", help="Programmer un message : +schedule-send 2h #salon texte.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def schedule_send(self, ctx: commands.Context, delay: str, channel: discord.TextChannel, *, message: str):
        seconds = _parse_delay(delay)
        if seconds is None:
            return await panels.envoyer(ctx, _reponse("Annonce programmée", 'Durée invalide. Exemples : 10m, 2h, 1d. Minimum 1 minute, maximum 30 jours.', kind="danger"))
        content = str(message).strip()
        if not content or len(content) > 1900:
            return await panels.envoyer(ctx, _reponse("Annonce programmée", 'Le message planifié doit contenir entre 1 et 1900 caractères.', kind="danger"))
        now_ts = int(time.time())
        due_at = now_ts + seconds
        await self.bot.db.execute(
            "INSERT INTO sentrix_scheduled_messages(guild_id,channel_id,author_id,due_at,content,created_at,status) VALUES(?,?,?,?,?,?,'pending')",
            (ctx.guild.id, channel.id, ctx.author.id, due_at, content, now_ts),
        )
        row = await self.bot.db.fetchone(
            "SELECT id FROM sentrix_scheduled_messages WHERE guild_id=? AND author_id=? AND created_at=? ORDER BY id DESC LIMIT 1",
            (ctx.guild.id, ctx.author.id, now_ts),
        )
        ident = int(row["id"]) if row else 0
        await panels.envoyer(ctx, _reponse("Annonce programmée", f'Annonce #{ident} programmée dans {channel.mention} dans {_human_delay(seconds)}.', kind="success"))

    @commands.command(name="schedule-list", help="Lister les messages programmés.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def schedule_list(self, ctx: commands.Context):
        rows = await self.bot.db.fetchall(
            "SELECT id,channel_id,due_at,content FROM sentrix_scheduled_messages WHERE guild_id=? AND status='pending' ORDER BY due_at ASC LIMIT 15",
            (ctx.guild.id,),
        )
        if not rows:
            return await panels.envoyer(ctx, _reponse("Annonces programmées", 'Aucune annonce programmée.', kind="warning"))
        now_ts = int(time.time())
        lines = []
        for row in rows:
            channel = ctx.guild.get_channel(int(row["channel_id"]))
            destination = channel.mention if isinstance(channel, discord.TextChannel) else f"salon {row['channel_id']}"
            preview = str(row["content"]).replace("\n", " ")[:70]
            lines.append(f"#{row['id']} • {destination} • dans {_human_delay(int(row['due_at']) - now_ts)} • {preview}")
        await panels.envoyer(ctx, _reponse("Annonces programmées", 'Annonces programmées :\n' + '\n'.join(lines), kind="brand"))

    @commands.command(name="schedule-cancel", help="Annuler un message programmé.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def schedule_cancel(self, ctx: commands.Context, ident: int):
        row = await self.bot.db.fetchone(
            "SELECT id FROM sentrix_scheduled_messages WHERE id=? AND guild_id=? AND status='pending'",
            (ident, ctx.guild.id),
        )
        if not row:
            return await panels.envoyer(ctx, _reponse("Annonce programmée", 'Annonce programmée introuvable.', kind="warning"))
        await self.bot.db.execute(
            "DELETE FROM sentrix_scheduled_messages WHERE id=? AND guild_id=?",
            (ident, ctx.guild.id),
        )
        await panels.envoyer(ctx, _reponse("Annonce programmée", f'Annonce #{ident} annulée.', kind="success"))

    @tasks.loop(seconds=15)
    async def scheduled_worker(self):
        now_ts = int(time.time())
        rows = await self.bot.db.fetchall(
            "SELECT id,guild_id,channel_id,author_id,content FROM sentrix_scheduled_messages WHERE status='pending' AND due_at<=? ORDER BY due_at ASC LIMIT 25",
            (now_ts,),
        )
        for row in rows:
            ident = int(row["id"])
            await self.bot.db.execute(
                "UPDATE sentrix_scheduled_messages SET status='sending' WHERE id=? AND status='pending'",
                (ident,),
            )
            check = await self.bot.db.fetchone(
                "SELECT status FROM sentrix_scheduled_messages WHERE id=?",
                (ident,),
            )
            if not check or check["status"] != "sending":
                continue
            channel = self.bot.get_channel(int(row["channel_id"]))
            if not isinstance(channel, discord.TextChannel):
                await self.bot.db.execute(
                    "UPDATE sentrix_scheduled_messages SET status='failed' WHERE id=?",
                    (ident,),
                )
                continue
            try:
                await channel.send(
                    str(row["content"]),
                    allowed_mentions=_mentions_for_author(channel, int(row["author_id"])),
                )
            except (discord.Forbidden, discord.HTTPException):
                await self.bot.db.execute(
                    "UPDATE sentrix_scheduled_messages SET status='failed' WHERE id=?",
                    (ident,),
                )
                continue
            await self.bot.db.execute("DELETE FROM sentrix_scheduled_messages WHERE id=?", (ident,))

        # Reprend le worker existant (leader HA) pour les messages récurrents.
        try:
            from cogs.recurring_messages import process_due
            await process_due(self.bot)
        except Exception:
            logger.exception("Annonces récurrentes indisponibles.")

    @scheduled_worker.before_loop
    async def before_scheduled_worker(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # SERVER HEALTH
    # ------------------------------------------------------------------

    @commands.command(
        name="server-health",
        aliases=["serverhealth"],
        description="Afficher l'état de santé du serveur (salons, rôles, permissions).",
    )
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def server_health(self, ctx: commands.Context):
        guild = ctx.guild
        me = guild.me
        if me is None:
            return await panels.envoyer(ctx, _reponse("Diagnostic du serveur", 'Impossible de lire les permissions de SentriX sur ce serveur.', kind="danger"))

        permission_checks = {
            "Gérer les salons": me.guild_permissions.manage_channels,
            "Gérer les rôles": me.guild_permissions.manage_roles,
            "Gérer les messages": me.guild_permissions.manage_messages,
            "Modérer les membres": me.guild_permissions.moderate_members,
            "Bannir": me.guild_permissions.ban_members,
            "Expulser": me.guild_permissions.kick_members,
            "Voir l'audit log": me.guild_permissions.view_audit_log,
            "Déplacer en vocal": me.guild_permissions.move_members,
        }
        passed = sum(1 for value in permission_checks.values() if value)
        total = len(permission_checks)
        score = round((passed / total) * 100)

        starboard = await self.bot.db.fetchone(
            "SELECT channel_id FROM sentrix_starboard_config WHERE guild_id=?",
            (guild.id,),
        )
        voicehub = await self.bot.db.fetchone(
            "SELECT lobby_channel_id FROM sentrix_voicehub_config WHERE guild_id=?",
            (guild.id,),
        )
        sticky_count_row = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS n FROM sentrix_sticky WHERE guild_id=?",
            (guild.id,),
        )
        scheduled_count_row = await self.bot.db.fetchone(
            "SELECT COUNT(*) AS n FROM sentrix_scheduled_messages WHERE guild_id=? AND status='pending'",
            (guild.id,),
        )

        missing = [name for name, enabled in permission_checks.items() if not enabled]
        security = str(getattr(guild.verification_level, "name", guild.verification_level)).replace("_", " ")
        sticky_count = int(sticky_count_row["n"] if sticky_count_row else 0)
        scheduled_count = int(scheduled_count_row["n"] if scheduled_count_row else 0)

        # Le diagnostic tenait en huit lignes de meme poids. Ce qui MANQUE passe
        # devant, et la couleur suit le score plutot que d'etre fixe.
        intention = "success" if not missing else "warning" if score >= 60 else "danger"
        sections = []
        if missing:
            sections.append(
                panels.Section(
                    f"Permissions manquantes ({len(missing)})",
                    [
                        panels.Ligne("SentriX ne peut pas", " · ".join(missing[:6]),
                                     indice="Paramètres du serveur › Rôles › SentriX.")
                    ],
                )
            )
        sections.append(
            panels.Section(
                "Santé",
                [
                    panels.Ligne("Score", f"**{score} %**"),
                    panels.Ligne("Permissions", f"{passed} sur {total}"),
                    panels.Ligne("Vérification Discord", security),
                ],
                aligne=True,
            )
        )
        sections.append(
            panels.Section(
                "Fonctionnalités SentriX Plus",
                [
                    panels.Ligne("Starboard", "actif" if starboard else "non configuré"),
                    panels.Ligne("VoiceHub", "actif" if voicehub else "non configuré"),
                    panels.Ligne("Messages sticky", str(sticky_count)),
                    panels.Ligne("Annonces programmées", str(scheduled_count)),
                ],
                aligne=True,
            )
        )
        await panels.envoyer(
            ctx,
            panels.Panneau(
                titre="SentriX — Diagnostic du serveur",
                sous_titre=f"**{score} %** des permissions essentielles sont accordées sur {guild.name}.",
                kind=intention,
                sections=sections,
                pied="SentriX • Plus",
            ),
        )

    @commands.command(name="sentrix-plus", aliases=["plus-features", "newfeatures"])
    @commands.guild_only()
    async def sentrix_plus(self, ctx: commands.Context):
        await panels.envoyer(
            ctx,
            panels.Panneau(
                titre="SentriX — Plus",
                sous_titre="Les fonctionnalités ajoutées par SentriX Plus sur ce serveur.",
                kind="brand",
                sections=[
                    panels.Section(
                        "Mise en avant",
                        [panels.Ligne("`+starboard-setup #salon 3`",
                                      "Épingle automatiquement les messages les plus réagis")],
                    ),
                    panels.Section(
                        "Vocaux temporaires",
                        [
                            panels.Ligne("`+voicehub-setup`", "Crée le salon d'accueil"),
                            panels.Ligne("Puis", "`+voice-name` · `+voice-limit` · `+voice-lock`"),
                        ],
                    ),
                    panels.Section(
                        "Messages",
                        [
                            panels.Ligne("`+sticky-set #salon <texte>`", "Garde un message en bas du salon"),
                            panels.Ligne("`+schedule-send 2h #salon <texte>`", "Publie plus tard"),
                        ],
                    ),
                    panels.Section(
                        "Vérifier",
                        [panels.Ligne("`+server-health`", "Diagnostic des permissions et des modules")],
                    ),
                ],
                pied="SentriX • Plus",
            ),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(SentriXPlus(bot))

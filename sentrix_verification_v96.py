"""SentriX V96 — configuration guidée du règlement + CAPTCHA de vérification.

Ce module complète le cog historique ``cogs.verification`` sans recopier son moteur
CAPTCHA. Il remplace les anciennes entrées +verify-panel / +verify-setup par un seul
assistant de configuration : salon, rôle, texte du règlement, image facultative,
aperçu, diagnostic, permissions automatiques facultatives puis publication.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata

import discord
from discord.ext import commands
from utils.verification_access_intelligence import (
    is_voice_channel, newcomer_access, opening_roles, plan_access,
)

logger = logging.getLogger("bot.verification-v96")
# Délai avant d'adapter un salon tout juste créé (synchro de catégorie,
# dérogations posées par l'admin dans la foulée).
_CREATION_SETTLE_SECONDS = 4.0
# 04/12/2026 : une lecture de l'Onboarding par salon créé saturait Discord
# pendant un raid (429, 12 s d'attente, plus de 1 300 refus) et retardait
# les bans. L'Onboarding change rarement : 5 min de cache par serveur.
_ONBOARDING_TTL = 300.0

_SETUP_TIMEOUT = 10 * 60
_DEFAULT_TITLE = "Règlement & vérification"
_DEFAULT_RULES = (
    "Bienvenue sur le serveur.\n\n"
    "Merci de lire attentivement le règlement avant de continuer. "
    "En cliquant sur le bouton ci-dessous, vous certifiez avoir lu et accepté les règles. "
    "Un CAPTCHA vous sera ensuite demandé avant l'attribution du rôle vérifié."
)
_IMAGE_RE = re.compile(r"^https?://[^\s]+$", re.I)
_SENSITIVE_CHANNEL_WORDS = frozenset(
    {
        "admin",
        "admins",
        "administration",
        "audit",
        "audits",
        "direction",
        "fondateur",
        "fondateurs",
        "log",
        "logs",
        "moderation",
        "modo",
        "modos",
        "owner",
        "owners",
        "prive",
        "private",
        "staff",
        "team",
        "transcript",
        "transcripts",
    }
)


def _normalized_words(value: str) -> set[str]:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return set(re.findall(r"[a-z0-9]+", text))


def _sensitive_surface(channel: discord.abc.GuildChannel) -> bool:
    """Protège les espaces staff/logs/admin même s'ils ont été rendus publics par erreur."""
    return bool(_normalized_words(getattr(channel, "name", "")) & _SENSITIVE_CHANNEL_WORDS)


def _clone_overwrite(overwrite: discord.PermissionOverwrite) -> discord.PermissionOverwrite:
    allow, deny = overwrite.pair()
    return discord.PermissionOverwrite.from_pair(allow, deny)


def _row_value(row, key: str, default=None):
    if row is None:
        return default
    try:
        keys = row.keys()
    except Exception:
        keys = ()
    try:
        return row[key] if key in keys else default
    except Exception:
        return default


class VerificationRulesModal(discord.ui.Modal, title="Configurer le règlement"):
    panel_title = discord.ui.TextInput(
        label="Titre de l'embed",
        max_length=100,
        required=True,
        default=_DEFAULT_TITLE,
    )
    rules = discord.ui.TextInput(
        label="Règlement / message",
        style=discord.TextStyle.paragraph,
        max_length=4000,
        required=True,
        default=_DEFAULT_RULES,
    )
    image_url = discord.ui.TextInput(
        label="Image (URL) — facultatif",
        placeholder="https://.../image.png",
        max_length=500,
        required=False,
    )

    def __init__(self, view: "VerificationSetupView") -> None:
        super().__init__()
        self.setup_view = view
        self.panel_title.default = view.panel_title
        self.rules.default = view.rules_text
        self.image_url.default = view.image_url or ""

    async def on_submit(self, interaction: discord.Interaction) -> None:
        image = str(self.image_url.value or "").strip()
        if image and not _IMAGE_RE.fullmatch(image):
            return await interaction.response.send_message(
                "L'image doit être une URL `http://` ou `https://` valide, ou être laissée vide.",
                ephemeral=True,
            )

        self.setup_view.panel_title = str(self.panel_title.value).strip()[:100] or _DEFAULT_TITLE
        self.setup_view.rules_text = str(self.rules.value).strip()[:4000] or _DEFAULT_RULES
        self.setup_view.image_url = image or None
        self.setup_view._sync_controls()
        await interaction.response.edit_message(
            embed=self.setup_view.configuration_embed(),
            view=self.setup_view,
        )


class VerificationChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, setup_view: "VerificationSetupView") -> None:
        self.setup_view = setup_view
        super().__init__(
            placeholder="1. Choisir le salon du règlement / CAPTCHA",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        channel = self.values[0]
        self.setup_view.channel_id = int(channel.id)
        self.setup_view._sync_controls()
        await interaction.response.edit_message(
            embed=self.setup_view.configuration_embed(),
            view=self.setup_view,
        )


class VerificationRoleSelect(discord.ui.RoleSelect):
    def __init__(self, setup_view: "VerificationSetupView") -> None:
        self.setup_view = setup_view
        super().__init__(
            placeholder="2. Choisir le rôle donné après vérification",
            min_values=1,
            max_values=1,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        role = self.values[0]
        self.setup_view.role_id = int(role.id)
        self.setup_view._sync_controls()
        await interaction.response.edit_message(
            embed=self.setup_view.configuration_embed(),
            view=self.setup_view,
        )


class VerificationSetupView(discord.ui.View):
    def __init__(
        self,
        cog: "VerificationConfigV96",
        guild_id: int,
        author_id: int,
        *,
        channel_id: int | None = None,
        role_id: int | None = None,
        panel_title: str = _DEFAULT_TITLE,
        rules_text: str = _DEFAULT_RULES,
        image_url: str | None = None,
        auto_access: bool = False,
        has_existing_panel: bool = False,
    ) -> None:
        super().__init__(timeout=_SETUP_TIMEOUT)
        self.cog = cog
        self.bot = cog.bot
        self.guild_id = int(guild_id)
        self.author_id = int(author_id)
        self.channel_id = int(channel_id) if channel_id else None
        self.role_id = int(role_id) if role_id else None
        self.panel_title = str(panel_title or _DEFAULT_TITLE)[:100]
        self.rules_text = str(rules_text or _DEFAULT_RULES)[:4000]
        self.image_url = str(image_url).strip() if image_url else None
        self.auto_access = bool(auto_access)
        self.has_existing_panel = bool(has_existing_panel)
        self._publishing = False

        self.add_item(VerificationChannelSelect(self))
        self.add_item(VerificationRoleSelect(self))
        self._sync_controls()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Seule la personne qui a lancé cette configuration peut la modifier.",
                ephemeral=True,
            )
            return False
        return True

    def _guild(self) -> discord.Guild | None:
        return self.bot.get_guild(self.guild_id)

    def _resolved(self) -> tuple[discord.Guild | None, discord.TextChannel | None, discord.Role | None]:
        guild = self._guild()
        channel = guild.get_channel(self.channel_id) if guild and self.channel_id else None
        role = guild.get_role(self.role_id) if guild and self.role_id else None
        return (
            guild,
            channel if isinstance(channel, discord.TextChannel) else None,
            role if isinstance(role, discord.Role) else None,
        )

    def _ready(self) -> bool:
        _guild, channel, role = self._resolved()
        return channel is not None and role is not None and bool(self.rules_text.strip())

    def _sync_controls(self) -> None:
        access = getattr(self, "toggle_auto_access", None)
        if access is not None:
            access.label = "4. Accès salons : OUI" if self.auto_access else "4. Accès salons : NON"
            access.style = (
                discord.ButtonStyle.success if self.auto_access else discord.ButtonStyle.secondary
            )

        publish = getattr(self, "publish", None)
        if publish is not None:
            publish.disabled = (not self._ready()) or self._publishing
            if self._publishing:
                publish.label = "Publication..."
            elif self.has_existing_panel:
                publish.label = "Mettre à jour"
            else:
                publish.label = "Publier"

    def configuration_embed(self) -> discord.Embed:
        _guild, channel, role = self._resolved()
        ready = channel is not None and role is not None and bool(self.rules_text.strip())

        embed = discord.Embed(
            title="SentriX — Configuration de la vérification",
            description=(
                "Configurez le panneau dans l'ordre. Rien n'est publié avant le bouton **Publier**.\n\n"
                "Après le clic sur **● Je certifie avoir lu les règles**, le membre reçoit le CAPTCHA. "
                "Le rôle choisi est attribué uniquement après réussite du CAPTCHA."
            ),
            colour=discord.Colour.blurple(),
        )
        embed.add_field(
            name="1 • Salon",
            value=channel.mention if channel else "Non choisi",
            inline=False,
        )
        embed.add_field(
            name="2 • Rôle après vérification",
            value=role.mention if role else "Non choisi",
            inline=False,
        )
        embed.add_field(
            name="3 • Règlement",
            value=(self.rules_text[:700] + ("…" if len(self.rules_text) > 700 else "")),
            inline=False,
        )
        if self.image_url:
            embed.add_field(
                name="Image facultative",
                value=self.image_url,
                inline=False,
            )
        embed.add_field(
            name="4 • Accès automatiques aux salons",
            value=(
                "**ACTIVÉ** — SentriX cachera les espaces publics aux membres non vérifiés, "
                "les ouvrira au rôle choisi et laissera le salon de vérification visible. "
                "Les espaces déjà privés et les salons/catégories staff, admin, modération, logs et audits restent intacts."
                if self.auto_access
                else (
                    "**DÉSACTIVÉ** — aucune nouvelle permission ne sera modifiée. "
                    "Les permissions configurées lors d'une ancienne publication ne sont pas restaurées automatiquement."
                )
            ),
            inline=False,
        )
        embed.add_field(
            name="État",
            value=(
                "**PRÊT À PUBLIER** — le diagnostic complet sera refait juste avant la publication."
                if ready
                else "**À COMPLÉTER** — choisissez au minimum le salon et le rôle."
            ),
            inline=False,
        )
        embed.set_footer(text="SentriX • Vérification • CAPTCHA activé")
        return embed

    def final_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title=self.panel_title,
            description=self.rules_text,
            colour=discord.Colour.blurple(),
        )
        if self.image_url:
            embed.set_image(url=self.image_url)
        embed.set_footer(text="SentriX • Vérification sécurisée")
        return embed

    @discord.ui.button(label="3. Modifier le règlement", style=discord.ButtonStyle.secondary, row=2)
    async def edit_rules(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if self._publishing:
            return await interaction.response.send_message(
                "Une publication est déjà en cours.", ephemeral=True
            )
        await interaction.response.send_modal(VerificationRulesModal(self))

    @discord.ui.button(label="Aperçu", style=discord.ButtonStyle.primary, row=2)
    async def preview(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        from cogs.verification import VerifyView

        await interaction.response.send_message(
            content="**Aperçu exact du panneau qui sera publié :**",
            embed=self.final_embed(),
            view=VerifyView(),
            ephemeral=True,
        )

    @discord.ui.button(label="Diagnostic", style=discord.ButtonStyle.secondary, row=2)
    async def diagnostic(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        guild, channel, role = self._resolved()
        issues: list[str] = []
        if guild is None:
            issues.append("Serveur introuvable.")
        if channel is None:
            issues.append("Salon du règlement non choisi ou supprimé.")
        if role is None:
            issues.append("Rôle de vérification non choisi ou supprimé.")
        if guild is not None and channel is not None and role is not None:
            issues.extend(
                await self.cog._preflight(
                    guild,
                    channel=channel,
                    role=role,
                    auto_access=self.auto_access,
                )
            )

        embed = discord.Embed(
            title="Diagnostic de la vérification",
            colour=discord.Colour.green() if not issues else discord.Colour.orange(),
        )
        if issues:
            embed.description = "La configuration n'est pas encore prête."
            embed.add_field(
                name="À corriger",
                value="\n".join(f"• {item}" for item in issues)[:1024],
                inline=False,
            )
        else:
            embed.description = "La configuration est prête à être publiée."
            embed.add_field(name="Salon", value=channel.mention, inline=True)
            embed.add_field(name="Rôle", value=role.mention, inline=True)
            embed.add_field(name="CAPTCHA", value="Activé", inline=True)
            embed.add_field(
                name="Accès salons",
                value="Automatiques" if self.auto_access else "Inchangés",
                inline=True,
            )
        embed.set_footer(text="SentriX • Diagnostic vérification")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Publier", style=discord.ButtonStyle.success, row=2)
    async def publish(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if self._publishing:
            return await interaction.response.send_message(
                "Une publication est déjà en cours. Patientez quelques secondes.",
                ephemeral=True,
            )

        guild, channel, role = self._resolved()
        if guild is None:
            return await interaction.response.send_message("Serveur introuvable.", ephemeral=True)
        if channel is None:
            return await interaction.response.send_message(
                "Choisissez d'abord le salon où publier le règlement.", ephemeral=True
            )
        if role is None:
            return await interaction.response.send_message(
                "Choisissez d'abord le rôle à donner après la vérification.", ephemeral=True
            )

        issues = await self.cog._preflight(
            guild,
            channel=channel,
            role=role,
            auto_access=self.auto_access,
        )
        if issues:
            embed = discord.Embed(
                title="Publication impossible",
                description="Corrigez ces points puis réessayez.",
                colour=discord.Colour.orange(),
            )
            embed.add_field(
                name="Diagnostic",
                value="\n".join(f"• {item}" for item in issues)[:1024],
                inline=False,
            )
            embed.set_footer(text="SentriX • Vérification")
            return await interaction.response.send_message(embed=embed, ephemeral=True)

        self._publishing = True
        self._sync_controls()
        await interaction.response.defer(ephemeral=True, thinking=True)

        from cogs.verification import VerifyView

        old_message_to_delete: discord.Message | None = None
        try:
            await self.cog._ensure_table()
            await self.cog._ensure_auto_access_column()

            await self.bot.db.set_guild_config(guild.id, "verify_role", role.id)
            await self.bot.db.set_guild_config(guild.id, "verification_role", role.id)
            await self.bot.db.set_guild_config(guild.id, "verification_channel", channel.id)
            await self.bot.db.set_guild_config(guild.id, "verify_captcha_enabled", 1)
            await self.bot.db.set_guild_config(
                guild.id, "verification_auto_access", int(self.auto_access)
            )

            existing = await self.bot.db.fetchone(
                "SELECT channel_id, message_id FROM verification_panels_v96 WHERE guild_id = ?",
                (guild.id,),
            )
            sent: discord.Message | None = None
            if existing:
                old_channel = guild.get_channel(int(existing["channel_id"]))
                if isinstance(old_channel, discord.TextChannel):
                    try:
                        old_message = await old_channel.fetch_message(int(existing["message_id"]))
                        if old_channel.id == channel.id:
                            await old_message.edit(embed=self.final_embed(), view=VerifyView())
                            sent = old_message
                        else:
                            old_message_to_delete = old_message
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass

            if sent is None:
                sent = await channel.send(embed=self.final_embed(), view=VerifyView())

            await self.bot.db.execute(
                "INSERT INTO verification_panels_v96(guild_id,channel_id,message_id,role_id,title,rules_text,image_url,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id, message_id=excluded.message_id, "
                "role_id=excluded.role_id, title=excluded.title, rules_text=excluded.rules_text, "
                "image_url=excluded.image_url, updated_at=excluded.updated_at",
                (
                    guild.id,
                    channel.id,
                    sent.id,
                    role.id,
                    self.panel_title,
                    self.rules_text,
                    self.image_url,
                    int(time.time()),
                ),
            )

            access_text = "Désactivés — permissions Discord inchangées."
            changed = 0
            protected = 0
            if self.auto_access:
                changed, protected = await self.cog._apply_auto_access(
                    guild,
                    verification_channel=channel,
                    verified_role=role,
                    actor=interaction.user,
                )
                access_text = (
                    f"Activés — {changed} espace(s) public(s) configuré(s), "
                    f"{protected} espace(s) privé(s)/sensible(s) conservé(s)."
                )

            if old_message_to_delete is not None:
                try:
                    await old_message_to_delete.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    logger.warning(
                        "Ancien panneau de vérification impossible à supprimer guild=%s message=%s",
                        guild.id,
                        getattr(old_message_to_delete, "id", None),
                    )

            self.has_existing_panel = True

            success = discord.Embed(
                title="Vérification publiée",
                description="Le système de vérification est actif et prêt à être utilisé.",
                colour=discord.Colour.green(),
            )
            success.add_field(name="Salon", value=channel.mention, inline=True)
            success.add_field(name="Rôle attribué", value=role.mention, inline=True)
            success.add_field(name="CAPTCHA", value="Activé", inline=True)
            success.add_field(name="Accès salons", value=access_text, inline=False)
            success.add_field(
                name="Panneau",
                value=f"[Ouvrir le panneau]({sent.jump_url})",
                inline=False,
            )
            success.set_footer(text="SentriX • Vérification sécurisée")
            await interaction.followup.send(embed=success, ephemeral=True)

        except Exception as exc:
            logger.exception(
                "Publication vérification échouée guild=%s channel=%s role=%s auto_access=%s",
                guild.id,
                channel.id,
                role.id,
                self.auto_access,
            )
            failure = discord.Embed(
                title="Publication interrompue",
                description=(
                    "SentriX n'a pas pu terminer la publication. "
                    "La cause a été enregistrée dans les logs pour éviter un échec silencieux."
                ),
                colour=discord.Colour.red(),
            )
            failure.add_field(
                name="Détail technique",
                value=f"`{type(exc).__name__}: {str(exc)[:700]}`",
                inline=False,
            )
            failure.set_footer(text="SentriX • Vérification")
            await interaction.followup.send(embed=failure, ephemeral=True)
        finally:
            self._publishing = False
            self._sync_controls()

    @discord.ui.button(label="4. Accès salons : NON", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_auto_access(
        self, interaction: discord.Interaction, _button: discord.ui.Button
    ) -> None:
        if self._publishing:
            return await interaction.response.send_message(
                "Une publication est déjà en cours.", ephemeral=True
            )
        self.auto_access = not self.auto_access
        self._sync_controls()
        await interaction.response.edit_message(
            embed=self.configuration_embed(),
            view=self,
        )


class VerificationConfigV96(commands.Cog, name="VerificationConfigV96"):
    # sitecustomize.py remplaçait _apply_auto_access par une version qui ouvre
    # au rôle Vérifié TOUT salon public, sans Onboarding ni rôles d'arrivée.
    # Ce marqueur l'en empêche : le moteur ci-dessous est la seule source.
    _sentrix_per_channel_access_fix = True

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        await self._ensure_table()
        from cogs.verification import VerifyView

        if not getattr(self.bot, "_sentrix_verify_view_registered_v96", False):
            self.bot.add_view(VerifyView())
            self.bot._sentrix_verify_view_registered_v96 = True

    async def _ensure_auto_access_column(self) -> None:
        """Répare le schéma guild_config après restauration d'un ancien snapshot HA."""
        columns = await self.bot.db.fetchall("PRAGMA table_info(guild_config)")
        if any(str(row[1]) == "verification_auto_access" for row in columns):
            return
        try:
            await self.bot.db.execute(
                "ALTER TABLE guild_config ADD COLUMN verification_auto_access INTEGER NOT NULL DEFAULT 0"
            )
        except Exception:
            columns = await self.bot.db.fetchall("PRAGMA table_info(guild_config)")
            if not any(str(row[1]) == "verification_auto_access" for row in columns):
                raise
        cache = getattr(self.bot.db, "_guild_config_cache", None)
        if isinstance(cache, dict):
            cache.clear()
        logger.info("Schéma vérification confirmé : verification_auto_access disponible.")

    async def _ensure_table(self) -> None:
        await self.bot.db.execute(
            """
            CREATE TABLE IF NOT EXISTS verification_panels_v96 (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                rules_text TEXT NOT NULL,
                image_url TEXT,
                updated_at INTEGER NOT NULL
            )
            """
        )
        await self._ensure_auto_access_column()

    async def _preflight(
        self,
        guild: discord.Guild,
        *,
        channel: discord.TextChannel,
        role: discord.Role,
        auto_access: bool,
    ) -> list[str]:
        """Valide toute la chaîne avant une publication pour éviter les états partiels."""
        from cogs.verification import role_grant_problem

        issues: list[str] = []
        problem = role_grant_problem(guild, role)
        if problem:
            issues.append(problem)
        # Un rôle final qui donne des droits staff serait un risque majeur :
        # tous les membres vérifiés le recevraient.
        perms = getattr(role, "permissions", None)
        if perms is not None and any(
            getattr(perms, name, False) for name in (
                "administrator", "manage_guild", "manage_channels",
                "manage_roles", "ban_members", "kick_members",
            )
        ):
            issues.append(
                "Le rôle Vérifié possède des permissions staff/administrateur. "
                "Choisissez un rôle membre sans permissions de modération."
            )

        me = guild.me
        if me is None:
            issues.append("SentriX n'est pas disponible dans le cache de ce serveur.")
            return issues

        channel_permissions = channel.permissions_for(me)
        required_channel_permissions = (
            ("view_channel", "Voir le salon"),
            ("send_messages", "Envoyer des messages"),
            ("embed_links", "Intégrer des liens"),
        )
        missing = [
            label
            for attr, label in required_channel_permissions
            if not bool(getattr(channel_permissions, attr, False))
        ]
        if missing:
            issues.append(
                "Permissions manquantes dans le salon : " + ", ".join(f"**{item}**" for item in missing) + "."
            )

        if auto_access:
            guild_permissions = me.guild_permissions
            missing_auto = []
            if not guild_permissions.manage_channels:
                missing_auto.append("Gérer les salons")
            if not guild_permissions.manage_roles:
                missing_auto.append("Gérer les rôles")
            if missing_auto:
                issues.append(
                    "Accès automatiques impossibles sans "
                    + " et ".join(f"**{item}**" for item in missing_auto)
                    + "."
                )

        return issues

    async def _load_setup_state(self, guild: discord.Guild) -> dict:
        """Recharge la configuration existante afin que +verification serve aussi d'éditeur."""
        await self._ensure_table()
        conf = await self.bot.db.get_guild_config(guild.id)
        panel = await self.bot.db.fetchone(
            "SELECT * FROM verification_panels_v96 WHERE guild_id = ?",
            (guild.id,),
        )

        channel_id = _row_value(conf, "verification_channel") or _row_value(panel, "channel_id")
        role_id = (
            _row_value(conf, "verify_role")
            or _row_value(conf, "verification_role")
            or _row_value(panel, "role_id")
        )
        auto_raw = _row_value(conf, "verification_auto_access", 0)
        try:
            auto_access = bool(int(auto_raw or 0))
        except (TypeError, ValueError):
            auto_access = bool(auto_raw)

        return {
            "channel_id": int(channel_id) if channel_id else None,
            "role_id": int(role_id) if role_id else None,
            "panel_title": _row_value(panel, "title", _DEFAULT_TITLE) or _DEFAULT_TITLE,
            "rules_text": _row_value(panel, "rules_text", _DEFAULT_RULES) or _DEFAULT_RULES,
            "image_url": _row_value(panel, "image_url"),
            "auto_access": auto_access,
            "has_existing_panel": panel is not None,
        }

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        """Un salon créé après le verrouillage suit les mêmes règles, tout seul.

        Seulement si un admin a confirmé le verrouillage (verification_auto_access)
        et que le règlement est publié. Salon membre visible des arrivants :
        verrouillé ; staff/logs visibles : masqués aux arrivants ; ticket,
        salon privé ou portail : rien. Les salons MODIFIÉS ne sont jamais
        repris : SentriX ne se bat pas contre un réglage volontaire.
        """
        guild = getattr(channel, "guild", None)
        if guild is None:
            return
        try:
            conf = await self.bot.db.get_guild_config(guild.id)
            if not int(_row_value(conf, "verification_auto_access", 0) or 0):
                return
            from cogs.verify_setup_interactive_v78 import published_rules_state

            state = await published_rules_state(self.bot, guild)
            if state is None:
                return
            # Laisser Discord poser la synchronisation de catégorie et l'admin
            # régler ses dérogations de création avant de décider.
            await asyncio.sleep(_CREATION_SETTLE_SECONDS)
            channel = guild.get_channel(channel.id)
            rules = guild.get_channel(state["channel_id"])
            role = guild.get_role(state["role_id"])
            if channel is None or rules is None or role is None or channel.id == rules.id:
                return
            changed, _protected = await self._apply_auto_access(
                guild, verification_channel=rules, verified_role=role,
                actor=guild.me, only_ids=(channel.id,),
            )
            if changed or getattr(self, "last_secured_count", 0):
                logger.info(
                    "Nouveau salon adapté au verrouillage guild=%s salon=%s (%s)",
                    guild.id, channel.id, getattr(channel, "name", "?"),
                )
        except (ValueError, RuntimeError) as exc:
            logger.warning(
                "Nouveau salon non adapté guild=%s salon=%s : %s",
                guild.id, getattr(channel, "id", "?"), exc,
            )
        except Exception:
            logger.exception("Adaptation d'un nouveau salon impossible guild=%s", guild.id)

    async def _release_onboarding(self, guild: discord.Guild, reason: str) -> dict:
        """Sauvegarde puis désactive l'Onboarding Discord.

        Tant qu'un salon figure dans l'Onboarding, Discord refuse de le
        masquer à @everyone (350003) ; et un Onboarding actif exige au moins
        7 salons par défaut. Le libérer passe donc par sa désactivation. La
        sauvegarde (questions comprises) est écrite AVANT toute modification.
        """
        import json

        self.__dict__.setdefault("_onboarding_cache", {}).pop(getattr(guild, "id", None), None)
        onboarding = await guild.onboarding()

        def prompt_payload(prompt) -> dict:
            # to_dict() de discord.py exige l'id de la question et omet celui
            # des options, que from_dict() exige : on les remet pour que la
            # sauvegarde en base reste restaurable.
            data = prompt.to_dict(id=int(prompt.id))
            for option_data, option in zip(data.get("options", ()), prompt.options):
                option_data["id"] = int(getattr(option, "id", 0) or 0)
            return data

        backup = {
            "enabled": bool(onboarding.enabled),
            "mode": int(getattr(onboarding.mode, "value", 0) or 0),
            "default_channel_ids": [int(i) for i in onboarding.default_channel_ids],
            "prompts": [prompt_payload(prompt) for prompt in onboarding.prompts],
        }
        await self.bot.db.execute(
            "CREATE TABLE IF NOT EXISTS verification_onboarding_backup ("
            "guild_id INTEGER NOT NULL, payload TEXT NOT NULL, created_at INTEGER NOT NULL)"
        )
        await self.bot.db.execute(
            "INSERT INTO verification_onboarding_backup (guild_id, payload, created_at) VALUES (?,?,?)",
            (guild.id, json.dumps(backup), int(__import__("time").time())),
        )
        # Restauration immédiate (échec d'écriture) : les objets d'origine,
        # sans repasser par le JSON.
        backup["_prompt_objects"] = list(onboarding.prompts)
        try:
            self.__dict__.setdefault("_onboarding_cache", {}).pop(getattr(guild, "id", None), None)
            await guild.edit_onboarding(
                enabled=False, default_channels=[], prompts=[],
                reason=f"{reason} — Onboarding libéré pour verrouiller ses salons",
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            raise ValueError(
                "Discord a refusé de libérer l'Onboarding. Aucune permission n'a été "
                "modifiée ; désactivez-le dans Paramètres du serveur → Onboarding."
            ) from exc
        logger.warning(
            "Onboarding libéré guild=%s : %s salon(s) par défaut, %s question(s) sauvegardés",
            guild.id, len(backup["default_channel_ids"]), len(backup["prompts"]),
        )
        return backup

    async def _restore_onboarding(self, guild: discord.Guild, backup: dict) -> None:
        """Remet l'Onboarding tel qu'il était (après un échec d'écriture)."""
        try:
            from discord.onboarding import OnboardingMode, OnboardingPrompt

            prompts = backup.get("_prompt_objects")
            if prompts is None:
                prompts = [
                    OnboardingPrompt.from_dict(data=data, state=guild._state, guild=guild)
                    for data in backup.get("prompts", ())
                ]
            self.__dict__.setdefault("_onboarding_cache", {}).pop(getattr(guild, "id", None), None)
            await guild.edit_onboarding(
                prompts=prompts,
                default_channels=[discord.Object(id=i) for i in backup.get("default_channel_ids", ())],
                enabled=bool(backup.get("enabled")),
                mode=OnboardingMode(int(backup.get("mode", 0))),
                reason="SentriX vérification : Onboarding restauré après échec",
            )
        except Exception:
            logger.exception(
                "Restauration de l'Onboarding impossible guild=%s ; sauvegarde dans "
                "verification_onboarding_backup", guild.id,
            )

    async def _onboarding_protected_ids(self, guild: discord.Guild) -> set[int]:
        """Ne jamais masquer les salons du parcours d'accueil Discord.

        L'API Discord peut conserver des associations à l'Onboarding même
        après désactivation de la fonctionnalité (erreur 350003). Garder les
        ID de tous les choix, même lorsque `enabled` vaut False.
        """
        onboarding_method = getattr(guild, "onboarding", None)
        if not callable(onboarding_method):
            return set()
        cache = self.__dict__.setdefault("_onboarding_cache", {})
        cle = getattr(guild, "id", None)
        cached = cache.get(cle)
        try:
            if cached and time.monotonic() - cached[0] < _ONBOARDING_TTL:
                onboarding = cached[1]
            else:
                onboarding = await onboarding_method()
                cache[cle] = (time.monotonic(), onboarding)
        except discord.NotFound:
            return set()
        except (discord.Forbidden, discord.HTTPException) as exc:
            raise ValueError(
                "Impossible de vérifier les salons d'accueil Discord. "
                "Aucune permission n'a été modifiée : contrôlez l'Onboarding "
                "dans les paramètres du serveur puis réessayez."
            ) from exc

        def ids(items):
            return {
                int(getattr(item, "id", 0) or 0)
                for item in (items or ())
                if getattr(item, "id", None)
            }

        protected = ids(getattr(onboarding, "default_channels", ()))
        for prompt in getattr(onboarding, "prompts", ()) or ():
            for option in getattr(prompt, "options", ()) or ():
                protected.update(ids(getattr(option, "channels", ())))
        # Ces deux canaux communautaires doivent rester accessibles
        # aux nouveaux membres indépendamment des catégories.
        for attr in ("rules_channel", "public_updates_channel"):
            channel = getattr(guild, attr, None)
            if channel is not None and getattr(channel, "id", None):
                protected.add(int(channel.id))
        return protected

    async def _entry_roles(
        self, guild: discord.Guild, verified_role: discord.Role | None, honeypot,
    ) -> list[discord.Role]:
        """Rôles qu'un membre porte AVANT d'être vérifié.

        Sources déclarées : rôles automatiques d'arrivée et rôle « non
        vérifié ». Source mesurée : un rôle porté par au moins 95 % des
        membres humains (rôle d'arrivée d'un autre bot, par exemple). Jamais
        le rôle Vérifié, un rôle géré (boost, intégration) ni un rôle doté
        de permissions de modération : le traiter comme rôle d'arrivée
        reviendrait à verrouiller des salons qu'il ouvre volontairement.
        """
        ids: set[int] = set()
        try:
            from utils import welcome_autoroles

            ids.update(await welcome_autoroles.configured_ids(self.bot, guild.id))
        except Exception:
            logger.debug("Rôles d'arrivée SentriX illisibles guild=%s", guild.id, exc_info=True)
        value = _row_value(honeypot, "unverified_role_id")
        if value:
            ids.add(int(value))

        def eligible(role) -> bool:
            if role is None or role == guild.default_role or role == verified_role:
                return False
            if getattr(role, "managed", False):
                return False
            perms = getattr(role, "permissions", None)
            return not any(getattr(perms, attr, False) for attr in (
                "administrator", "manage_guild", "manage_channels", "manage_roles",
                "ban_members", "kick_members", "moderate_members", "manage_messages",
            ))

        roles = [guild.get_role(role_id) for role_id in sorted(ids)]
        humans = [m for m in (getattr(guild, "members", None) or ()) if not getattr(m, "bot", False)]
        if len(humans) >= 5:
            counts: dict[int, int] = {}
            for member in humans:
                for role in getattr(member, "roles", ()) or ():
                    counts[role.id] = counts.get(role.id, 0) + 1
            for role in getattr(guild, "roles", ()) or ():
                if counts.get(role.id, 0) >= 0.95 * len(humans) and role not in roles:
                    roles.append(role)
        return [role for role in roles if eligible(role)]

    async def _access_plan(
        self, guild: discord.Guild, *, verification_channel: discord.TextChannel,
        verified_role: discord.Role | None = None, include_ids=(), exclude_ids=(),
        release_onboarding: bool = False,
    ):
        """Prépare les accès sans écrire sur Discord.

        Les ID de log_config restent protégés même après renommage ; les
        espaces du CAPTCHA renforcé et les autres portails le sont aussi.
        En cas de panne SQL inattendue, refuser le verrouillage plutôt que
        de prendre une décision à l'aveugle.
        """
        import sqlite3

        conf = await self.bot.db.get_guild_config(guild.id)
        configured_ids: set[int] = set()
        log_destinations: set[int] = set()
        for key in ("verification_channel", "rules_channel", "welcome_channel"):
            value = _row_value(conf, key)
            if value:
                configured_ids.add(int(value))
        for key in ("log_channel", "ticket_log_channel", "modlog_channel", "audit_log_channel"):
            value = _row_value(conf, key)
            if value:
                log_destinations.add(int(value))

        async def rows_or_empty(sql: str):
            try:
                return await self.bot.db.fetchall(sql, (guild.id,))
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc).lower():
                    return []
                raise

        log_rows = await rows_or_empty(
            "SELECT channel_id FROM log_config WHERE guild_id=? AND channel_id IS NOT NULL"
        )
        for row in log_rows or ():
            value = _row_value(row, "channel_id")
            if value:
                log_destinations.add(int(value))
        special_ids: set[int] = set()
        try:
            honeypot = await self.bot.db.fetchone(
                "SELECT category_id, verify_channel_id, trap_channel_id, unverified_role_id "
                "FROM honeypot_verification WHERE guild_id=?", (guild.id,),
            )
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            honeypot = None
        for field in ("category_id", "verify_channel_id", "trap_channel_id"):
            value = _row_value(honeypot, field)
            if value:
                special_ids.add(int(value))
        onboarding_ids = await self._onboarding_protected_ids(guild)
        released_ids: set[int] = set()
        if release_onboarding:
            # Seul le salon des règles doit rester lisible par tous (Communauté).
            # Le salon des mises à jour Communauté sert au staff : rien n'oblige
            # à le laisser aux arrivants (#annonces-sentrix sur le serveur
            # officiel restait sinon bloqué après libération).
            rules = getattr(guild, "rules_channel", None)
            community = {int(rules.id)} if rules is not None and getattr(rules, "id", None) else set()
            released_ids = onboarding_ids - community
            onboarding_ids = onboarding_ids & community
        entry_roles = await self._entry_roles(guild, verified_role, honeypot)
        return plan_access(
            guild,
            verification_channel_id=verification_channel.id,
            configured_ids=configured_ids,
            special_ids=special_ids,
            log_ids=log_destinations,
            onboarding_ids=onboarding_ids,
            verified_role=verified_role,
            entry_roles=entry_roles,
            include_ids=include_ids,
            exclude_ids=exclude_ids,
            released_onboarding_ids=released_ids,
        )

    async def _apply_auto_access(
        self,
        guild: discord.Guild,
        *,
        verification_channel: discord.TextChannel,
        verified_role: discord.Role,
        actor: discord.abc.User,
        include_ids=(),
        exclude_ids=(),
        release_onboarding: bool = False,
        only_ids=(),
    ) -> tuple[int, int]:
        """Verrouille UNIQUEMENT les salons publics membres identifiés.

        Préserve catégories, salons staff/logs et espaces inconnus, ainsi que
        les permissions des rôles non concernés. Aucun canal privé n'est
        rendu visible au rôle « Vérifié ».
        """
        everyone = guild.default_role
        access = await self._access_plan(
            guild, verification_channel=verification_channel,
            verified_role=verified_role,
            include_ids=include_ids, exclude_ids=exclude_ids,
            release_onboarding=release_onboarding,
        )
        # Périmètre STRICT : ne modifier que les salons membres publics.
        # Un salon staff/logs, même public par erreur, reste en DIAGNOSTIC.
        # En effet toucher à l'overwrite d'un salon synchronisé le désynchronise
        # de sa catégorie et peut casser les accès existants.
        # Ne pas toucher non plus au portail de vérification : son accessibilité
        # est vérifiée indépendamment avant application.
        synced_category_ids = {category.id for category in access.category_gates}
        # Ne pas écrire sur les enfants synchronisés : l'overwrite de leur
        # catégorie sûre leur sera transmis par Discord sans désynchronisation.
        surfaces = [
            ch for ch in access.gate
            if not (
                getattr(ch, "category", None) is not None
                and getattr(ch.category, "id", None) in synced_category_ids
                and bool(getattr(ch, "permissions_synced", False))
            )
        ] + list(access.category_gates)
        # Modifier la catégorie elle-même quand tous ses enfants sont membres
        # et synchronisés. Connect est posé sur la catégorie UNIQUEMENT si
        # l'un de ses enfants éligibles est un vocal.
        voice_category_ids = {
            ch.category.id for ch in access.gate
            if is_voice_channel(ch)
            and getattr(ch, "category", None) is not None
            and ch.category.id in synced_category_ids
            and bool(getattr(ch, "permissions_synced", False))
        }
        if not verification_channel.permissions_for(everyone).view_channel:
            raise ValueError(
                "Le salon du règlement est invisible aux nouveaux membres. "
                "Corrigez ses permissions manuellement avant de verrouiller."
            )
        operations: list[
            tuple[
                discord.abc.GuildChannel,
                discord.Role,
                bool,
                discord.PermissionOverwrite,
                discord.PermissionOverwrite,
            ]
        ] = []
        seen: set[tuple[int, int]] = set()

        def plan(
            surface: discord.abc.GuildChannel,
            target: discord.Role | discord.Member,
            *,
            view_channel: bool | None,
            connect: bool | None = None,
            clear_connect: bool = False,
        ) -> None:
            key = (surface.id, target.id)
            if key in seen:
                return
            seen.add(key)
            old = surface.overwrites_for(target)
            new = _clone_overwrite(old)
            new.view_channel = view_channel
            if connect is not None:
                new.connect = connect
            elif clear_connect and old.connect is True:
                new.connect = None
            if clear_connect and old.view_channel == view_channel and old.connect is not True:
                return
            had_overwrite = target in surface.overwrites
            # Un vocal doit changer aussi Connect, même lorsque View Channel
            # est déjà à la bonne valeur. Conserver les autres permissions.
            if old.view_channel == view_channel and (
                connect is None or old.connect == connect
            ):
                return
            operations.append((surface, target, had_overwrite, old, new))

        for surface in surfaces:
            # Ni salon staff/logs, ni vocal déjà privé ou volontairement
            # inaccessible ne passe dans cette liste.
            voice = is_voice_channel(surface) or surface.id in voice_category_ids
            plan(
                surface, everyone, view_channel=False,
                connect=False if voice else None,
            )
            plan(
                surface, verified_role, view_channel=True,
                connect=True if voice else None,
            )
            # Un rôle reçu à l'arrivée (« Membre », rôle automatique…) qui
            # ouvre ce salon le laisserait visible aux non-vérifiés malgré
            # @everyone masqué. On retire SEULEMENT son autorisation de vue
            # (et de connexion) ; ses autres permissions restent intactes.
            # Les vérifiés portent aussi ce rôle : ils gardent l'accès via
            # le rôle Vérifié, sans élargissement.
            for role in opening_roles(surface, everyone, access.entry_roles):
                plan(surface, role, view_channel=None, clear_connect=voice)

        # Salons staff/logs visibles des arrivants : on les masque aux
        # arrivants SANS jamais y ajouter le rôle Vérifié. Avant de poser le
        # refus @everyone, chaque rôle staff qui les voit aujourd'hui (et le
        # bot, qui y écrit ses logs) reçoit une autorisation explicite : un
        # accès qui ne tenait qu'aux permissions de serveur serait sinon perdu.
        staff_roles = [
            role for role in getattr(guild, "roles", ()) or ()
            if role != everyone and role != verified_role and not getattr(role, "managed", False)
            and any(getattr(getattr(role, "permissions", None), attr, False) for attr in (
                "administrator", "manage_guild", "manage_channels", "manage_roles",
                "ban_members", "kick_members", "moderate_members", "manage_messages",
                "view_audit_log",
            ))
        ]
        me = getattr(guild, "me", None)
        for surface in access.secure_targets:
            for role in staff_roles:
                if (
                    surface.overwrites_for(role).view_channel is not True
                    and newcomer_access(surface, everyone, [role])[0]
                ):
                    plan(surface, role, view_channel=True)
            if getattr(me, "id", None) is not None and surface.overwrites_for(me).view_channel is not True:
                plan(surface, me, view_channel=True)
            plan(surface, everyone, view_channel=False)
            for role in opening_roles(surface, everyone, access.entry_roles):
                plan(surface, role, view_channel=None, clear_connect=is_voice_channel(surface))
        # Le rôle Vérifié n'a rien à faire dans un salon staff/logs.
        for surface in access.secure_sensitive:
            if surface.overwrites_for(verified_role).view_channel is True:
                plan(surface, verified_role, view_channel=None)

        # Adaptation d'un seul salon (création après verrouillage) : même plan,
        # mêmes protections, mais seules ses écritures sont gardées.
        if only_ids:
            wanted = {int(i) for i in only_ids}
            operations = [op for op in operations if op[0].id in wanted]

        # Pré-vérifier TOUS les salons où une écriture est nécessaire. Sinon
        # un refus sur le dernier salon peut forcer un rollback après avoir déjà
        # modifié des dizaines de permissions.
        if me is not None:
            blocked = []
            for surface, _target, _had, _old, _new in operations:
                if not surface.permissions_for(me).manage_channels:
                    blocked.append(surface)
            if blocked:
                names = ", ".join(
                    f"#{surface.name}" for surface in dict.fromkeys(blocked) if hasattr(surface, "name")
                )
                raise ValueError(
                    "SentriX ne peut pas gérer les permissions de ces salons : "
                    + (names[:400] or "permissions manquantes")
                    + ". Vérifiez les permissions du bot avant de confirmer."
                )

        changed: list[
            tuple[
                discord.abc.GuildChannel,
                discord.Role,
                bool,
                discord.PermissionOverwrite,
                discord.PermissionOverwrite,
            ]
        ] = []
        # Une ancienne association Onboarding peut être absente du GET, alors
        # que Discord continue de refuser de cacher ce salon (code 350003).
        # Ignorer uniquement CETTE surface ; ne pas masquer une vraie erreur
        # de permission (403), qui doit conserver le rollback traditionnel.
        onboarding_skipped: set[int] = set()
        reason = f"SentriX vérification : accès automatiques configurés par {actor} ({actor.id})"
        onboarding_backup = None
        if release_onboarding and access.onboarding_released:
            onboarding_backup = await self._release_onboarding(guild, reason)
        try:
            for surface, target, had_overwrite, old, new in operations:
                if surface.id in onboarding_skipped:
                    continue
                try:
                    await surface.set_permissions(target, overwrite=new, reason=reason)
                except discord.HTTPException as exc:
                    if int(getattr(exc, "code", 0) or 0) != 350003:
                        raise
                    onboarding_skipped.add(surface.id)
                    logger.warning(
                        "Salon %s ignoré : toujours protégé par Discord Onboarding (350003)",
                        getattr(surface, "id", "?"),
                    )
                    continue
                changed.append((surface, target, had_overwrite, old, new))
        except (discord.Forbidden, discord.HTTPException) as exc:
            rollback_reason = "SentriX vérification : annulation après échec de configuration automatique"
            for surface, target, had_overwrite, old, _new in reversed(changed):
                try:
                    await surface.set_permissions(
                        target,
                        overwrite=old if had_overwrite else None,
                        reason=rollback_reason,
                    )
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Rollback permission impossible sur %s pour %s",
                        getattr(surface, "id", "?"),
                        getattr(target, "id", "?"),
                    )
            if onboarding_backup is not None:
                await self._restore_onboarding(guild, onboarding_backup)
            raise RuntimeError(f"Discord a refusé une permission sur {surface!s}") from exc

        changed_surfaces = {surface.id for surface, *_rest in changed}
        changed_members = sum(
            1 for channel in access.gate
            if channel.id in changed_surfaces
            or getattr(getattr(channel, "category", None), "id", None) in changed_surfaces
        )
        secured = sum(1 for surface in access.secure_targets if surface.id in changed_surfaces)
        if secured:
            logger.warning(
                "Verrouillage guild=%s : %s salon(s) staff/logs masqués aux arrivants", getattr(guild, "id", "?"), secured,
            )
        self.last_secured_count = secured
        return changed_members, len(access.protected) + len(access.untouched) + len(onboarding_skipped)

    @commands.hybrid_command(
        name="verification",
        aliases=["verify-panel", "verify-setup", "verify-config", "verification-config"],
        description="Configurer le règlement, le CAPTCHA et le rôle de vérification.",
        with_app_command=False,
    )
    @commands.guild_only()
    async def verification_setup(self, ctx: commands.Context) -> None:
        from utils import checks

        predicate = checks.is_owner_or_admin().predicate
        if not await predicate(ctx):
            return

        state = await self._load_setup_state(ctx.guild)
        view = VerificationSetupView(
            self,
            ctx.guild.id,
            ctx.author.id,
            **state,
        )
        await ctx.send(embed=view.configuration_embed(), view=view)


async def _attach(bot: commands.Bot) -> None:
    if bot.get_cog("VerificationConfigV96") is not None:
        return

    for legacy in ("verify-panel", "verify-setup"):
        command = bot.get_command(legacy)
        if command is not None:
            bot.remove_command(command.name)

    await bot.add_cog(VerificationConfigV96(bot))

    try:
        import main

        main.CATEGORY_COMMANDS["configuration"] = (
            main.CATEGORY_COMMANDS.get("configuration", frozenset()) | frozenset({"verification"})
        )
        main.KNOWN_PERMISSION_COMMANDS = main.KNOWN_PERMISSION_COMMANDS | frozenset({"verification"})
        main.PRUNED_COMMANDS = frozenset(
            name for name in main.PRUNED_COMMANDS if name not in {"verification", "verify-panel", "verify-setup"}
        )
    except Exception:
        logger.exception("Impossible de réaffirmer la politique de permission vérification V96.")


def _install_v95_route() -> None:
    try:
        import sentrix_v95_runtime as v95
    except Exception:
        return
    current = v95._special_group
    if getattr(current, "_sentrix_verification_v96", False):
        return

    def special_group_v96(command):
        name = str(getattr(command, "name", "") or "").casefold()
        if name == "verification":
            return "roles", "verification"
        return current(command)

    special_group_v96._sentrix_verification_v96 = True
    special_group_v96._sentrix_original = current
    v95._special_group = special_group_v96


def install() -> None:
    """Branche V96 juste après le chargement du cog de vérification historique."""
    _install_v95_route()
    current = commands.Bot.load_extension
    if getattr(current, "_sentrix_verification_v96", False):
        return

    async def load_extension_v96(self, name, *args, **kwargs):
        result = await current(self, name, *args, **kwargs)
        if str(name) == "cogs.verification":
            await _attach(self)
        return result

    load_extension_v96._sentrix_verification_v96 = True
    load_extension_v96._sentrix_original = current
    commands.Bot.load_extension = load_extension_v96
    logger.info("V96 : assistant règlement + CAPTCHA branché sur cogs.verification.")


__all__ = ["VerificationConfigV96", "VerificationSetupView", "install"]

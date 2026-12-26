"""
Cog NIVEAUX / COMMUNAUTÉ / STATISTIQUES.
/stats (+me) /level (+rank) /leaderboard-levels /set-level-role /remove-level-role
/level-roles /set-xp /add-xp /reset-levels /profile /set-bio /voice-time /statsconfig

Refonte complète (voir demande de Jayden) : TOUTES les commandes qui affichent des
statistiques d'un membre (/stats, /level, /profile, /leaderboard-levels, et les pages
du bouton "Classement") passent maintenant par utils/stats_service.get_member_statistics(),
une seule source de vérité. Il ne peut plus y avoir deux chiffres différents pour le
même membre entre deux commandes.
"""

import logging
import asyncio
import random
import time
import discord
from discord import app_commands
from discord.ext import commands

from services import levels as levels_service
from services.activite_membres import PERIODES, JournalActivite, salon_montrable
from utils import embeds, checks, helpers, stats_service, design_system, visual_v5, temporary_boosts
from utils.audit_trail import journaliser
from utils import sentrix_panels as panels
from database.db import now, DEFAULT_STATS_SETTINGS

logger = logging.getLogger("bot.levels")

XP_MIN_FALLBACK, XP_MAX_FALLBACK, XP_COOLDOWN_FALLBACK = levels_service.BAREME

# Ré-exporté pour compatibilité (certaines parties du bot pourraient encore importer ce
# nom depuis cogs.levels) — pointe directement vers la fonction centrale.
xp_for_level = stats_service.xp_required_for_level


# =============================================================================
# Boutons de navigation sous /stats
# =============================================================================


def _reponse(titre: str, description: str, *, kind: str = "brand") -> discord.Embed:
    """Reponse au format canonique SentriX.

    Ce module repondait en texte nu : ni couleur d'intention, ni pied de page,
    ni barre d'identite, alors que le reste du bot en porte.
    """
    return embeds._base(titre, description, kind=kind)


class StatsView(discord.ui.View):
    """Vue à 4 boutons (Statistiques / Niveau / Économie / Classement) affichée sous
    /stats. Édite toujours le MÊME message (jamais de nouvel embed envoyé), n'accepte
    les clics que de l'auteur de la commande ou d'un membre du staff, répond de façon
    privée à tout le monde d'autre, et désactive ses boutons à l'expiration."""

    def __init__(
        self,
        cog: "Levels",
        guild: discord.Guild,
        member: discord.Member,
        author_id: int,
        *,
        levels_enabled: bool = True,
        economy_enabled: bool = True,
        salon=None,
        periode: int = 7,
        timeout: float = 120,
    ):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.guild = guild
        self.member = member
        self.author_id = author_id
        self.message: discord.Message | None = None
        self.salon = salon  # où la fiche est lue : décide des salons nommés
        self.periode = periode
        self.page = "activite"

        # Un module désactivé/non configuré n'apparaît même pas dans l'interface.
        for child in list(self.children):
            custom_id = getattr(child, "custom_id", None)
            if custom_id == "statsnav:level" and not levels_enabled:
                self.remove_item(child)
            elif custom_id == "statsnav:eco" and not economy_enabled:
                self.remove_item(child)

        self._set_active("activite")

    def _set_active(self, page: str):
        self.page = page
        actifs = {f"statsnav:{page}"}
        if page == "activite":
            actifs.add(f"statsper:{self.periode}")
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.custom_id:
                child.disabled = child.custom_id in actifs
                # avec_composants efface row= à chaque pose : pages en haut, périodes dessous.
                child.row = 0 if child.custom_id.startswith("statsnav:") else 1

    async def _afficher(self, interaction: discord.Interaction, page: str, periode: int | None = None):
        # Plusieurs lectures et une image : on répond d'abord à Discord (3 s).
        await interaction.response.defer()
        if periode is not None:
            self.periode = periode
        if page == "activite":
            panneau = await self.cog.build_activity_panneau(self.guild, self.member, self.salon, self.periode)
        else:
            constructeur = {
                "stats": self.cog.build_stats_embed, "level": self.cog.build_level_embed,
                "eco": self.cog.build_economy_embed, "rank": self.cog.build_ranks_embed,
            }[page]
            panneau = panels.depuis_embed(await constructeur(self.guild, self.member))
        self._set_active(page)
        await panels.editer(interaction, panels.avec_composants(panneau, self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        is_staff = False
        if isinstance(interaction.user, discord.Member):
            is_staff = interaction.user.guild_permissions.administrator or await interaction.client.db.is_bot_manager(
                self.guild.id, interaction.user.id
            )
        from config import OWNER_IDS
        if interaction.user.id in OWNER_IDS:
            is_staff = True
        if is_staff:
            return True
        await panels.envoyer(interaction.response, panels.depuis_embed(_reponse('Niveaux', "○ Ce menu n'est pas pour vous — utilisez `/stats` de votre côté pour consulter vos propres statistiques.", kind='danger')), ephemere=True)
        return False

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="📊 Activité", style=discord.ButtonStyle.blurple, custom_id="statsnav:activite", row=0)
    async def btn_activite(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "activite")

    @discord.ui.button(label="👤 Profil", style=discord.ButtonStyle.blurple, custom_id="statsnav:stats", row=0)
    async def btn_stats(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "stats")

    @discord.ui.button(label="📈 Niveau", style=discord.ButtonStyle.blurple, custom_id="statsnav:level", row=0)
    async def btn_level(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "level")

    @discord.ui.button(label="💰 Économie", style=discord.ButtonStyle.blurple, custom_id="statsnav:eco", row=0)
    async def btn_economy(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "eco")

    @discord.ui.button(label="🏆 Classement", style=discord.ButtonStyle.blurple, custom_id="statsnav:rank", row=0)
    async def btn_leaderboard(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "rank")

    @discord.ui.button(label="1 jour", style=discord.ButtonStyle.secondary, custom_id="statsper:1", row=1)
    async def btn_un_jour(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "activite", 1)

    @discord.ui.button(label="7 jours", style=discord.ButtonStyle.secondary, custom_id="statsper:7", row=1)
    async def btn_sept_jours(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "activite", 7)

    @discord.ui.button(label="14 jours", style=discord.ButtonStyle.secondary, custom_id="statsper:14", row=1)
    async def btn_quatorze_jours(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, "activite", 14)

    @discord.ui.button(label="🔄 Actualiser", style=discord.ButtonStyle.secondary, custom_id="statsper:refresh", row=1)
    async def btn_actualiser(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._afficher(interaction, self.page)


# Le décorateur discord.ui.Button écrit sur des fonctions "nues" — ce qui précède les
# transforme automatiquement en callbacks liés à la classe, comportement standard de
# discord.py (voir discord.ui.View). Rien de spécial à faire de plus ici.


# =============================================================================
# Panneau de configuration +statsconfig (staff)
# =============================================================================

class StatsAppearanceModal(discord.ui.Modal, title="Apparence de /stats et /level"):
    def __init__(self, view: "StatsConfigView"):
        super().__init__()
        self.view_ref = view
        p = view.pending
        self.titre = discord.ui.TextInput(label="Titre de /stats", default=p["title_stats"], max_length=100, required=True)
        self.footer = discord.ui.TextInput(label="Texte du footer", default=p["footer"], max_length=100, required=True)
        self.couleur = discord.ui.TextInput(
            label="Couleur (hexadécimal, ex: 5865F2)", default=f"{p['color']:06X}", max_length=6, min_length=6, required=True
        )
        for item in (self.titre, self.footer, self.couleur):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            color_value = int(str(self.couleur.value).strip().lstrip("#"), 16)
        except ValueError:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('Couleur invalide — utilisez un code hexadécimal comme `5865F2`.')), ephemere=True)
        self.view_ref.pending.update({
            "title_stats": str(self.titre.value),
            "footer": str(self.footer.value),
            "color": color_value,
        })
        await self.view_ref.refresh(interaction)


VISIBILITY_OPTIONS = [
    ("show_economy", "💰 Économie"),
    ("show_reputation", "⭐ Réputation"),
    ("show_voice", "🔊 Temps vocal"),
    ("show_messages", "💬 Messages"),
    ("show_join_date", "📅 Date d'arrivée"),
    ("show_next_role", "🎭 Prochain rôle"),
]


class VisibilitySelect(discord.ui.Select):
    def __init__(self, view: "StatsConfigView"):
        self.view_ref = view
        options = [
            discord.SelectOption(label=label, value=key, default=view.pending.get(key, True))
            for key, label in VISIBILITY_OPTIONS
        ]
        super().__init__(
            placeholder="Champs à afficher sur /stats (sélectionnez TOUS ceux à garder visibles)",
            min_values=0, max_values=len(options), options=options, row=1,
        )

    async def callback(self, interaction: discord.Interaction):
        chosen = set(self.values)
        for key, _ in VISIBILITY_OPTIONS:
            self.view_ref.pending[key] = key in chosen
        await self.view_ref.refresh(interaction)


class BoolToggleButton(discord.ui.Button):
    def __init__(self, view: "StatsConfigView", key: str, label: str, row: int):
        self.view_ref = view
        self.key = key
        self.base_label = label
        super().__init__(style=discord.ButtonStyle.secondary, row=row)
        self._sync_label()

    def _sync_label(self):
        value = self.view_ref.pending.get(self.key, False)
        if self.key == "level_announce_enabled":
            value = value and self.view_ref.pending.get("level_announce_opt_in", False)
        self.label = f"{self.base_label} : {'● Oui' if value else '○ Non'}"

    async def callback(self, interaction: discord.Interaction):
        current = bool(self.view_ref.pending.get(self.key, False))
        if self.key == "level_announce_enabled":
            current = current and bool(self.view_ref.pending.get("level_announce_opt_in", False))
            self.view_ref.pending["level_announce_opt_in"] = not current
        self.view_ref.pending[self.key] = not current
        self._sync_label()
        await self.view_ref.refresh(interaction)


class ExcludedRolesSelect(discord.ui.RoleSelect):
    def __init__(self, view: "StatsConfigView"):
        self.view_ref = view
        current = [r for r in (view.guild.get_role(rid) for rid in view.pending.get("xp_excluded_role_ids", [])) if r]
        super().__init__(
            placeholder="Rôles qui ne gagnent JAMAIS d'XP (remplace la liste actuelle)",
            min_values=0, max_values=10, row=2, default_values=current,
        )

    async def callback(self, interaction: discord.Interaction):
        self.view_ref.pending["xp_excluded_role_ids"] = [r.id for r in self.values]
        await self.view_ref.refresh(interaction)


class DisabledChannelsSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "StatsConfigView"):
        self.view_ref = view
        raw = view.pending.get("_xp_channel_disabled", "") or ""
        current = [c for c in (view.guild.get_channel(int(x)) for x in raw.split(",") if x.strip().isdigit()) if c]
        super().__init__(
            placeholder="Salons où l'XP est désactivé (remplace la liste actuelle)",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=0, max_values=10, row=3, default_values=current,
        )

    async def callback(self, interaction: discord.Interaction):
        ids = ",".join(str(c.id) for c in self.values)
        self.view_ref.pending["_xp_channel_disabled"] = ids
        await self.view_ref.refresh(interaction)


class VoiceIgnoredChannelsSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "StatsConfigView"):
        self.view_ref = view
        current = [c for c in (view.guild.get_channel(cid) for cid in view.pending.get("voice_ignored_channel_ids", [])) if c]
        super().__init__(
            placeholder="Salons vocaux ignorés pour le temps vocal (remplace la liste actuelle)",
            channel_types=[discord.ChannelType.voice, discord.ChannelType.stage_voice],
            min_values=0, max_values=10, row=2, default_values=current,
        )

    async def callback(self, interaction: discord.Interaction):
        self.view_ref.pending["voice_ignored_channel_ids"] = [c.id for c in self.values]
        await self.view_ref.refresh(interaction)


class LevelAnnounceChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, view: "StatsConfigView"):
        self.view_ref = view
        current_id = view.pending.get("_level_channel")
        current = [c] if current_id and (c := view.guild.get_channel(current_id)) else []
        super().__init__(
            placeholder="Salon d'annonce des montées de niveau (vide = salon du message)",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=0, max_values=1, row=2, default_values=current,
        )

    async def callback(self, interaction: discord.Interaction):
        self.view_ref.pending["_level_channel"] = self.values[0].id if self.values else None
        await self.view_ref.refresh(interaction)


class StatsEconomyModal(discord.ui.Modal, title="Économie et réputation"):
    def __init__(self, view: "StatsConfigView"):
        super().__init__()
        self.view_ref = view
        self.emoji = discord.ui.TextInput(label="Emoji de l'économie (ex: 🪙, 💵, 🥇)", default=view.pending.get("economy_emoji", "🪙"), max_length=64)
        self.rep_cooldown = discord.ui.TextInput(
            label="Cooldown de réputation (en heures)",
            default=str(view.pending.get("reputation_cooldown", 86400) // 3600),
            max_length=4,
        )
        self.add_item(self.emoji)
        self.add_item(self.rep_cooldown)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            hours = int(str(self.rep_cooldown.value).strip())
            if hours <= 0:
                raise ValueError
        except ValueError:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error("Le cooldown doit être un nombre d'heures positif.")), ephemere=True)
        self.view_ref.pending["economy_emoji"] = str(self.emoji.value).strip() or "🪙"
        self.view_ref.pending["reputation_cooldown"] = hours * 3600
        await self.view_ref.refresh(interaction)


class LevelRoleLevelModal(discord.ui.Modal, title="Quel niveau ?"):
    def __init__(self, cog: "Levels", guild: discord.Guild):
        super().__init__()
        self.cog = cog
        self.guild = guild
        self.niveau = discord.ui.TextInput(label="Numéro du niveau", placeholder="ex: 5", max_length=6)
        self.add_item(self.niveau)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            level = int(str(self.niveau.value).strip())
        except ValueError:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('Le niveau doit être un nombre entier.')), ephemere=True)
        if level < 0:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('Le niveau ne peut pas être négatif.')), ephemere=True)
        view = LevelRoleSelectView(self.cog, self.guild, level)
        await interaction.response.send_message(
            content=f"Quel rôle attribuer au niveau **{level}** ?", view=view, ephemeral=True
        )


class LevelRoleSelectView(discord.ui.View):
    def __init__(self, cog: "Levels", guild: discord.Guild, level: int):
        super().__init__(timeout=60)
        self.cog = cog
        self.guild = guild
        self.level = level

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Choisir le rôle", min_values=1, max_values=1)
    async def pick(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        role = select.values[0]
        if role.id == self.guild.default_role.id:
            return await interaction.response.edit_message(content="○ Impossible d'utiliser @everyone comme rôle de niveau.", view=None)
        warn = ""
        if role >= self.guild.me.top_role:
            warn = (
                f"\n⚠️ Ce rôle est actuellement plus haut que le mien dans la hiérarchie — "
                f"je ne pourrai pas l'attribuer tant qu'il ne sera pas plus bas. Le palier est quand même enregistré."
            )
        await self.cog.bot.db.execute(
            "INSERT INTO level_roles (guild_id, level, role_id) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, level) DO UPDATE SET role_id = excluded.role_id",
            (self.guild.id, self.level, role.id),
        )
        await interaction.response.edit_message(content=f"● Niveau **{self.level}** → {role.mention} enregistré.{warn}", view=None)


class LevelRoleTargetSelectView(discord.ui.View):
    """Étape 1 des flux "Modifier"/"Supprimer" : choisir SUR QUEL palier agir."""

    def __init__(self, cog: "Levels", guild: discord.Guild, rows, mode: str):
        super().__init__(timeout=60)
        self.cog = cog
        self.guild = guild
        self.mode = mode  # "edit" ou "delete"
        options = []
        for r in rows[:25]:
            role = guild.get_role(r["role_id"])
            label = f"Niveau {r['level']} → {role.name if role else 'rôle supprimé'}"
            options.append(discord.SelectOption(label=label[:100], value=str(r["level"])))
        self.select = discord.ui.Select(placeholder="Choisir un palier", options=options)
        self.select.callback = self._chosen
        self.add_item(self.select)

    async def _chosen(self, interaction: discord.Interaction):
        level = int(self.select.values[0])
        if self.mode == "edit":
            view = LevelRoleSelectView(self.cog, self.guild, level)
            await interaction.response.edit_message(content=f"Quel nouveau rôle pour le niveau **{level}** ?", view=view)
        else:
            await self.cog.bot.db.execute(
                "DELETE FROM level_roles WHERE guild_id = ? AND level = ?", (self.guild.id, level)
            )
            await interaction.response.edit_message(content=f"🗑️ Palier de niveau **{level}** supprimé.", view=None)


class StatsConfigCategorySelect(discord.ui.Select):
    def __init__(self, view: "StatsConfigView"):
        self.view_ref = view
        options = [
            discord.SelectOption(label="🎨 Apparence (couleur, titre, footer, emojis)", value="appearance"),
            discord.SelectOption(label="👁️ Visibilité des champs", value="visibility"),
            discord.SelectOption(label="✨ XP (exclusions et commandes)", value="xp"),
            discord.SelectOption(label="🔊 Vocal (salons ignorés)", value="voice"),
            discord.SelectOption(label="🎭 Niveaux (paliers, annonce)", value="levels"),
            discord.SelectOption(label="💰 Économie & Réputation (emoji, cooldown)", value="economy"),
        ]
        super().__init__(placeholder="Que voulez-vous configurer ?", options=options, row=0)

    async def callback(self, interaction: discord.Interaction):
        self.view_ref.category = self.values[0]
        self.view_ref.rebuild_items()
        await self.view_ref.refresh(interaction)


class StatsConfigView(discord.ui.View):
    """Panneau +statsconfig — un menu de catégorie, des contrôles contextuels, et
    Prévisualiser / Enregistrer / Réinitialiser / Annuler toujours visibles en bas."""

    def __init__(self, cog: "Levels", guild: discord.Guild, author_id: int, settings: dict, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.guild = guild
        self.author_id = author_id
        self.pending = dict(settings)
        self.pending["_xp_channel_disabled"] = ""  # rempli séparément via get_guild_config, voir refresh()
        self.category = "appearance"
        self.message: discord.Message | None = None
        self.rebuild_items()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        await panels.envoyer(interaction.response, panels.depuis_embed(_reponse('Niveaux', "○ Seule la personne ayant ouvert ce panneau peut l'utiliser.", kind='danger')), ephemere=True)
        return False

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    def rebuild_items(self):
        self.clear_items()
        self.add_item(StatsConfigCategorySelect(self))
        if self.category == "appearance":
            self.add_item(discord.ui.Button(label="✏️ Modifier textes/couleur", style=discord.ButtonStyle.primary, row=1, custom_id="cfg:edit_appearance"))
            self.children[-1].callback = self._open_appearance_modal
        elif self.category == "visibility":
            self.add_item(VisibilitySelect(self))
            self.add_item(BoolToggleButton(self, "buttons_visible", "Boutons sous /stats", row=2))
            self.add_item(BoolToggleButton(self, "allow_view_others", "Voir les stats d'un autre membre", row=2))
        elif self.category == "xp":
            self.add_item(ExcludedRolesSelect(self))
            self.add_item(DisabledChannelsSelect(self))
            self.add_item(BoolToggleButton(self, "xp_disabled_on_commands", "XP désactivé sur les commandes", row=1))
        elif self.category == "voice":
            self.add_item(VoiceIgnoredChannelsSelect(self))
            self.add_item(BoolToggleButton(self, "voice_ignore_solo", "Ignorer si seul en vocal", row=1))
        elif self.category == "levels":
            add_btn = discord.ui.Button(label="➕ Ajouter un palier", style=discord.ButtonStyle.success, row=1)
            add_btn.callback = self._level_role_add
            edit_btn = discord.ui.Button(label="✏️ Modifier", style=discord.ButtonStyle.primary, row=1)
            edit_btn.callback = self._level_role_edit
            del_btn = discord.ui.Button(label="🗑️ Supprimer", style=discord.ButtonStyle.danger, row=1)
            del_btn.callback = self._level_role_delete
            list_btn = discord.ui.Button(label="📋 Liste des paliers", style=discord.ButtonStyle.secondary, row=1)
            list_btn.callback = self._level_role_list
            for b in (add_btn, edit_btn, del_btn, list_btn):
                self.add_item(b)
            self.add_item(LevelAnnounceChannelSelect(self))
            self.add_item(BoolToggleButton(self, "level_keep_old_roles", "Garder les anciens rôles", row=3))
            self.add_item(BoolToggleButton(self, "level_announce_enabled", "Annonce de niveau activée", row=3))
        elif self.category == "economy":
            emoji_btn = discord.ui.Button(label="✏️ Modifier emoji / cooldown réputation", style=discord.ButtonStyle.primary, row=1)
            emoji_btn.callback = self._open_economy_modal
            self.add_item(emoji_btn)

        preview_btn = discord.ui.Button(label="👁️ Prévisualiser", style=discord.ButtonStyle.secondary, row=4)
        preview_btn.callback = self._preview
        save_btn = discord.ui.Button(label="💾 Enregistrer", style=discord.ButtonStyle.success, row=4)
        save_btn.callback = self._save
        reset_btn = discord.ui.Button(label="🔄 Réinitialiser", style=discord.ButtonStyle.danger, row=4)
        reset_btn.callback = self._reset
        cancel_btn = discord.ui.Button(label="○ Annuler", style=discord.ButtonStyle.secondary, row=4)
        cancel_btn.callback = self._cancel
        for b in (preview_btn, save_btn, reset_btn, cancel_btn):
            self.add_item(b)

    async def _open_appearance_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(StatsAppearanceModal(self))

    async def _open_economy_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(StatsEconomyModal(self))

    async def _level_role_add(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LevelRoleLevelModal(self.cog, self.guild))

    async def _level_role_edit(self, interaction: discord.Interaction):
        rows = await self.cog.bot.db.fetchall("SELECT * FROM level_roles WHERE guild_id = ? ORDER BY level ASC", (self.guild.id,))
        if not rows:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.info('Aucun palier configuré à modifier.')), ephemere=True)
        view = LevelRoleTargetSelectView(self.cog, self.guild, rows, "edit")
        await interaction.response.send_message(content="Quel palier modifier ?", view=view, ephemeral=True)

    async def _level_role_delete(self, interaction: discord.Interaction):
        rows = await self.cog.bot.db.fetchall("SELECT * FROM level_roles WHERE guild_id = ? ORDER BY level ASC", (self.guild.id,))
        if not rows:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.info('Aucun palier configuré à supprimer.')), ephemere=True)
        view = LevelRoleTargetSelectView(self.cog, self.guild, rows, "delete")
        await interaction.response.send_message(content="Quel palier supprimer ?", view=view, ephemeral=True)

    async def _level_role_list(self, interaction: discord.Interaction):
        rows = await self.cog.bot.db.fetchall("SELECT * FROM level_roles WHERE guild_id = ? ORDER BY level ASC", (self.guild.id,))
        if not rows:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.info('Aucun palier configuré.')), ephemere=True)
        lines = []
        for r in rows:
            role = self.guild.get_role(r["role_id"])
            lines.append(f"Niveau **{r['level']}** → {role.mention if role else '⚠️ rôle supprimé'}")
        await panels.envoyer(interaction.response, panels.depuis_embed(embeds.neutral('🎭 Paliers de niveau configurés', '\n'.join(lines))), ephemere=True)

    def build_summary_embed(self) -> discord.Embed:
        p = self.pending
        # La couleur est celle configuree par le serveur : on la conserve et on passe
        # par le constructeur canonique pour le pied de page et la barre d'identite.
        e = embeds._base("⚙️ Configuration de /stats et /level", None, colour=int(p["color"]))
        e.add_field(name="🎨 Apparence", value=f"Titre : {p['title_stats']}\nFooter : {p['footer']}\nCouleur : #{p['color']:06X}", inline=False)
        visible = ", ".join(label for key, label in VISIBILITY_OPTIONS if p.get(key, True)) or "Aucun"
        e.add_field(name="👁️ Champs visibles", value=visible, inline=False)
        e.add_field(name="✨ XP", value=f"Gains automatiques définis par SentriX\nDésactivé sur commandes : {'Oui' if p.get('xp_disabled_on_commands') else 'Non'}\nRôles exclus : {len(p.get('xp_excluded_role_ids', []))}", inline=False)
        e.add_field(name="🔊 Vocal", value=f"Salons ignorés : {len(p.get('voice_ignored_channel_ids', []))}\nIgnorer si seul : {'Oui' if p.get('voice_ignore_solo') else 'Non'}", inline=False)
        level_channel_id = p.get("_level_channel")
        level_channel_text = f"<#{level_channel_id}>" if level_channel_id else "Salon du message (par défaut)"
        e.add_field(
            name="🎭 Niveaux",
            value=f"Annonce : {'Activée' if p.get('level_announce_enabled', False) and p.get('level_announce_opt_in', False) else 'Désactivée'}\nSalon d'annonce : {level_channel_text}\nGarder les anciens rôles : {'Oui' if p.get('level_keep_old_roles') else 'Non'}",
            inline=False,
        )
        e.add_field(name="💰 Emoji économie", value=p.get("economy_emoji", "🪙"), inline=True)
        e.add_field(name="⭐ Cooldown réputation", value=stats_service.format_duration(p.get("reputation_cooldown", 86400)), inline=True)
        e.add_field(name="🔘 Boutons sous /stats", value="Oui" if p.get("buttons_visible", True) else "Non", inline=True)
        e.add_field(name="🔒 Voir les stats des autres", value="Oui" if p.get("allow_view_others", True) else "Non", inline=True)
        e.set_footer(text="Rien n'est enregistré tant que vous n'avez pas cliqué sur 💾 Enregistrer.")
        return e

    async def refresh(self, interaction: discord.Interaction):
        embed = self.build_summary_embed()
        if not interaction.response.is_done():
            await panels.editer(interaction.response, panels.avec_composants(panels.depuis_embed(embed), self))
        else:
            try:
                await panels.editer(interaction, panels.avec_composants(panels.depuis_embed(embed), self))
            except discord.HTTPException:
                pass

    async def _preview(self, interaction: discord.Interaction):
        member = interaction.user
        fake_settings = dict(self.pending)
        fake_settings.pop("_xp_channel_disabled", None)
        embed = await self.cog.build_stats_embed(self.guild, member, settings_override=fake_settings)
        await interaction.response.send_message(content="👁️ Aperçu (non enregistré) :", embed=embed, ephemeral=True)

    async def _save(self, interaction: discord.Interaction):
        to_save = dict(self.pending)
        disabled_channels = to_save.pop("_xp_channel_disabled", "")
        level_channel = to_save.pop("_level_channel", None)
        await self.cog.bot.db.set_guild_config(self.guild.id, "xp_channel_disabled", disabled_channels)
        await self.cog.bot.db.set_guild_config(self.guild.id, "level_channel", level_channel)
        # Un administrateur peut gérer l'apparence et les exclusions, pas le barème XP.
        for field in ("xp_min", "xp_max", "xp_cooldown"):
            to_save.pop(field, None)
        await self.cog.bot.db.set_stats_settings(self.guild.id, to_save)
        if self.category == "economy" and "economy_emoji" in to_save:
            # L'écran Niveaux/Profils pouvait modifier un autre emoji que la
            # boutique et le classement. Re-synchroniser leur source unique.
            from cogs import setup_v2_core as currency
            current = await currency.economy_settings(self.cog.bot, self.guild.id)
            await currency.set_currency(
                self.cog.bot, self.guild.id,
                current["currency_singular"], current["currency_plural"],
                str(to_save["economy_emoji"]), actor_id=interaction.user.id,
            )
        embed = self.build_summary_embed()
        embed.set_footer(text="● Enregistré — ces réglages sont actifs immédiatement et resteront après un redémarrage.")
        await panels.editer(interaction.response, panels.avec_composants(panels.depuis_embed(embed), self))

    async def _reset(self, interaction: discord.Interaction):
        await self.cog.bot.db.reset_stats_settings(self.guild.id)
        await self.cog.bot.db.set_guild_config(self.guild.id, "xp_channel_disabled", "")
        self.pending = dict(DEFAULT_STATS_SETTINGS)
        self.pending["_xp_channel_disabled"] = ""
        self.pending["_level_channel"] = None
        self.rebuild_items()
        embed = self.build_summary_embed()
        embed.set_footer(text="🔄 Réinitialisé aux valeurs par défaut et enregistré.")
        await panels.editer(interaction.response, panels.avec_composants(panels.depuis_embed(embed), self))

    async def _cancel(self, interaction: discord.Interaction):
        for child in self.children:
            child.disabled = True
        embed = embeds.info("Configuration fermée — les modifications non enregistrées ont été abandonnées.")
        await panels.editer(interaction.response, panels.avec_composants(panels.depuis_embed(embed), self))
        self.stop()


# =============================================================================
# Cog principal
# =============================================================================

class _LevelRepairConfirmView(discord.ui.View):
    """Confirmation obligatoire avant +levelrepair — n'agit que sur le clic de l'auteur
    de la commande, se désactive après usage ou expiration (5 min)."""

    def __init__(self, *, author_id: int, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.confirmed = False
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error("Seul l'auteur de la commande peut confirmer.")), ephemere=True)
            return False
        return True

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Confirmer la réparation", style=discord.ButtonStyle.danger, emoji="🛠️")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.confirmed = True
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.confirmed = False
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(embed=embeds.info("Réparation annulée — aucune donnée modifiée."), view=self)
        self.stop()


def _points(value) -> str:
    """« 0 point », « 1 point », « 12 points » — plus de « point(s) »."""
    number = int(value or 0)
    return f"{stats_service.format_number(number)} point{'s' if abs(number) > 1 else ''}"


class Levels(commands.Cog, name="Levels"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.cooldowns: dict[tuple, float] = {}
        # Verrou lecture-modification-écriture par (guild_id, user_id) : deux messages
        # quasi simultanés du même membre déclenchaient deux tâches _process_xp en
        # parallèle, chacune lisant la même valeur de départ puis réécrivant — la
        # dernière écriture "gagnait" et l'autre gain d'XP était perdu. Un dict de
        # verrous (créés à la demande, jamais purgés — coût mémoire négligeable) rend
        # ce chemin strictement séquentiel par membre, comme pour l'économie
        # (Database._economy_lock) et les sanctions (Database._sanctions_lock).
        self._xp_locks: dict[int, asyncio.Lock] = {}
        self._taches: set[asyncio.Task] = set()

    async def _apply_xp_delta(self, guild_id: int, user_id: int, delta: int) -> tuple[int, int, bool]:
        """Ajoute (ou retire) `delta` XP à un membre — voir services/levels.py::
        apply_xp_delta() pour le calcul (verrou par serveur, recalcul du niveau).
        Retourne (nouveau_xp, nouveau_niveau, a_gagné_un_niveau)."""
        new_xp, level, leveled_up = await levels_service.apply_xp_delta(
            self.bot.db, self._xp_locks, guild_id, user_id, delta
        )
        stats_service.invalidate_rank_cache(self.bot, guild_id, user_id)
        return new_xp, level, leveled_up

    def _activite(self) -> JournalActivite:
        journal = self.__dict__.get("_journal_activite")
        if journal is None:
            journal = self._journal_activite = self.bot._sentrix_activite = JournalActivite(self.bot)
        return journal

    async def cog_load(self):
        # Rien n'est lu ici : une instance de secours charge ce cog sans servir Discord
        # et effaçait auparavant les sessions vocales de l'instance active.
        self._activite()
        if self.bot.is_ready():  # cog rechargé à chaud : on_ready ne repassera pas
            await self._activite().reprendre()

    @commands.Cog.listener()
    async def on_ready(self):
        await self._activite().reprendre()

    async def _send_level_announcement(
        self,
        channel: discord.abc.Messageable,
        member: discord.Member,
        level: int,
        *,
        ping: bool = True,
    ) -> bool:
        """Rendu unique des montées de niveau, utilisé en réel et par +test-events."""
        allowed_mentions = (
            discord.AllowedMentions(users=[member], roles=False, everyone=False, replied_user=False)
            if ping else discord.AllowedMentions.none()
        )
        from . import language_runtime, setup_v2_completion as accueil

        conf = await self.bot.db.get_guild_config(member.guild.id)
        langue = await language_runtime.get_language(self.bot, member.guild.id)
        # 23/12/2026 (Jayden) : comme la bienvenue, une ligne de texte puis la carte seule.
        carte = await accueil._carte_evenement(
            self.bot, channel, member, conf, {"show_avatar": True}, kind="level", language=langue, level=level,
        )
        try:
            await channel.send(
                content=accueil._texte_niveau(
                    accueil._conf_value(conf, "level_message", ""), member, level, language=langue,
                ),
                file=carte,
                allowed_mentions=allowed_mentions,
            )
            return True
        except discord.HTTPException:
            logger.warning("Annonce de niveau refusée guild=%s user=%s", member.guild.id, member.id, exc_info=True)
            return False

    # -------------------------------------------------------------- XP

    def _compteur_messages(self):
        """09/11/2026 : messages comptés en mémoire puis écrits toutes les 10 s par
        membre (une requête PostgreSQL coûte 125 à 500 ms en production)."""
        compteur = self.__dict__.get("_sentrix_compteur_messages")
        if compteur is None:
            from utils.compteur_groupe import CompteurGroupe

            compteur = self._sentrix_compteur_messages = CompteurGroupe(
                self._ecrire_messages_comptes, intervalle=10.0, nom="messages-comptes",
            )
        return compteur

    async def _ecrire_messages_comptes(self, cle, total: int) -> None:
        guild_id, user_id = cle
        await self.bot.db.execute(
            "INSERT INTO message_counts (guild_id, user_id, count) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET count = count + excluded.count",
            (guild_id, user_id, int(total)),
        )

    async def _record_message(self, message: discord.Message) -> None:
        """Compte l'activité réelle indépendamment des règles de gain d'XP.

        Un message humain est compté une fois même lorsque le module Niveaux
        est désactivé, qu'un cooldown XP s'applique ou que le message est une
        commande. Le cumul est écrit en base toutes les 10 s (compteur regroupé).
        """
        self._compteur_messages().ajouter((message.guild.id, message.author.id))
        self._activite().message(message.guild.id, message.channel, message.author.id)

    async def cog_unload(self) -> None:
        compteur = self.__dict__.get("_sentrix_compteur_messages")
        if compteur is not None:
            await compteur.fermer()
        journal = self.__dict__.get("_journal_activite")
        if journal is not None:
            await journal.fermer()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return

        # Suivi d'activité TOUJOURS actif. Les filtres ci-dessous concernent
        # seulement l'XP, et ne doivent pas diminuer le nombre de messages.
        await self._record_message(message)
        skip_ids = getattr(self.bot, "_xp_skip_ids", None)
        if skip_ids and message.id in skip_ids:
            return
        key = (message.guild.id, message.author.id)
        last = self.cooldowns.get(key, 0)
        # Sortie rapide AVANT toute lecture de réglages : un serveur où les niveaux ne
        # sont pas activés ne doit pas payer deux requêtes par message (lecture en cache).
        if not await self._niveaux_actifs(message.guild.id):
            return
        settings = await self.bot.db.get_stats_settings(message.guild.id)
        cooldown = levels_service.bareme(settings)[2]
        if time.time() - last < cooldown:
            return

        if settings.get("xp_disabled_on_commands"):
            try:
                ctx = await self.bot.get_context(message)
                if ctx.valid:
                    return
            except Exception:
                logger.warning("Étape non critique ignorée dans on_message", exc_info=True)

        conf = await self.bot.db.get_guild_config(message.guild.id)
        disabled_channels = set()
        if conf and conf["xp_channel_disabled"]:
            disabled_channels = {int(x) for x in conf["xp_channel_disabled"].split(",") if x.strip().isdigit()}
        if message.channel.id in disabled_channels:
            return

        excluded_roles = set(settings.get("xp_excluded_role_ids", []))
        if excluded_roles and isinstance(message.author, discord.Member):
            if any(r.id in excluded_roles for r in message.author.roles):
                return

        self.cooldowns[key] = time.time()
        asyncio.create_task(self._process_xp(message, settings, conf))

    async def _process_xp(self, message: discord.Message, settings: dict, conf):
        try:
            # Les messages ont déjà été comptés dans on_message. Le cooldown
            # et les exclusions ci-dessous s'appliquent UNIQUEMENT à l'XP.
            gained = random.randint(*levels_service.bareme(settings)[:2])
            # Les boosts de quête ne touchent que l'XP gagnée naturellement. Les
            # commandes admin set-xp/add-xp gardent exactement la quantité demandée.
            gained, _active_boost = await temporary_boosts.apply_xp_boost(
                self.bot.db, message.guild.id, message.author.id, gained
            )

            # _apply_xp_delta gère le verrou par membre (lecture+calcul+écriture atomiques)
            # et le recalcul du niveau — source unique partagée avec +add-xp.
            new_xp, level, leveled_up = await self._apply_xp_delta(message.guild.id, message.author.id, gained)
            if leveled_up:
                # Exige une action EXPLICITE du staff : un ancien réglage
                # sauvegardé à True par défaut ne suffit plus à envoyer un MP/une annonce.
                if settings.get("level_announce_enabled", False) and settings.get("level_announce_opt_in", False):
                    try:
                        channel = message.guild.get_channel(conf["level_channel"]) if conf and conf["level_channel"] else message.channel
                        if channel:
                            await self._send_level_announcement(
                                channel,
                                message.author,
                                level,
                                ping=True,
                            )
                    except Exception:
                        # Une annonce est facultative ; le rôle reste à attribuer.
                        logger.exception(
                            "Annonce XP impossible guild=%s user=%s level=%s",
                            message.guild.id, message.author.id, level,
                        )
                await self._assign_level_role(message.guild, message.author, settings)
        except Exception:
            import logging
            logging.getLogger("bot").exception("Erreur lors du traitement XP en tâche de fond")

    async def _assign_level_role(
        self, guild: discord.Guild, member: discord.Member, settings: dict, *, baisse: bool = False,
    ) -> None:
        """Met les rôles de récompense en accord avec le niveau EN BASE, sans toucher aux autres rôles.

        Le niveau est relu ici, puis après l'appel à Discord : une remise à zéro arrivée
        entre-temps l'emporte, l'ancien rôle ne revient pas.

        Un saut de plusieurs niveaux donne bien le palier franchi. ``baisse`` (XP fixée à la main,
        remise à zéro) retire aussi les paliers devenus trop hauts. Récompenses désactivées :
        rien n'est donné, mais une remise à zéro retire toujours ce qui n'est plus mérité."""
        actives = settings.get("level_rewards_enabled", True)
        if not actives and not baisse:
            return
        lignes = await self.bot.db.fetchall(
            "SELECT level, role_id FROM level_roles WHERE guild_id = ? ORDER BY level", (guild.id,))
        if not lignes:
            return
        if not guild.me.guild_permissions.manage_roles:
            logger.warning("Récompenses de niveau impossibles sur %s : permission Gérer les rôles manquante.", guild.id)
            return
        paliers = []
        for ligne in lignes:
            role = guild.get_role(ligne["role_id"])
            if role is None or role.id == guild.default_role.id or role.managed or role >= guild.me.top_role:
                logger.info("Récompense du niveau %s ignorée sur %s : rôle absent ou au-dessus de SentriX.",
                            ligne["level"], guild.id)
                continue
            paliers.append((int(ligne["level"]), role))
        # Suivi ici : le cache de discord.py n'apprend un rôle posé qu'un peu plus tard.
        portes = set(member.roles)
        level = await self._niveau_en_base(guild.id, member.id)
        while True:
            atteints = [role for palier, role in paliers if palier <= level]
            voulus = atteints if settings.get("level_keep_old_roles", False) else atteints[-1:]
            ajouter = [role for role in dict.fromkeys(voulus) if role not in portes] if actives else []
            retirer = [
                role for role in dict.fromkeys(role for palier, role in paliers if baisse or palier <= level)
                if role in portes and role not in (voulus if actives else atteints)
            ]
            try:
                if ajouter:
                    await member.add_roles(*ajouter, reason=f"Niveau {level} atteint")
                    portes.update(ajouter)
                if retirer:
                    await member.remove_roles(*retirer, reason=f"Récompenses ajustées au niveau {level}")
                    portes.difference_update(retirer)
            except discord.HTTPException as exc:
                logger.warning("Récompenses de niveau non appliquées à %s sur %s : %s", member.id, guild.id, exc)
                return
            actuel = await self._niveau_en_base(guild.id, member.id)
            if actuel == level:
                return
            baisse = baisse or actuel < level
            level = actuel

    async def _niveau_en_base(self, guild_id: int, user_id: int) -> int:
        ligne = await self.bot.db.get_level(guild_id, user_id)
        return int(ligne["level"]) if ligne else 0

    # -------------------------------------------------------------- Permissions d'affichage

    async def _can_view(self, ctx: commands.Context, target: discord.Member, settings: dict) -> bool:
        if target.id == ctx.author.id:
            return True
        if isinstance(ctx.author, discord.Member) and ctx.author.guild_permissions.administrator:
            return True
        from config import OWNER_IDS
        if ctx.author.id in OWNER_IDS:
            return True
        if await self.bot.db.is_bot_manager(ctx.guild.id, ctx.author.id):
            return True
        return bool(settings.get("allow_view_others", True))

    # -------------------------------------------------------------- Embeds centralisés

    async def _module_actif(self, guild_id: int, module: str) -> bool:
        """Source unique des états de modules pour toutes les surfaces de statistiques."""
        from cogs import setup_v2_core

        try:
            return await setup_v2_core.module_enabled(self.bot, guild_id, module)
        except Exception:
            logger.exception("Lecture de l'état du module %s impossible guild=%s", module, guild_id)
            return False

    async def _niveaux_actifs(self, guild_id: int) -> bool:
        return await self._module_actif(guild_id, "levels")

    async def _economie_active(self, guild_id: int) -> bool:
        return await self._module_actif(guild_id, "economy")

    @staticmethod
    def _next_role_text(stats: dict) -> str:
        """Texte du champ "🎭 Prochain rôle", identique partout (section 3 de la demande)."""
        if stats["next_level_role"]:
            return f"Niveau {stats['next_level_requirement']} → {stats['next_level_role'].mention}\nEncore {stats['remaining_levels']} niveau(x)."
        if stats["all_roles_obtained"]:
            return "Tous les paliers ont été atteints ●"
        return "Aucun palier configuré"

    async def build_stats_embed(self, guild: discord.Guild, member: discord.Member, settings_override: dict | None = None) -> discord.Embed:
        settings = settings_override or await self.bot.db.get_stats_settings(guild.id)
        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        levels_enabled = await self._niveaux_actifs(guild.id)
        economy_enabled = await self._economie_active(guild.id)
        eco_emoji = settings.get("economy_emoji", "🪙")
        e = discord.Embed(
            title=settings["title_stats"].format(display_name=member.display_name),
            description="Toutes les statistiques de ce membre sur le serveur.",
            color=settings["color"],
            timestamp=discord.utils.utcnow(),
        )
        e.set_thumbnail(url=member.display_avatar.url)
        if levels_enabled:
            e.add_field(name="📈 Niveau", value=str(stats['current_level']), inline=True)
            e.add_field(
                name="🏆 Classement",
                value=(f"#{stats['rank']}" if stats["is_ranked"] else "Non classé"),
                inline=True,
            )
        if settings.get("show_messages", True):
            e.add_field(name="💬 Messages", value=stats_service.format_number(stats["message_count"]), inline=True)
        if levels_enabled:
            e.add_field(
                name="✨ Progression",
                value=f"{stats_service.format_number(stats['current_level_xp'])}/{stats_service.format_number(stats['required_xp'])} XP — {stats['progress_pct']}%",
                inline=False,
            )
        if settings.get("show_voice", True):
            e.add_field(name="🔊 Temps vocal", value=stats_service.format_duration(stats["voice_time"]), inline=True)
        if economy_enabled and settings.get("show_economy", True):
            e.add_field(
                name="💰 Économie",
                value=(
                    f"Portefeuille : {stats_service.format_number(stats['wallet'])} {eco_emoji}\n"
                    f"Banque : {stats_service.format_number(stats['bank'])} 🏦\n"
                    f"Total : {stats_service.format_number(stats['total_money'])} {eco_emoji}"
                ),
                inline=True,
            )
        if settings.get("show_reputation", True):
            e.add_field(name="⭐ Réputation", value=_points(stats['reputation']), inline=True)
        if settings.get("show_join_date", True):
            e.add_field(
                name="📅 Membre depuis",
                value=f"<t:{int(stats['joined_at'].timestamp())}:D>" if stats["joined_at"] else "Inconnu",
                inline=True,
            )
        if levels_enabled and settings.get("show_next_role", True):
            e.add_field(name="🎭 Prochain rôle", value=self._next_role_text(stats), inline=False)
        e.set_footer(text=settings.get("footer", DEFAULT_STATS_SETTINGS["footer"]))
        return e

    async def build_activity_panneau(self, guild: discord.Guild, member: discord.Member, salon,
                                     periode: int, *, note: str = "") -> panels.Panneau:
        """Première page de /stats : activité sur 1, 7 et 14 jours, salons et graphique."""
        settings = await self.bot.db.get_stats_settings(guild.id)
        fiche = await self._activite().fiche(guild.id, member.id, periode)
        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        rangs = await stats_service.get_category_ranks(self.bot, guild.id, stats)
        nombre, duree = stats_service.format_number, stats_service.format_duration
        titre_periode = "aujourd'hui" if periode == 1 else f"{periode} derniers jours"

        dates = [panels.Ligne("Compte créé", discord.utils.format_dt(member.created_at, "D"))]
        if settings.get("show_join_date", True):
            dates.append(panels.Ligne(
                "Arrivée", discord.utils.format_dt(member.joined_at, "D") if member.joined_at else "Inconnue"))
        sections = [panels.Section("Dates", dates)]

        # (réglage, titre, colonne, format, rang sur la période, total, rang total)
        mesures = [
            ("show_messages", "Messages", 0, nombre, fiche["rang_messages"], stats["message_count"], rangs["message_rank"]),
            ("show_voice", "Vocal", 1, duree, fiche["rang_vocal"], stats["voice_time"], rangs["voice_rank"]),
        ]
        visibles = [m for m in mesures if settings.get(m[0], True)]
        for _, titre, i, forme, rang, total, rang_total in visibles:
            sections.append(panels.Section(titre, [
                *(panels.Ligne("Aujourd'hui" if p == 1 else f"{p} jours", forme(fiche["totaux"][p][i])) for p in PERIODES),
                panels.Ligne(f"Classement ({titre_periode})", f"#{rang}" if rang else "Non classé"),
                panels.Ligne("Depuis toujours", f"{forme(total)} · #{rang_total}" if total else forme(0)),
            ]))
            meilleurs = []
            for salon_id, valeurs in sorted(fiche["salons"].items(), key=lambda s: -s[1][i]):
                cible = guild.get_channel(salon_id)
                if valeurs[i] and cible is not None and salon_montrable(cible, salon):
                    meilleurs.append(panels.Ligne(cible.mention, forme(valeurs[i])))
                if len(meilleurs) == 3:
                    break
            if meilleurs:
                sections.append(panels.Section(f"Salons préférés : {titre.lower()} ({titre_periode})", meilleurs))

        sous_titre = member.mention + (f"\n-# {note}" if note else "")
        pied = "" if fiche["complet"] else f"Détail par jour suivi depuis le {fiche['suivi_depuis']:%d/%m/%Y}."
        panneau = panels.Panneau(
            titre=f"Statistiques de {member.display_name}", sous_titre=sous_titre, kind="brand",
            vignette=member.display_avatar.url, sections=sections, pied=pied, banniere=False,
            image="attachment://activite.png" if visibles else None,
        )
        if visibles:
            from cogs import language_runtime
            from utils.graphique_activite import dessiner

            anglais = language_runtime.cached_language(self.bot, guild.id) == language_runtime.LANG_EN
            image = await asyncio.to_thread(
                dessiner, fiche["jours"], periode, tuple(m[2] for m in visibles), anglais)
            panneau._local_game_animation = ("activite.png", image)
        return panneau

    async def build_level_embed(self, guild: discord.Guild, member: discord.Member) -> discord.Embed:
        settings = await self.bot.db.get_stats_settings(guild.id)
        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        if not await self._niveaux_actifs(guild.id):
            e = discord.Embed(
                title=f"📈 Niveau de {member.display_name}",
                description="Le système de niveaux est désactivé sur ce serveur.",
                color=settings["color"],
                timestamp=discord.utils.utcnow(),
            )
            e.set_thumbnail(url=member.display_avatar.url)
            e.set_footer(text=settings.get("footer", DEFAULT_STATS_SETTINGS["footer"]))
            return e
        remaining_xp = max(0, stats["required_xp"] - stats["current_level_xp"])
        e = discord.Embed(
            title=f"📈 Niveau de {member.display_name}",
            description=f"Encore **{stats_service.format_number(remaining_xp)} XP** avant le prochain niveau.",
            color=settings["color"],
            timestamp=discord.utils.utcnow(),
        )
        e.set_thumbnail(url=member.display_avatar.url)
        e.add_field(name="Niveau actuel", value=str(stats["current_level"]), inline=True)
        e.add_field(name="Classement", value=(f"#{stats['rank']}" if stats["is_ranked"] else "Non classé"), inline=True)
        e.add_field(name="XP", value=f"{stats_service.format_number(stats['current_level_xp'])}/{stats_service.format_number(stats['required_xp'])}", inline=True)
        e.add_field(name="Progression", value=f"{stats['progress_pct']}%", inline=False)
        e.add_field(name="🎭 Prochain rôle", value=self._next_role_text(stats), inline=False)
        e.set_footer(text=settings.get("footer", DEFAULT_STATS_SETTINGS["footer"]))
        return e

    async def build_level_panneau(self, guild: discord.Guild, member: discord.Member,
                                  *, consultant_id: int | None = None) -> panels.Panneau:
        """Fiche de niveau composée.

        build_level_embed reste : une vue qui rafraichit son message ne peut pas
        remplacer un embed par un panneau Components V2. Ce constructeur sert la
        commande, l'autre sert le panneau interactif.
        """
        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        nombre = stats_service.format_number
        restant = max(0, stats["required_xp"] - stats["current_level_xp"])

        progression = [
            panels.Ligne("Niveau", str(stats["current_level"])),
            panels.Ligne("XP", f"{nombre(stats['current_level_xp'])} / {nombre(stats['required_xp'])}"),
            panels.Ligne("Avancement", f"{stats['progress_pct']} %"),
            panels.Ligne("Restant", f"{nombre(restant)} XP"),
        ]

        # La barre est un repere visuel immediat, la ou un pourcentage demande un effort.
        # progress_bar rend un TUPLE (barre, pourcentage). L'affecter entier
        # faisait afficher `('▱▱▱▱▱▱...', 0)` dans +niveau : le repr Python brut,
        # visible par tous les membres. Le pourcentage est déjà rendu plus haut
        # via stats["progress_pct"], donc seule la barre est utile ici.
        barre, _pourcentage = stats_service.progress_bar(
            stats["current_level_xp"], stats["required_xp"], length=18,
        )

        activite = [
            panels.Ligne("Messages", nombre(stats.get("message_count", 0))),
            panels.Ligne(
                "Classement", f"#{stats['rank']}" if stats["is_ranked"] else "Non classé"
            ),
        ]
        if stats.get("voice_seconds"):
            activite.append(
                panels.Ligne("En vocal", stats_service.format_duration(stats["voice_seconds"]))
            )

        if not await self._niveaux_actifs(guild.id):
            return panels.Panneau(
                titre="SentriX — Niveau",
                sous_titre=f"{member.mention} · le système de niveaux est désactivé sur ce serveur.",
                kind="neutral",
                vignette=member.display_avatar.url,
                sections=[
                    panels.Section(
                        "Activité",
                        [panels.Ligne("Messages", nombre(stats.get("message_count", 0)))],
                    ),
                ],
                pied="SentriX • Niveaux désactivés",
            )

        sections = [
            panels.Section("Progression", progression, aligne=True),
            panels.Section("Avancement", texte=f"`{barre}`"),
            panels.Section("Activité", activite, aligne=True),
            panels.Section("Prochain rôle", [panels.Ligne("Palier", self._next_role_text(stats))]),
        ]

        sous_titre = (f"{member.mention} · niveau **{stats['current_level']}**, "
                      f"encore **{nombre(restant)} XP** avant le suivant")
        if consultant_id == member.id:
            # Sa propre fiche : ce qui a bougé depuis la dernière fois qu'il l'a vue.
            depuis = await self._depuis_dernier_coup_doeil(guild, member, stats)
            if depuis:
                sous_titre += f"\n-# {depuis}"

        return panels.Panneau(
            titre="SentriX — Niveau",
            sous_titre=sous_titre,
            kind="brand",
            vignette=member.display_avatar.url,
            sections=sections,
            pied="SentriX • Niveaux",
        )

    async def _depuis_dernier_coup_doeil(self, guild: discord.Guild, member: discord.Member, stats: dict) -> str:
        from utils import last_seen

        snapshot = {"xp": int(stats.get("total_xp") or 0), "level": int(stats.get("current_level") or 0)}
        if stats.get("is_ranked"):
            snapshot["rank"] = int(stats.get("rank") or 0)
        seen = await last_seen.remember(self.bot.db, guild.id, member.id, "level", snapshot)
        if seen is None:
            return ""
        try:
            from cogs import language_runtime

            english = await language_runtime.get_language(self.bot, guild.id) == language_runtime.LANG_EN
        except Exception:
            english = False
        deltas, seconds = seen
        return last_seen.sentence(last_seen.level_parts(deltas, english=english), seconds, english=english)

    async def _depuis_stats(self, guild: discord.Guild, member: discord.Member, settings: dict) -> str:
        from utils import last_seen

        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        snapshot = {
            "messages": int(stats.get("message_count") or 0), "xp": int(stats.get("total_xp") or 0),
            "level": int(stats.get("current_level") or 0), "money": int(stats.get("total_money") or 0),
            "voice": int(stats.get("voice_time") or 0), "rep": int(stats.get("reputation") or 0),
        }
        seen = await last_seen.remember(self.bot.db, guild.id, member.id, "stats", snapshot)
        if seen is None:
            return ""
        try:
            from cogs import language_runtime

            english = await language_runtime.get_language(self.bot, guild.id) == language_runtime.LANG_EN
        except Exception:
            english = False
        unit = settings.get("economy_emoji", "🪙")
        return last_seen.sentence(last_seen.stats_parts(seen[0], unit, english=english), seen[1], english=english)

    async def build_economy_embed(self, guild: discord.Guild, member: discord.Member) -> discord.Embed:
        settings = await self.bot.db.get_stats_settings(guild.id)
        if not await self._economie_active(guild.id):
            e = discord.Embed(
                title=f"Économie de {member.display_name}",
                description="Le module Économie n'est pas actif sur ce serveur.",
                color=settings["color"],
                timestamp=discord.utils.utcnow(),
            )
            e.set_thumbnail(url=member.display_avatar.url)
            return e
        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        ranks = await stats_service.get_category_ranks(self.bot, guild.id, stats)
        eco_emoji = settings.get("economy_emoji", "🪙")
        bal_row = await self.bot.db.get_balance(guild.id, member.id)
        last_daily = bal_row["last_daily"] if bal_row else 0
        inv_rows = await self.bot.db.fetchall(
            "SELECT item_name, quantity FROM inventory WHERE guild_id = ? AND user_id = ? ORDER BY quantity DESC LIMIT 5",
            (guild.id, member.id),
        )
        e = discord.Embed(title=f"💰 Économie de {member.display_name}", color=settings["color"], timestamp=discord.utils.utcnow())
        e.set_thumbnail(url=member.display_avatar.url)
        e.add_field(name="Portefeuille", value=f"{stats_service.format_number(stats['wallet'])} {eco_emoji}", inline=True)
        e.add_field(name="Banque", value=f"{stats_service.format_number(stats['bank'])} 🏦", inline=True)
        e.add_field(name="Total", value=f"{stats_service.format_number(stats['total_money'])} {eco_emoji}", inline=True)
        e.add_field(name="Classement économique", value=f"#{ranks['economy_rank']}", inline=True)
        e.add_field(
            name="Dernière récompense quotidienne",
            value=f"<t:{last_daily}:R>" if last_daily else "Jamais réclamée",
            inline=True,
        )
        items_text = "\n".join(f"• {r['item_name']} × {stats_service.format_number(r['quantity'])}" for r in inv_rows) or "Inventaire vide."
        e.add_field(name="Objets principaux", value=items_text, inline=False)
        e.set_footer(text=settings.get("footer", DEFAULT_STATS_SETTINGS["footer"]))
        return e

    async def build_ranks_embed(self, guild: discord.Guild, member: discord.Member) -> discord.Embed:
        settings = await self.bot.db.get_stats_settings(guild.id)
        stats = await stats_service.get_member_statistics(self.bot, guild, member)
        ranks = await stats_service.get_category_ranks(self.bot, guild.id, stats)
        e = discord.Embed(title=f"🏆 Classement de {member.display_name}", color=settings["color"], timestamp=discord.utils.utcnow())
        e.set_thumbnail(url=member.display_avatar.url)
        levels_enabled = await self._niveaux_actifs(guild.id)
        economy_enabled = await self._economie_active(guild.id)
        if levels_enabled:
            xp_rank_value = f"#{ranks['xp_rank']}" if stats["is_ranked"] else "Non classé"
            e.add_field(name="XP / Niveau", value=xp_rank_value, inline=True)
        e.add_field(name="Messages", value=f"#{ranks['message_rank']}", inline=True)
        e.add_field(name="Temps vocal", value=f"#{ranks['voice_rank']}", inline=True)
        if economy_enabled:
            e.add_field(name="Économie", value=f"#{ranks['economy_rank']}", inline=True)
        e.add_field(name="Réputation", value=f"#{ranks['reputation_rank']}", inline=True)
        e.set_footer(text=settings.get("footer", DEFAULT_STATS_SETTINGS["footer"]))
        return e

    # -------------------------------------------------------------- Commandes

    async def _send_stats(self, ctx: commands.Context, membre: discord.Member = None):
        # Correction : /stats enchaîne une dizaine de requêtes (get_member_statistics
        # interroge levels, message_counts, voice_totals, economy,
        # réputation, level_roles...). Sans defer(), Discord n'attend que 3 secondes avant
        # d'afficher "Cette interaction a échoué" à l'utilisateur — c'est très exactement
        # ce qui donnait l'impression que /stats et /level "ne se chargent pas" ou "prennent
        # trop de temps" : le bot répondait bien, mais souvent trop tard pour l'interaction
        # slash d'origine. defer() donne au bot jusqu'à 15 minutes pour répondre.
        if ctx.interaction:
            await ctx.defer()
        membre = membre or ctx.author
        settings = await self.bot.db.get_stats_settings(ctx.guild.id)
        try:
            if not await self._can_view(ctx, membre, settings):
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("La consultation des statistiques d'un autre membre est désactivée sur ce serveur.")))
            # Sa propre fiche : ce qui a bougé depuis la dernière fois qu'il l'a vue.
            depuis = await self._depuis_stats(ctx.guild, membre, settings) if membre.id == ctx.author.id else ""
            panneau = await self.build_activity_panneau(ctx.guild, membre, ctx.channel, 7, note=depuis or "")
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Impossible de récupérer les statistiques pour le moment (erreur Discord).')))
        except Exception:
            logger.exception("Fiche de statistiques impossible guild=%s user=%s", ctx.guild.id, membre.id)
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Une erreur est survenue en préparant ces statistiques.')))
        if settings.get("buttons_visible", True):
            view = StatsView(
                self,
                ctx.guild,
                membre,
                ctx.author.id,
                levels_enabled=await self._niveaux_actifs(ctx.guild.id),
                economy_enabled=await self._economie_active(ctx.guild.id),
                salon=ctx.channel,
            )
            msg = await panels.envoyer(ctx, panels.avec_composants(panneau, view))
            view.message = msg
        else:
            await panels.envoyer(ctx, panneau)

    @commands.hybrid_command(name="stats", description="Afficher le profil complet et les statistiques d'un membre.")
    @app_commands.describe(membre="Le membre visé (optionnel)")
    async def stats_cmd(self, ctx: commands.Context, membre: discord.Member = None):
        await self._send_stats(ctx, membre)

    # Ancien alias +me retiré : la carte de profil officielle est /outils profilecard.
    async def _legacy_me(self, ctx: commands.Context, membre: discord.Member = None):
        await self._send_stats(ctx, membre)

    async def _send_level(self, ctx: commands.Context, membre: discord.Member = None):
        # Même correction que _send_stats : plusieurs requêtes DB enchaînées, il faut
        # deferer avant que Discord ne considère l'interaction comme expirée.
        if ctx.interaction:
            await ctx.defer()
        membre = membre or ctx.author
        settings = await self.bot.db.get_stats_settings(ctx.guild.id)
        try:
            if not await self._can_view(ctx, membre, settings):
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("La consultation des statistiques d'un autre membre est désactivée sur ce serveur.")))
            panneau = await self.build_level_panneau(ctx.guild, membre, consultant_id=ctx.author.id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Impossible de récupérer le niveau pour le moment (erreur Discord).')))
        except Exception:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Une erreur est survenue en préparant ce niveau.')))
        await panels.envoyer(ctx, panneau)

    @commands.hybrid_command(name="level", description="Afficher votre niveau ou celui d'un membre.")
    @app_commands.describe(membre="Le membre visé (optionnel)")
    async def level_cmd(self, ctx: commands.Context, membre: discord.Member = None):
        await self._send_level(ctx, membre)

    @commands.hybrid_command(name="rank", description="Afficher votre niveau ou celui d'un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé (optionnel)")
    async def rank(self, ctx: commands.Context, membre: discord.Member = None):
        """Alias historique de /level — conservé pour ne rien casser côté utilisateurs."""
        await self._send_level(ctx, membre)

    @commands.hybrid_command(name="leaderboard-levels", description="Afficher le classement des niveaux.")
    async def leaderboard_levels(self, ctx: commands.Context):
        """Classement des niveaux, compose.

        L'ancien rendu etait une liste de dix lignes dans un seul bloc. Le podium
        se confondait avec le reste, et personne ne voyait sa propre position —
        la premiere chose qu'on cherche dans un classement.
        """
        if ctx.interaction:
            await ctx.defer()
        if not await self._niveaux_actifs(ctx.guild.id):
            return await panels.envoyer(
                ctx,
                panels.Panneau(
                    titre="SentriX — Classement des niveaux",
                    sous_titre="Le système de niveaux est désactivé sur ce serveur.",
                    kind="neutral",
                    sections=[],
                    pied="SentriX • Niveaux désactivés",
                ),
            )
        rows = await self.bot.db.fetchall(
            "SELECT * FROM levels WHERE guild_id = ? AND (level > 0 OR xp > 0) ORDER BY level DESC, xp DESC LIMIT 50",
            (ctx.guild.id,),
        )
        classement = []
        for row in rows:
            # Un membre absent du cache Discord n'a pas forcement quitte le serveur :
            # on l'affiche avec un identifiant de secours plutot que de le faire
            # disparaitre. On n'exclut que les bots confirmes.
            membre = ctx.guild.get_member(row["user_id"])
            if membre is not None and membre.bot:
                continue
            nom = membre.display_name if membre else f"Membre #{str(row['user_id'])[-5:]}"
            classement.append((row["user_id"], nom, int(row["level"]), int(row["xp"])))

        if not classement:
            return await panels.envoyer(
                ctx,
                panels.Panneau(
                    titre="SentriX — Classement des niveaux",
                    sous_titre="Personne n'a encore gagné d'XP sur ce serveur.",
                    kind="brand",
                    sections=[
                        panels.Section(
                            "Comment démarrer",
                            [
                                panels.Ligne("Écrivez", "L'XP se gagne en participant aux discussions"),
                                panels.Ligne("`+level`", "Voir votre progression"),
                            ],
                        )
                    ],
                    pied="SentriX • Niveaux",
                ),
            )

        nombre = stats_service.format_number
        # Même présentation que le classement économique : rang aligné, membre
        # mentionné sans notification, niveau puis XP.
        from cogs.economy import _rang

        top = [
            f"{_rang(i)} <@{uid}> · **Niv. {niveau}** · {nombre(xp)} XP"
            for i, (uid, _nom, niveau, xp) in enumerate(classement[:10], start=1)
        ]
        rank = next(
            (i for i, (uid, *_r) in enumerate(classement, start=1) if uid == ctx.author.id), None,
        )
        if rank is None:
            position = "Vous n'êtes pas encore classé."
        else:
            _uid, _name, level, xp = classement[rank - 1]
            position = f"**#{rank}** sur {len(classement)} · **Niv. {level}** · {nombre(xp)} XP"

        await panels.envoyer(
            ctx,
            panels.Panneau(
                titre="Classement des niveaux",
                sous_titre=f"{len(classement)} membre{'s' if len(classement) > 1 else ''}",
                kind="brand",
                sections=[
                    panels.Section("Top 10", texte="\n".join(top)),
                    panels.Section("Votre rang", texte=position),
                ],
                pied="",
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.hybrid_command(name="set-level-role", description="[Admin] Associer un rôle à un niveau.", with_app_command=False)
    @app_commands.describe(niveau="Le niveau requis", role="Le rôle à attribuer")
    @checks.is_owner_or_admin_for("configuration")
    async def set_level_role(self, ctx: commands.Context, niveau: int, role: discord.Role):
        await self.bot.db.execute(
            "INSERT INTO level_roles (guild_id, level, role_id) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, level) DO UPDATE SET role_id = excluded.role_id",
            (ctx.guild.id, niveau, role.id),
        )
        await journaliser(self.bot, ctx, "config_update", "🎖️ Rôle de niveau configuré", {
            "🎭 Rôle": f"{role.mention}\n`{role.id}`",
            "📈 Niveau": str(niveau),
        })
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'Le rôle {role.mention} sera attribué au niveau **{niveau}**.')))

    @commands.hybrid_command(name="remove-level-role", description="[Admin] Retirer l'association d'un rôle de niveau.", with_app_command=False)
    @app_commands.describe(niveau="Le niveau concerné")
    @checks.is_owner_or_admin_for("configuration")
    async def remove_level_role(self, ctx: commands.Context, niveau: int):
        await self.bot.db.execute("DELETE FROM level_roles WHERE guild_id = ? AND level = ?", (ctx.guild.id, niveau))
        await journaliser(self.bot, ctx, "config_update", "🎖️ Rôle de niveau retiré", {
            "📈 Niveau": str(niveau),
        })
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'Association de rôle retirée pour le niveau **{niveau}**.')))

    @commands.hybrid_command(name="level-roles", description="Lister les rôles de niveau configurés.", with_app_command=False)
    async def level_roles(self, ctx: commands.Context):
        rows = await self.bot.db.fetchall("SELECT * FROM level_roles WHERE guild_id = ? ORDER BY level ASC", (ctx.guild.id,))
        if not rows:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info('Aucun rôle de niveau configuré.')))
        lines = []
        for r in rows:
            role = ctx.guild.get_role(r["role_id"])
            lines.append(f"Niveau **{r['level']}** → {role.mention if role else 'Rôle supprimé'}")
        await panels.envoyer(ctx, panels.depuis_embed(embeds.neutral('🎖️ Rôles de niveau', '\n'.join(lines))))

    @commands.hybrid_command(name="set-xp", description="[Admin] Définir l'XP d'un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé", xp="La valeur d'XP")
    @checks.is_owner_or_admin_for("configuration")
    async def set_xp(self, ctx: commands.Context, membre: discord.Member, xp: int):
        if membre.bot:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("Un bot ne peut pas avoir d'XP.")))
        # 23/12/2026 : « XP à 0 » laissait au niveau 9. La valeur passait par un ajout, qui ne
        # fait jamais redescendre le niveau. C'est maintenant l'XP totale : 0 = niveau 0.
        xp = max(0, min(xp, levels_service.XP_TOTAL_MAX))
        _reste, level = await self.fixer_xp(ctx.guild, membre, xp)
        await journaliser(self.bot, ctx, "levels_xp_set", "✨ XP redéfinie par le staff", {
            "👤 Membre": f"{membre.mention}\n`{membre.id}`",
            "➡️ XP totale": f"{xp} (niveau {level})",
        })
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'XP totale de {membre.mention} : **{stats_service.format_number(xp)}**, soit le niveau **{level}**.')))

    @commands.hybrid_command(name="add-xp", description="[Admin] Ajouter de l'XP à un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé", xp="La quantité d'XP à ajouter")
    @checks.is_owner_or_admin_for("configuration")
    async def add_xp(self, ctx: commands.Context, membre: discord.Member, xp: int):
        if membre.bot:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("Un bot ne peut pas avoir d'XP.")))
        new_xp, level, leveled_up = await self._apply_xp_delta(ctx.guild.id, membre.id, xp)
        if leveled_up:
            await self._assign_level_role(
                ctx.guild, membre, await self.bot.db.get_stats_settings(ctx.guild.id))
        suffix = f" — passe au niveau **{level}** 🎉" if leveled_up else ""
        await journaliser(self.bot, ctx, "levels_xp_set", "✨ XP accordée par le staff", {
            "👤 Membre": f"{membre.mention}\n`{membre.id}`",
            "➕ Ajouté": str(xp),
            "➡️ Total": f"{new_xp} (niveau {level})",
        })
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'**{xp} XP** ajoutés à {membre.mention} (XP actuelle : {new_xp}, niveau {level}){suffix}.')))

    @commands.hybrid_command(name="reset-levels", description="[Admin] Réinitialiser les niveaux d'un membre, ou de tout le serveur.", with_app_command=False)
    @app_commands.describe(membre="Le membre à remettre à zéro (vide : tout le serveur)")
    @checks.is_owner_or_admin_for("configuration")
    async def reset_levels(self, ctx: commands.Context, membre: discord.Member = None):
        portee = f"le niveau et l'XP de {membre.display_name}" if membre else "tous les niveaux du serveur"
        if not await helpers.double_confirm_destructive(
            ctx,
            f"réinitialiser {portee}",
            detail="Les rôles de récompense seront retirés. L'économie et les autres rôles ne changent pas.",
        ):
            return
        await self.reinitialiser(ctx, membre)
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(
            f"{membre.mention} repart du niveau 0." if membre else
            "Tous les niveaux du serveur repartent de zéro. Les rôles de récompense sont en cours de retrait."
        )))

    async def fixer_xp(self, guild: discord.Guild, membre: discord.Member, total: int) -> tuple[int, int]:
        """XP totale d'un membre : niveau, classement et rôles de récompense suivent."""
        xp, level = await levels_service.set_total_xp(self.bot.db, self._xp_locks, guild.id, membre.id, total)
        stats_service.invalidate_rank_cache(self.bot, guild.id)
        await self._assign_level_role(
            guild, membre, await self.bot.db.get_stats_settings(guild.id), baisse=True)
        return xp, level

    async def reinitialiser(self, ctx, membre: discord.Member | None = None) -> None:
        """Remise à zéro, depuis Discord ou le dashboard (``ctx`` : ``guild`` et ``author``)."""
        guild = ctx.guild
        if membre is not None:
            await self.fixer_xp(guild, membre, 0)
        else:
            await levels_service.reset_guild(self.bot.db, self._xp_locks, guild.id)
            stats_service.invalidate_rank_cache(self.bot, guild.id)
            # Un appel Discord par membre : à part, pour ne pas bloquer la réponse.
            # shortcut: un redémarrage au milieu laisse des rôles, relancer la remise à zéro suffit.
            tache = asyncio.create_task(self._retirer_recompenses(guild))
            self._taches.add(tache)
            tache.add_done_callback(self._taches.discard)
        await journaliser(self.bot, ctx, "levels_xp_set", "💣 Niveaux réinitialisés", {
            "🗑️ Portée": f"{membre.mention}\n`{membre.id}`" if membre else "toute la progression XP du serveur",
        })

    async def _retirer_recompenses(self, guild: discord.Guild) -> None:
        settings = await self.bot.db.get_stats_settings(guild.id)
        lignes = await self.bot.db.fetchall("SELECT role_id FROM level_roles WHERE guild_id = ?", (guild.id,))
        roles = [role for role in (guild.get_role(ligne["role_id"]) for ligne in lignes) if role is not None]
        for membre in {m.id: m for role in roles for m in role.members}.values():
            await self._assign_level_role(guild, membre, settings, baisse=True)

    # ---------------------------------------------------------------- DIAGNOSTIC NIVEAUX

    async def _level_diagnosis(self, guild_id: int, user_id: int) -> dict:
        """Lecture SEULE — ne crée ni ne modifie jamais la ligne du membre. Utilisée par
        +levelcheck (affichage) et +levelrepair (pour savoir s'il y a réellement quelque
        chose à réparer avant de proposer une confirmation)."""
        row = await self.bot.db.fetchone(
            "SELECT * FROM levels WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        found = row is not None
        level = row["level"] if found else 0
        xp = row["xp"] if found else 0
        updated_at = row["updated_at"] if (found and "updated_at" in row.keys()) else 0
        needed = stats_service.xp_required_for_level(level)
        total_xp = stats_service.total_xp_for(level, xp)

        db_issues = []
        if xp < 0:
            db_issues.append("XP négative")
        if level < 0:
            db_issues.append("niveau négatif")
        if xp >= needed:
            db_issues.append(f"XP actuelle ({xp}) ≥ XP nécessaire ({needed}) pour ce niveau — le niveau aurait dû monter")
        db_coherent = found and not db_issues

        cache = getattr(self.bot, "_rank_cache", None)
        cached_entry = cache.get((guild_id, user_id)) if cache else None
        cache_coherent = True
        if cached_entry is not None and found:
            fresh_row = await self.bot.db.fetchone(
                "SELECT COUNT(*) AS n FROM levels WHERE guild_id = ? AND (level > ? OR (level = ? AND xp > ?))",
                (guild_id, level, level, xp),
            )
            fresh_rank = (fresh_row["n"] if fresh_row else 0) + 1
            cache_coherent = cached_entry[1] == fresh_rank

        return {
            "found": found, "level": level, "xp": xp, "needed": needed, "total_xp": total_xp,
            "updated_at": updated_at, "db_coherent": db_coherent, "db_issues": db_issues,
            "cache_coherent": cache_coherent,
        }

    @commands.hybrid_command(name="levelcheck", description="[Admin] Diagnostic en lecture seule du niveau d'un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre à diagnostiquer")
    @checks.is_owner_or_admin_for("configuration")
    async def levelcheck(self, ctx: commands.Context, membre: discord.Member):
        # Diagnostic pur : AUCUNE écriture, même pas ensure_level() (on ne veut pas créer
        # une ligne juste en la consultant — ça fausserait "ligne trouvée").
        diag = await self._level_diagnosis(ctx.guild.id, membre.id)
        # Fiche courte (02/11/2026) : le niveau et l'XP ; les détails techniques
        # n'apparaissent que s'il y a vraiment quelque chose à corriger.
        e = embeds.neutral("🔍 Diagnostic niveau", f"{membre.mention}")
        if not diag["found"]:
            e.description += "\nAucune XP gagnée sur ce serveur pour l'instant."
        e.add_field(name="Niveau", value=str(diag["level"]), inline=True)
        e.add_field(name="XP", value=(
            f"{stats_service.format_number(diag['xp'])} / {stats_service.format_number(diag['needed'])}"
        ), inline=True)
        e.add_field(name="XP totale", value=stats_service.format_number(diag["total_xp"]), inline=True)
        problemes = []
        if not diag["cache_coherent"]:
            problemes.append("Cache incohérent (corrigé automatiquement sous 20 s)")
        if diag["found"] and not diag["db_coherent"]:
            problemes.extend(diag["db_issues"])
        e.add_field(
            name="État",
            value=("⚠️ " + " ; ".join(problemes) + "\nRéparer : `+levelrepair @membre`.") if problemes else "● Cohérent",
            inline=False,
        )
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.hybrid_command(name="levelrepair", description="[Admin] Réparer une incohérence certaine du niveau d'un membre (après confirmation).", with_app_command=False)
    @app_commands.describe(membre="Le membre à réparer")
    @checks.is_owner_or_admin_for("configuration")
    async def levelrepair(self, ctx: commands.Context, membre: discord.Member):
        diag = await self._level_diagnosis(ctx.guild.id, membre.id)
        if not diag["found"]:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info('Aucune ligne de niveau pour ce membre — rien à réparer.')))
        if diag["db_coherent"]:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.success('Aucune incohérence détectée pour ce membre — rien à réparer.')))

        # Seule réparation possible : recalculer (niveau, xp du niveau) à partir de l'XP
        # TOTALE déjà accumulée (total_xp_for/calculate_level_from_total_xp), donc AUCUNE
        # perte d'XP — on ne fait que redistribuer le même total entre niveau et xp
        # relative. Jamais de remise à zéro.
        total_xp = diag["total_xp"]
        new_level, new_xp, _needed = stats_service.calculate_level_from_total_xp(total_xp)

        view = _LevelRepairConfirmView(author_id=ctx.author.id)
        preview = (
            f"**Avant** — niveau {diag['level']}, XP {stats_service.format_number(diag['xp'])} "
            f"(incohérence : {' ; '.join(diag['db_issues'])})\n"
            f"**Après** — niveau {new_level}, XP {stats_service.format_number(new_xp)}\n"
            f"XP totale conservée à l'identique : {stats_service.format_number(total_xp)}."
        )
        msg = await panels.envoyer(ctx, panels.avec_composants(panels.depuis_embed(embeds.warning(f'Confirmer la réparation du niveau de {membre.mention} ?\n\n{preview}')), view))
        view.message = msg
        await view.wait()
        if not view.confirmed:
            return
        await self.bot.db.execute(
            "UPDATE levels SET xp = ?, level = ?, updated_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_xp, new_level, now(), ctx.guild.id, membre.id),
        )
        stats_service.invalidate_rank_cache(self.bot, ctx.guild.id, membre.id)
        await self._assign_level_role(
            ctx.guild, membre, await self.bot.db.get_stats_settings(ctx.guild.id), baisse=True)
        try:
            await panels.editer(msg, panels.depuis_embed(embeds.success(f'Niveau de {membre.mention} réparé : niveau **{new_level}**, XP **{stats_service.format_number(new_xp)}** (XP totale conservée).')))
        except discord.HTTPException:
            pass

    # Ancien rendu conservé temporairement comme helper interne uniquement.
    # La commande publique +profile/+profil est supprimée ; le profil communautaire
    # public a été retiré au profit de /outils profilecard.
    async def _legacy_profile(self, ctx: commands.Context, membre: discord.Member = None):
        # Première commande migrée vers utils/design_system (Phase 2) : contrairement à
        # /stats et /level, /profile n'avait pas de couleur/footer pilotés par
        # +statsconfig — elle peut donc adopter le nouveau système sans rien casser de
        # déjà testé/approuvé. /stats et /level restent inchangées pour l'instant (voir
        # rapport de Phase 2 envoyé à Jayden).
        # Même correction que _send_stats/_send_level : get_member_statistics() enchaîne
        # une dizaine de requêtes, il faut deferer avant l'expiration à 3s de l'interaction.
        if ctx.interaction:
            await ctx.defer()
        membre = membre or ctx.author
        bio_row = await self.bot.db.fetchone(
            "SELECT * FROM profiles WHERE guild_id = ? AND user_id = ?", (ctx.guild.id, membre.id)
        )
        settings = await self.bot.db.get_stats_settings(ctx.guild.id)
        design = await self.bot.db.get_design_settings(ctx.guild.id)
        try:
            stats = await stats_service.get_member_statistics(self.bot, ctx.guild, membre)
        except Exception:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Une erreur est survenue en préparant ce profil.')))
        eco_emoji = settings.get("economy_emoji", "🪙")
        style = design_system.CATEGORY_STYLES["levels"]
        niveaux_actifs = await self._niveaux_actifs(ctx.guild.id)
        description = f"{membre.mention}"
        if niveaux_actifs:
            description += f" • Niveau **{stats['current_level']}**" + (
                f" • Rang **#{stats['rank']}**" if stats["is_ranked"] else " • Non classé"
            )
        e = design_system.create_embed(
            title=f"🪪 Profil de {membre.display_name}",
            description=description,
            colour=design.get("primary_color", style["colour"]),
            user=membre if design.get("show_avatars", True) else None,
            thumbnail=membre.display_avatar.url if design.get("show_avatars", True) else None,
            footer=design.get("footer"),
        )
        if niveaux_actifs:
            e.add_field(name="📈 Niveau", value=f"**{stats['current_level']}**", inline=True)
        e.add_field(name="💬 Messages", value=stats_service.format_number(stats["message_count"]), inline=True)
        e.add_field(name="🔊 Temps vocal", value=stats_service.format_duration(stats["voice_time"]), inline=True)
        if settings.get("show_economy", True):
            e.add_field(
                name="💰 Économie",
                value=(
                    f"Portefeuille : {stats_service.format_number(stats['wallet'])} {eco_emoji}\n"
                    f"Banque : {stats_service.format_number(stats['bank'])} 🏦\n"
                    f"Total : {stats_service.format_number(stats['total_money'])} {eco_emoji}"
                ),
                inline=True,
            )
        if settings.get("show_reputation", True):
            e.add_field(name="⭐ Réputation", value=_points(stats['reputation']), inline=True)
        e.add_field(name="📝 Bio", value=(bio_row["bio"] if bio_row and bio_row["bio"] else "Aucune bio définie."), inline=False)
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.hybrid_command(name="set-bio", description="Définir votre biographie de profil.", with_app_command=False)
    @app_commands.describe(texte="Votre biographie (200 caractères max)")
    async def set_bio(self, ctx: commands.Context, *, texte: str):
        texte = texte[:200]
        await self.bot.db.execute(
            "INSERT INTO profiles (guild_id, user_id, bio) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET bio = excluded.bio",
            (ctx.guild.id, ctx.author.id, texte),
        )
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success('Votre bio a été mise à jour.')))

    # -------------------------------------------------------------- Réputation

    @commands.hybrid_command(name="rep", description="Donner un point de réputation à un membre.")
    @app_commands.describe(membre="Le membre à qui donner un point de réputation", raison="Raison (optionnelle)")
    async def rep(self, ctx: commands.Context, membre: discord.Member, *, raison: str = ""):
        if membre.id == ctx.author.id:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Vous ne pouvez pas vous donner de la réputation à vous-même.')))
        if membre.bot:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Vous ne pouvez pas donner de la réputation à un bot.')))
        settings = await self.bot.db.get_stats_settings(ctx.guild.id)
        cooldown = settings.get("reputation_cooldown", 86400)
        try:
            ok, remaining = await self.bot.db.give_reputation(ctx.guild.id, ctx.author.id, membre.id, cooldown, raison[:200])
        except Exception:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Une erreur est survenue, réessayez.')))
        if not ok:
            h, m = remaining // 3600, (remaining % 3600) // 60
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.warning(f'Vous devez attendre encore **{h}h{m:02d}m** avant de redonner un point de réputation.')))
        total = await self.bot.db.get_reputation(ctx.guild.id, membre.id)
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'⭐ Vous avez donné un point de réputation à {membre.mention} (total : **{stats_service.format_number(total)}**).')))

    @commands.hybrid_command(name="reputation", description="Afficher la réputation d'un membre et votre temps d'attente.")
    @app_commands.describe(membre="Le membre visé (optionnel)")
    async def reputation_cmd(self, ctx: commands.Context, membre: discord.Member = None):
        membre = membre or ctx.author
        settings = await self.bot.db.get_stats_settings(ctx.guild.id)
        total = await self.bot.db.get_reputation(ctx.guild.id, membre.id)
        remaining = await self.bot.db.get_reputation_cooldown_remaining(ctx.guild.id, ctx.author.id, settings.get("reputation_cooldown", 86400))
        e = embeds.neutral(f"⭐ Réputation de {membre.display_name}", _points(total))
        if remaining > 0:
            h, m = remaining // 3600, (remaining % 3600) // 60
            e.add_field(name="Votre prochain +rep disponible dans", value=f"{h}h{m:02d}m", inline=False)
        else:
            e.add_field(name="Votre prochain +rep", value="Disponible maintenant", inline=False)
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.hybrid_command(name="repleaderboard", description="Afficher le classement de réputation.")
    async def repleaderboard(self, ctx: commands.Context):
        if ctx.interaction:
            await ctx.defer()
        rows = await self.bot.db.fetchall(
            "SELECT * FROM profiles WHERE guild_id = ? AND reputation > 0 ORDER BY reputation DESC LIMIT 15", (ctx.guild.id,)
        )
        if not rows:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info("Aucune donnée de réputation pour l'instant.")))
        lines = []
        rank = 0
        for r in rows:
            member = ctx.guild.get_member(r["user_id"])
            if member is not None and member.bot:
                continue
            name = member.display_name if member else f"Utilisateur {r['user_id']}"
            rank += 1
            if rank > 10:
                break
            lines.append(f"**{rank}.** {name} — {_points(r['reputation'])}")
        if not lines:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info("Aucune donnée de réputation pour l'instant.")))
        await panels.envoyer(ctx, panels.depuis_embed(embeds.neutral('⭐ Classement de réputation', '\n'.join(lines))))

    @commands.hybrid_command(name="repconfig", description="[Admin] Configurer le cooldown de réputation (en heures).", with_app_command=False)
    @app_commands.describe(heures="Nombre d'heures entre deux +rep")
    @checks.is_owner_or_admin_for("configuration")
    async def repconfig(self, ctx: commands.Context, heures: int):
        if heures <= 0:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Le cooldown doit être positif (en heures).')))
        await self.bot.db.set_stats_settings(ctx.guild.id, {"reputation_cooldown": heures * 3600})
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'Cooldown de réputation défini à **{heures}h**.')))

    @commands.hybrid_command(name="repadd", description="[Staff] Ajouter des points de réputation à un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé", nombre="Le nombre de points à ajouter", raison="Raison (optionnelle)")
    @checks.is_owner_or_admin_for("configuration")
    async def repadd(self, ctx: commands.Context, membre: discord.Member, nombre: int, *, raison: str = ""):
        if nombre <= 0:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Le nombre doit être positif.')))
        total = await self.bot.db.adjust_reputation(ctx.guild.id, ctx.author.id, membre.id, nombre, raison[:200] or "Ajout manuel (staff)")
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'**+{nombre}** réputation pour {membre.mention} (total : **{stats_service.format_number(total)}**).')))

    @commands.hybrid_command(name="repremove", description="[Staff] Retirer des points de réputation à un membre (abus).", with_app_command=False)
    @app_commands.describe(membre="Le membre visé", nombre="Le nombre de points à retirer", raison="Raison (optionnelle)")
    @checks.is_owner_or_admin_for("configuration")
    async def repremove(self, ctx: commands.Context, membre: discord.Member, nombre: int, *, raison: str = ""):
        if nombre <= 0:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Le nombre doit être positif.')))
        total = await self.bot.db.adjust_reputation(ctx.guild.id, ctx.author.id, membre.id, -nombre, raison[:200] or "Retrait manuel (staff, abus)")
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'**-{nombre}** réputation pour {membre.mention} (total : **{stats_service.format_number(total)}**).')))

    @commands.hybrid_command(name="represet", description="[Staff] Réinitialiser la réputation d'un membre à zéro.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé")
    @checks.is_owner_or_admin_for("configuration")
    async def represet(self, ctx: commands.Context, membre: discord.Member):
        await self.bot.db.reset_reputation(ctx.guild.id, ctx.author.id, membre.id)
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f'Réputation de {membre.mention} réinitialisée à **0**.')))

    @commands.hybrid_command(name="rephistory", description="[Staff] Afficher l'historique de réputation d'un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé")
    @checks.is_owner_or_admin_for("configuration")
    async def rephistory(self, ctx: commands.Context, membre: discord.Member):
        rows = await self.bot.db.get_reputation_history(ctx.guild.id, membre.id)
        if not rows:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info(f'Aucun historique de réputation pour {membre.display_name}.')))
        lines = []
        for r in rows:
            giver = ctx.guild.get_member(r["giver_id"])
            giver_name = giver.display_name if giver else f"Utilisateur {r['giver_id']}"
            sign = "+" if r["amount"] >= 0 else ""
            reason = f" — {r['reason']}" if r["reason"] else ""
            lines.append(f"<t:{r['created_at']}:R> **{sign}{r['amount']}** par {giver_name}{reason}")
        await panels.envoyer(ctx, panels.depuis_embed(embeds.neutral(f'📜 Historique de réputation de {membre.display_name}', '\n'.join(lines))))

    @commands.command(
        name="test-events",
        aliases=["test-evenements", "preview-events"],
        help="[Admin] Auto-configurer puis tester arrivée, départ et niveau sans modifier les données membre.",
    )
    @checks.is_owner_or_admin_for("configuration")
    async def test_events(self, ctx: commands.Context, niveau: int = 1):
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return await panels.envoyer(
                ctx,
                panels.depuis_embed(embeds.error("Cette commande doit être utilisée sur un serveur.")),
            )

        # La commande doit être utilisable sans repasser dans /setup :
        # si une destination manque (ou a été supprimée), le salon courant devient
        # la destination persistante. Aucun salon n'est créé et une config valide
        # déjà existante n'est jamais écrasée.
        fallback = ctx.channel
        if not isinstance(fallback, (discord.TextChannel, discord.Thread)):
            return await panels.envoyer(
                ctx,
                panels.depuis_embed(
                    embeds.warning("Lance cette commande dans un salon texte du serveur.")
                ),
            )

        me = ctx.guild.me
        if me is None:
            return await panels.envoyer(
                ctx,
                panels.depuis_embed(embeds.error("SentriX n’est pas disponible dans le cache du serveur.")),
            )
        perms = fallback.permissions_for(me)
        missing_perms = []
        if not perms.view_channel:
            missing_perms.append("Voir le salon")
        if not perms.send_messages:
            missing_perms.append("Envoyer des messages")
        if not perms.embed_links:
            missing_perms.append("Intégrer des liens")
        if not perms.attach_files:
            missing_perms.append("Joindre des fichiers")
        if missing_perms:
            return await panels.envoyer(
                ctx,
                panels.depuis_embed(
                    embeds.warning(
                        f"Il manque dans {fallback.mention} : **{', '.join(missing_perms)}**."
                    )
                ),
            )

        from cogs import setup_v2_completion, setup_v2_core

        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        configured = {}
        auto_configured = []

        for field, label in (
            ("welcome_channel", "Bienvenue"),
            ("goodbye_channel", "Départ"),
            ("level_channel", "Niveaux"),
        ):
            try:
                channel_id = conf[field] if conf else None
            except (KeyError, IndexError, TypeError):
                channel_id = None
            channel = ctx.guild.get_channel(int(channel_id)) if channel_id else None
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                await self.bot.db.set_guild_config(ctx.guild.id, field, fallback.id)
                channel = fallback
                auto_configured.append(label)
            configured[field] = channel

        # Pose uniquement les textes par défaut manquants. Une personnalisation existante
        # reste intacte, même quand la commande répare un salon supprimé.
        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        try:
            welcome_message = conf["welcome_message"] if conf else None
        except (KeyError, IndexError, TypeError):
            welcome_message = None
        if not str(welcome_message or "").strip():
            await self.bot.db.set_guild_config(
                ctx.guild.id,
                "welcome_message",
                setup_v2_completion.WELCOME_DEFAULT_TEXT,
            )
            auto_configured.append("message de bienvenue")

        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        try:
            goodbye_message = conf["goodbye_message"] if conf else None
        except (KeyError, IndexError, TypeError):
            goodbye_message = None
        if not str(goodbye_message or "").strip():
            await self.bot.db.set_guild_config(
                ctx.guild.id,
                "goodbye_message",
                setup_v2_completion.GOODBYE_DEFAULT_TEXT,
            )
            auto_configured.append("message de départ")

        # Même état pour le dashboard, +setup, les commandes + et les commandes /.
        for module in ("welcome", "goodbye", "levels"):
            await setup_v2_core.set_module_enabled(
                self.bot,
                ctx.guild.id,
                module,
                True,
                actor_id=ctx.author.id,
            )

        # Si aucune présentation n'existe encore, crée une seule configuration neutre
        # et cohérente pour arrivée/départ. Ne touche jamais à une présentation existante.
        # `welcome_presentation_v2` est créée paresseusement : dans
        # cogs/setup_v2_completion.py, CHAQUE accès appelle d'abord ensure_schema
        # (_welcome_presentation ligne 82, _save_welcome_presentation ligne 129).
        # Ce SELECT était le seul à s'en passer, et sur un serveur où aucune
        # présentation n'a jamais été enregistrée la table n'existe pas encore :
        # `sqlite3.OperationalError: no such table` faisait échouer la commande
        # entière avec une erreur technique SXR-CMD-0001.
        await setup_v2_completion.ensure_schema(self.bot)
        presentation_row = await self.bot.db.fetchone(
            "SELECT guild_id FROM welcome_presentation_v2 WHERE guild_id=?",
            (ctx.guild.id,),
        )
        if presentation_row is None:
            await setup_v2_completion._save_welcome_presentation(
                self.bot,
                ctx.guild.id,
                title=setup_v2_completion.WELCOME_DEFAULT_TITLE,
                show_avatar=True,
                show_member_count=True,
                actor_id=ctx.author.id,
                mode="embed",
                goodbye_mode="embed",
                ping=True,
                goodbye_ping=False,
            )
            auto_configured.append("présentation arrivée/départ")

        ok_welcome, welcome_result = await setup_v2_completion._send_welcome(
            self.bot, ctx.author, test=True
        )
        goodbye_channel = await setup_v2_completion._send_goodbye(
            self.bot, ctx.author, test=True
        )
        if not ok_welcome or goodbye_channel is None:
            detail = welcome_result if not ok_welcome else "Le test de départ n’a pas pu être envoyé."
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error(detail)))

        fake_level = max(1, min(int(niveau), 1_000_000))
        if not await self._send_level_announcement(
            configured["level_channel"],
            ctx.author,
            fake_level,
            ping=True,
        ):
            return await panels.envoyer(
                ctx,
                panels.depuis_embed(embeds.error("Le test de niveau a été refusé par Discord.")),
            )

        setup_note = (
            " Configuration automatique : " + ", ".join(auto_configured) + "."
            if auto_configured else
            " La configuration existante a été conservée."
        )
        # Journalisée UNIQUEMENT quand quelque chose a réellement été configuré :
        # sans auto-configuration, la commande n'envoie que des tests et ne change
        # rien, et une fiche dirait le contraire.
        if auto_configured:
            await journaliser(self.bot, ctx, "config_update", "⚙️ Configuration appliquée automatiquement", {
                "🔧 Réglages posés": ", ".join(auto_configured)[:1024],
                "📍 Destination": getattr(fallback, "mention", "—"),
            })
        await panels.envoyer(
            ctx,
            panels.depuis_embed(
                embeds.success(
                    "Tests envoyés : fausse arrivée, faux départ et fausse montée de niveau. "
                    "Aucune XP, aucun rôle et aucune donnée membre n’ont été modifiés."
                    + setup_note
                )
            ),
        )

    @commands.hybrid_command(name="voice-time", description="Afficher le temps passé en vocal par un membre.", with_app_command=False)
    @app_commands.describe(membre="Le membre visé (optionnel)")
    async def voice_time(self, ctx: commands.Context, membre: discord.Member = None):
        if ctx.interaction:
            await ctx.defer()
        membre = membre or ctx.author
        try:
            stats = await stats_service.get_member_statistics(self.bot, ctx.guild, membre)
        except Exception:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Impossible de récupérer le temps vocal pour le moment.')))
        await panels.envoyer(ctx, panels.depuis_embed(embeds.info(f"🔊 {membre.display_name} a passé **{stats_service.format_duration(stats['voice_time'])}** en vocal.")))

    async def _open_statsconfig(self, ctx: commands.Context, category: str = "appearance"):
        settings = await self.bot.db.get_stats_settings(ctx.guild.id)
        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        view = StatsConfigView(self, ctx.guild, ctx.author.id, settings)
        if conf and conf["xp_channel_disabled"]:
            view.pending["_xp_channel_disabled"] = conf["xp_channel_disabled"]
        view.pending["_level_channel"] = conf["level_channel"] if conf else None
        view.category = category
        view.rebuild_items()
        embed = view.build_summary_embed()
        msg = await panels.envoyer(ctx, panels.avec_composants(panels.depuis_embed(embed), view))
        view.message = msg

    @commands.hybrid_command(name="statsconfig", description="[Admin] Configurer l'apparence et le comportement de /stats et /level.", with_app_command=False)
    @checks.is_owner_or_admin_for("configuration")
    async def statsconfig(self, ctx: commands.Context):
        await self._open_statsconfig(ctx, "appearance")

    @commands.hybrid_command(name="levelroles", description="[Admin] Configurer les paliers de rôles de niveau.", with_app_command=False)
    @checks.is_owner_or_admin_for("configuration")
    async def levelroles(self, ctx: commands.Context):
        """Alias de +statsconfig ouvert directement sur la catégorie "Niveaux"."""
        await self._open_statsconfig(ctx, "levels")

    # -------------------------------------------------------------- Temps vocal

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or before.channel == after.channel:
            return
        settings = await self.bot.db.get_stats_settings(member.guild.id)
        # L'arrivée d'abord : un déplacement solde l'ancien salon en même temps.
        for salon in (after.channel, before.channel):
            if salon is not None:
                self._activite().suivre(salon, settings)


async def setup(bot: commands.Bot):
    await bot.add_cog(Levels(bot))

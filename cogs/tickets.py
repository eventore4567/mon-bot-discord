"""
Cog TICKETS — système entièrement piloté par Discord (v2).

Rien n'est écrit en dur : chaque serveur peut créer autant de panels et de types de
tickets qu'il veut, avec son propre embed (titre/description/couleur/image/miniature/
footer), ses propres types (nom/emoji/rôle staff/catégorie/format de nom/formulaire),
ses propres questions de formulaire, et ses propres boutons staff (activés/désactivés,
libellé/emoji/couleur/rôle autorisé). Tout est en base de données (tables ticket_panels_v2,
ticket_types, ticket_form_questions, ticket_button_settings) et survit aux redémarrages.

Commandes :
+ticketsetup — menu de configuration privé (hub avec boutons vers chaque section)
+ticketpanel create/edit/delete/list/preview/send/duplicate
+tickettype add/edit/remove/list
+ticketform add/edit/remove
+ticketconfig — réglages généraux (boutons staff, délai de suppression, transcript, notes)
+ticketlogs /ticketlimit /ticketautoclose — raccourcis rapides par type
+tickettranscript /ticketstats /ticket-reopen

Aucun accès n'est jamais donné à @everyone par erreur : chaque salon de ticket part
toujours de view_channel=False pour @everyone, quoi qu'il arrive.
"""

import asyncio
import json
import logging
import re
import time
import traceback

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs import language_runtime
from cogs.ticket_constants import (
    BUTTON_STYLE_NAMES,
    BUTTON_STYLES,
    CUSTOM_COMPONENT_EMOJI_RE,
    DEFAULT_BUTTON_STYLE,
    DEFAULT_ENABLED_BUTTONS,
    ICONES_STAFF,
    STAFF_BUTTONS,
    TEXT_STYLES,
)
from services.tickets import count_genuinely_open_tickets
from services import tickets as tickets_service
from services import ticket_transcript_html
from services import ticket_transcript_links
from services import ticket_panels_v3
from utils import embeds, checks, helpers, design_system
from utils import cluster, sentrix_emojis
from utils import sentrix_panels as sx_panels
from utils.ticket_panel_design import SlimTicketPanel
from database.db import now

# Logs techniques dédiés aux tickets (diagnostic de "L'application ne répond plus" :
# ne remplace pas les erreurs affichées au membre, juste une trace complète côté serveur
# pour retrouver précisément quelle interaction a échoué, avec quel custom_id, et combien
# de temps le traitement a pris avant/après la réponse à Discord).
logger = logging.getLogger("bot.tickets")

#: Référence forte sur les écritures de journal lancées en fond. Sans elle, le
#: ramasse-miettes peut annuler la tâche avant la fin : le journal disparaîtrait
#: sans la moindre trace, et personne ne saurait qu'il manque.
_TACHES_JOURNAL: set[asyncio.Task] = set()


def parse_component_emoji(value: str | None, bot=None):
    """Valide un emoji Unicode ou personnalisé Discord, animé ou non.

    Un texte libre placé dans `emoji=` fait refuser tout le composant par Discord avec
    l'erreur 50035. Les anciennes valeurs invalides sont donc ignorées proprement.
    """
    raw = (value or "").strip()
    if not raw:
        return None
    if CUSTOM_COMPONENT_EMOJI_RE.fullmatch(raw):
        emoji = discord.PartialEmoji.from_str(raw)
        if bot is not None and bot.get_emoji(emoji.id) is None:
            return None
        return emoji
    if len(raw) <= 16 and any(
        "\U0001F000" <= char <= "\U0001FAFF"
        or "\u2000" <= char <= "\u2BFF"
        or char in {"\uFE0F", "\u20E3"}
        for char in raw
    ):
        return raw
    return None


def default_button_settings() -> dict:
    return {
        key: {"enabled": key in DEFAULT_ENABLED_BUTTONS, "label": label, "emoji": emoji, "style": DEFAULT_BUTTON_STYLE, "role_id": None}
        for key, (label, emoji) in STAFF_BUTTONS.items()
    }


async def get_button_settings(bot, guild_id: int) -> dict:
    row = await bot.db.fetchone("SELECT config_json FROM ticket_button_settings WHERE guild_id = ?", (guild_id,))
    settings = default_button_settings()
    if row and row["config_json"]:
        try:
            saved = json.loads(row["config_json"])
            for key, cfg in saved.items():
                if key in settings:
                    settings[key].update(cfg)
        except (ValueError, TypeError):
            pass
    return settings


async def save_button_settings(bot, guild_id: int, settings: dict):
    await bot.db.execute(
        "INSERT INTO ticket_button_settings (guild_id, config_json) VALUES (?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET config_json = excluded.config_json",
        (guild_id, json.dumps(settings)),
    )


async def ask_close_reason(bot, guild_id: int) -> bool:
    """Préférence par serveur : demander un motif (oui par défaut)."""
    await bot.db.execute(
        "CREATE TABLE IF NOT EXISTS ticket_close_preferences "
        "(guild_id INTEGER PRIMARY KEY, ask_reason INTEGER NOT NULL DEFAULT 1)"
    )
    row = await bot.db.fetchone(
        "SELECT ask_reason FROM ticket_close_preferences WHERE guild_id=?", (int(guild_id),)
    )
    return row is None or bool(row["ask_reason"])


async def set_ask_close_reason(bot, guild_id: int, enabled: bool) -> None:
    await bot.db.execute(
        "CREATE TABLE IF NOT EXISTS ticket_close_preferences "
        "(guild_id INTEGER PRIMARY KEY, ask_reason INTEGER NOT NULL DEFAULT 1)"
    )
    await bot.db.execute(
        "INSERT INTO ticket_close_preferences (guild_id, ask_reason) VALUES (?, ?) "
        "ON CONFLICT(guild_id) DO UPDATE SET ask_reason=excluded.ask_reason",
        (int(guild_id), 1 if enabled else 0),
    )


def slugify_channel_name(text: str, fallback: str) -> str:
    text = re.sub(r"[^a-z0-9\-]+", "-", text.lower()).strip("-")
    return (text or fallback)[:90]


def format_channel_name(name_format: str, user: discord.abc.User, number: int) -> str:
    raw = (name_format or "ticket-{pseudo}").replace("{pseudo}", user.name).replace("{username}", user.name).replace("{numero}", str(number)).replace("{number}", str(number))
    return slugify_channel_name(raw, f"ticket-{number}")


# =============================================================================
# MODALS — chaque modal ne couvre qu'un petit groupe de champs (Discord limite un
# formulaire à 5 champs maximum), déclenchés depuis les boutons des vues d'édition.
# =============================================================================

class PanelTextModal(discord.ui.Modal, title="📝 Texte du panel"):
    def __init__(self, cog: "Tickets", panel):
        super().__init__()
        self.cog = cog
        self.panel_id = panel["id"]
        self.name = discord.ui.TextInput(label="Nom interne du panel", default=panel["name"], max_length=80, required=True)
        self.title_input = discord.ui.TextInput(label="Titre de l'embed", default=panel["title"], max_length=256, required=True)
        self.description = discord.ui.TextInput(
            label="Description", style=discord.TextStyle.paragraph, default=panel["description"], max_length=2000, required=True,
        )
        self.add_item(self.name)
        self.add_item(self.title_input)
        self.add_item(self.description)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.bot.db.execute(
            "UPDATE ticket_panels_v2 SET name = ?, title = ?, description = ? WHERE id = ?",
            (self.name.value, self.title_input.value, self.description.value, self.panel_id),
        )
        await sx_panels.editer(interaction.response, await self.cog.ecran_panneau(interaction.guild, self.panel_id, interaction.user.id))


class PanelMediaModal(discord.ui.Modal, title="🖼️ Image, miniature et couleur"):
    def __init__(self, cog: "Tickets", panel):
        super().__init__()
        self.cog = cog
        self.panel_id = panel["id"]
        self.color = discord.ui.TextInput(
            label="Couleur (hex, ex: 5865F2)", default=(f"{panel['color']:06X}" if panel["color"] else ""), required=False, max_length=6,
        )
        self.image = discord.ui.TextInput(label="URL de l'image", default=panel["image_url"] or "", required=False, max_length=300)
        self.thumbnail = discord.ui.TextInput(label="URL de la miniature", default=panel["thumbnail_url"] or "", required=False, max_length=300)
        self.footer = discord.ui.TextInput(label="Texte du footer", default=panel["footer_text"] or "", required=False, max_length=200)
        self.add_item(self.color)
        self.add_item(self.image)
        self.add_item(self.thumbnail)
        self.add_item(self.footer)

    async def on_submit(self, interaction: discord.Interaction):
        color_value = None
        raw = self.color.value.strip().lstrip("#")
        if raw:
            try:
                color_value = int(raw, 16)
            except ValueError:
                return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Couleur invalide — utilisez un code hexadécimal, ex: `5865F2`.')), ephemere=True)
        await self.cog.bot.db.execute(
            "UPDATE ticket_panels_v2 SET color = ?, image_url = ?, thumbnail_url = ?, footer_text = ? WHERE id = ?",
            (color_value, self.image.value or None, self.thumbnail.value or None, self.footer.value or None, self.panel_id),
        )
        await sx_panels.editer(interaction.response, await self.cog.ecran_panneau(interaction.guild, self.panel_id, interaction.user.id))


class PanelMaxModal(discord.ui.Modal, title="🔢 Limite de tickets par membre"):
    def __init__(self, cog: "Tickets", panel):
        super().__init__()
        self.cog = cog
        self.panel_id = panel["id"]
        self.max_input = discord.ui.TextInput(label="Tickets simultanés max par membre", default=str(panel["max_per_member"]), max_length=3)
        self.add_item(self.max_input)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.max_input.value.strip().isdigit():
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('La limite doit être un nombre entier compris entre 1 et 20.')), ephemere=True)
        maximum = int(self.max_input.value)
        if not 1 <= maximum <= 20:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('La limite doit être comprise entre 1 et 20 tickets simultanés par membre.')), ephemere=True)
        await self.cog.bot.db.execute(
            "UPDATE ticket_panels_v2 SET max_per_member = ? WHERE id = ?", (maximum, self.panel_id)
        )
        await sx_panels.editer(interaction.response, await self.cog.ecran_panneau(interaction.guild, self.panel_id, interaction.user.id))


def lire_types(texte: str) -> list[tuple[str, str | None]]:
    """« 💰 Achat » par ligne → [("Achat", "💰")]. Doublons et lignes vides ignorés."""
    trouves: dict[str, tuple[str, str | None]] = {}
    for ligne in str(texte or "").splitlines():
        ligne = ligne.strip().lstrip("-•* ").strip()
        tete, _, reste = ligne.partition(" ")
        perso = CUSTOM_COMPONENT_EMOJI_RE.fullmatch(tete) is not None
        # « L’aide » contient une apostrophe que parse_component_emoji prend pour un émoji.
        emoji = parse_component_emoji(tete) if perso or not any(c.isalpha() for c in tete) else None
        nom = (reste if emoji else ligne).strip()[:80]
        if nom:
            trouves.setdefault(nom.casefold(), (nom, str(emoji) if emoji else None))
    return list(trouves.values())


def _menu_salon(salon, genre: discord.ChannelType, *, requis: bool = False) -> discord.ui.ChannelSelect:
    return discord.ui.ChannelSelect(
        channel_types=[genre], required=requis, min_values=1 if requis else 0, max_values=1,
        default_values=[discord.SelectDefaultValue(id=salon.id, type=discord.SelectDefaultValueType.channel)] if salon else [],
    )


def _menu_role(role) -> discord.ui.RoleSelect:
    return discord.ui.RoleSelect(
        required=False, min_values=0, max_values=1,
        default_values=[discord.SelectDefaultValue(id=role.id, type=discord.SelectDefaultValueType.role)] if role else [],
    )


def _choisi(menu) -> int | None:
    return menu.values[0].id if menu.values else None


class NouveauPanneauModal(discord.ui.Modal, title="Nouveau panneau de tickets"):
    """Tout le panneau en un formulaire.

    23/12/2026 (Jayden : « créer un panel avec plusieurs choses, envie de mourir comme c'est
    dur »). Avant : un nom, puis pour CHAQUE type un formulaire et trois menus, avec un message
    de confirmation à chaque clic.
    """

    def __init__(self, cog: "Tickets", role=None, categorie=None, logs=None, exemples: str = ""):
        super().__init__()
        self.cog = cog
        self.types = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=1500,
            default=exemples or None, placeholder="🎫 Support",
        )
        self.salon = _menu_salon(None, discord.ChannelType.text, requis=True)
        self.role = _menu_role(role)
        self.categorie = _menu_salon(categorie, discord.ChannelType.category)
        self.logs = _menu_salon(logs, discord.ChannelType.text)
        for texte, aide, champ in (
            ("Types de tickets", "Un par ligne, 25 au plus. L'émoji est facultatif.", self.types),
            ("Salon où publier le panneau", None, self.salon),
            ("Rôle de l'équipe", "Il voit les tickets et il est prévenu. Vide : administrateurs seulement.", self.role),
            ("Catégorie des tickets", "Vide : la catégorie du salon choisi.", self.categorie),
            ("Salon des logs", "Facultatif.", self.logs),
        ):
            self.add_item(discord.ui.Label(text=texte, description=aide, component=champ))

    async def on_submit(self, interaction: discord.Interaction):
        if not lire_types(self.types.value):
            return await sx_panels.texte_court(interaction, "Écrivez au moins un type de ticket, par exemple « Support ».", ephemere=True)
        # Jusqu'à 25 types à écrire : on répond à Discord avant ses trois secondes.
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        salon_id = _choisi(self.salon)
        salon = guild.get_channel(salon_id)
        noms = {str(p["name"]).casefold() for p in await self.cog.bot.db.fetchall(
            "SELECT name FROM ticket_panels_v2 WHERE guild_id = ?", (guild.id,))}
        nom = next(n for n in ("Tickets", *(f"Tickets {i}" for i in range(2, len(noms) + 3))) if n.casefold() not in noms)
        panel_id = await self.cog.create_panel(guild.id, nom)
        await self.cog.bot.db.execute("UPDATE ticket_panels_v2 SET channel_id = ? WHERE id = ?", (salon_id, panel_id))
        refuses = await self.cog.ajouter_types(guild.id, panel_id, self.types.value)
        await self.cog.reglages_communs(
            panel_id, _choisi(self.role),
            _choisi(self.categorie) or getattr(salon, "category_id", None), _choisi(self.logs),
        )
        await sx_panels.envoyer(
            interaction.followup,
            await self.cog.ecran_panneau(guild, panel_id, interaction.user.id, refuses),
            ephemere=True,
        )


class ReglagesCommunsModal(discord.ui.Modal, title="Équipe, catégorie et logs"):
    def __init__(self, cog: "Tickets", panel_id: int, role=None, categorie=None, logs=None):
        super().__init__()
        self.cog, self.panel_id = cog, panel_id
        self.role = _menu_role(role)
        self.categorie = _menu_salon(categorie, discord.ChannelType.category)
        self.logs = _menu_salon(logs, discord.ChannelType.text)
        for texte, champ in (("Rôle de l'équipe", self.role), ("Catégorie des tickets", self.categorie), ("Salon des logs", self.logs)):
            self.add_item(discord.ui.Label(
                text=texte, description="Pour tous les types du panneau. Vide : rien ne change.", component=champ))

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.reglages_communs(self.panel_id, _choisi(self.role), _choisi(self.categorie), _choisi(self.logs))
        await sx_panels.editer(interaction.response, await self.cog.ecran_panneau(interaction.guild, self.panel_id, interaction.user.id))


class PanelAddTypeModal(discord.ui.Modal, title="Ajouter des types de tickets"):
    """Ajoute un ou plusieurs types depuis l'éditeur du panneau, avec ses réglages communs."""

    def __init__(self, cog: "Tickets", panel_id: int, guild_id: int):
        super().__init__()
        self.cog = cog
        self.panel_id = panel_id
        self.guild_id = guild_id
        self.types = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=1500, placeholder="💰 Achat")
        self.add_item(discord.ui.Label(
            text="Types à ajouter", description="Un par ligne. L'émoji est facultatif.", component=self.types))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        refuses = await self.cog.ajouter_types(self.guild_id, self.panel_id, self.types.value)
        await sx_panels.editer(interaction, await self.cog.ecran_panneau(interaction.guild, self.panel_id, interaction.user.id, refuses))


class TypeTextModal(discord.ui.Modal, title="📝 Type de ticket — Texte"):
    def __init__(self, cog: "Tickets", ticket_type):
        super().__init__()
        self.cog = cog
        self.type_id = ticket_type["id"]
        self.name = discord.ui.TextInput(label="Nom du type (ex: Support)", default=ticket_type["name"], max_length=80)
        self.description = discord.ui.TextInput(label="Description courte", default=ticket_type["description"] or "", required=False, max_length=150)
        self.emoji = discord.ui.TextInput(label="Emoji Unicode ou personnalisé", default=ticket_type["emoji"] or "", required=False, max_length=100)
        self.button_label = discord.ui.TextInput(label="Texte du bouton/option", default=ticket_type["button_label"] or "", required=False, max_length=80)
        self.name_format = discord.ui.TextInput(
            label="Format du nom de salon ({pseudo}/{numero})", default=ticket_type["name_format"], max_length=90,
        )
        self.add_item(self.name)
        self.add_item(self.description)
        self.add_item(self.emoji)
        self.add_item(self.button_label)
        self.add_item(self.name_format)

    async def on_submit(self, interaction: discord.Interaction):
        raw_emoji = self.emoji.value.strip()
        emoji = parse_component_emoji(raw_emoji, interaction.client)
        if raw_emoji and emoji is None:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('L’emoji indiqué n’est pas utilisable par le bot. Collez un emoji Unicode, ou un emoji personnalisé Discord complet comme `<:nom:id>` ou `<a:nom:id>`.')), ephemere=True)
        await self.cog.bot.db.execute(
            "UPDATE ticket_types SET name = ?, description = ?, emoji = ?, button_label = ?, name_format = ? WHERE id = ?",
            (self.name.value.strip(), self.description.value, str(emoji) if emoji else None, self.button_label.value, self.name_format.value, self.type_id),
        )
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success('Le type de ticket a été mis à jour. Le prochain envoi du panel utilisera ces réglages.')), ephemere=True)


class TypeOpenMessageModal(discord.ui.Modal, title="💬 Message d'ouverture"):
    def __init__(self, cog: "Tickets", ticket_type):
        super().__init__()
        self.cog = cog
        self.type_id = ticket_type["id"]
        self.message = discord.ui.TextInput(
            label="Message envoyé à l'ouverture du ticket", style=discord.TextStyle.paragraph,
            default=ticket_type["open_message"] or "", required=False, max_length=1000,
        )
        self.add_item(self.message)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.bot.db.execute("UPDATE ticket_types SET open_message = ? WHERE id = ?", (self.message.value, self.type_id))
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success("Message d'ouverture mis à jour.")), ephemere=True)


class TypeNumbersModal(discord.ui.Modal, title="🔢 Limites du type de ticket"):
    def __init__(self, cog: "Tickets", ticket_type):
        super().__init__()
        self.cog = cog
        self.type_id = ticket_type["id"]
        self.max_per_member = discord.ui.TextInput(label="Tickets simultanés max par membre", default=str(ticket_type["max_per_member"]), max_length=3)
        self.autoclose = discord.ui.TextInput(
            label="Fermeture auto après (heures, 0 = désactivé)", default=str(ticket_type["autoclose_hours"]), max_length=4,
        )
        self.add_item(self.max_per_member)
        self.add_item(self.autoclose)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.max_per_member.value.strip().isdigit() or not self.autoclose.value.strip().isdigit():
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Les deux champs doivent contenir des nombres entiers, sans lettre ni symbole.')), ephemere=True)
        maximum = int(self.max_per_member.value)
        autoclose = int(self.autoclose.value)
        if not 1 <= maximum <= 20:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('La limite doit être comprise entre 1 et 20 tickets simultanés par membre.')), ephemere=True)
        if not 0 <= autoclose <= 720:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('La fermeture automatique doit être comprise entre 0 et 720 heures. Utilisez 0 pour la désactiver.')), ephemere=True)
        await self.cog.bot.db.execute(
            "UPDATE ticket_types SET max_per_member = ?, autoclose_hours = ? WHERE id = ?",
            (maximum, autoclose, self.type_id),
        )
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Limites enregistrées : **{maximum}** ticket(s) maximum par membre, fermeture automatique ' + (f'après **{autoclose} h**.' if autoclose else 'désactivée.'))), ephemere=True)


class FormQuestionModal(discord.ui.Modal, title="📋 Question du formulaire"):
    def __init__(self, cog: "Tickets", type_id: int, question=None):
        super().__init__()
        self.cog = cog
        self.type_id = type_id
        self.question_id = question["id"] if question else None
        self.label = discord.ui.TextInput(label="Intitulé de la question", default=question["label"] if question else "", max_length=45)
        self.placeholder = discord.ui.TextInput(
            label="Exemple / placeholder", default=(question["placeholder"] if question else ""), required=False, max_length=100,
        )
        self.style = discord.ui.TextInput(
            label="Style : court ou long", default=(question["style"] if question else "court"), max_length=5,
        )
        self.required = discord.ui.TextInput(
            label="Obligatoire ? (oui/non)", default=("oui" if (not question or question["required"]) else "non"), max_length=3,
        )
        self.lengths = discord.ui.TextInput(
            label="Longueur min-max (ex: 0-500)",
            default=(f"{question['min_length']}-{question['max_length']}" if question else "0-500"), max_length=10,
        )
        self.add_item(self.label)
        self.add_item(self.placeholder)
        self.add_item(self.style)
        self.add_item(self.required)
        self.add_item(self.lengths)

    async def on_submit(self, interaction: discord.Interaction):
        style = self.style.value.strip().lower()
        if style not in TEXT_STYLES:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Le style doit être `court` ou `long`.')), ephemere=True)
        required = self.required.value.strip().lower() in ("oui", "yes", "o", "y", "true", "1")
        m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", self.lengths.value)
        if not m:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Longueur invalide — format attendu : `min-max`, ex: `0-500`.')), ephemere=True)
        min_len, max_len = int(m.group(1)), int(m.group(2))
        if max_len < min_len or max_len > 4000 or max_len == 0:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('La longueur max doit être supérieure à 0, à la longueur min, et ≤ 4000.')), ephemere=True)

        if self.question_id:
            await self.cog.bot.db.execute(
                "UPDATE ticket_form_questions SET label=?, placeholder=?, style=?, required=?, min_length=?, max_length=? WHERE id=?",
                (self.label.value, self.placeholder.value, style, int(required), min_len, max_len, self.question_id),
            )
            msg = "Question mise à jour."
        else:
            count = await self.cog.bot.db.fetchone("SELECT COUNT(*) c FROM ticket_form_questions WHERE ticket_type_id = ?", (self.type_id,))
            if count["c"] >= 5:
                return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Un formulaire Discord ne peut pas dépasser **5 questions** (limite native des formulaires).')), ephemere=True)
            await self.cog.bot.db.execute(
                "INSERT INTO ticket_form_questions (ticket_type_id, position, label, placeholder, style, required, min_length, max_length) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (self.type_id, count["c"], self.label.value, self.placeholder.value, style, int(required), min_len, max_len),
            )
            await self.cog.bot.db.execute("UPDATE ticket_types SET use_form = 1 WHERE id = ?", (self.type_id,))
            msg = "Question ajoutée au formulaire."
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(msg)), ephemere=True)


class ButtonCustomizeModal(discord.ui.Modal, title="🔘 Personnaliser le bouton"):
    def __init__(self, cog: "Tickets", guild_id: int, key: str, cfg: dict, default_label: str, default_emoji: str):
        super().__init__()
        self.cog = cog
        self.guild_id = guild_id
        self.key = key
        self.label = discord.ui.TextInput(label="Libellé du bouton", default=cfg.get("label") or default_label, max_length=80)
        self.emoji = discord.ui.TextInput(label="Emoji Unicode ou personnalisé", default=cfg.get("emoji") or default_emoji, required=False, max_length=100)
        self.style = discord.ui.TextInput(
            label=f"Couleur ({'/'.join(BUTTON_STYLE_NAMES)})", default=cfg.get("style", DEFAULT_BUTTON_STYLE), max_length=5,
        )
        self.add_item(self.label)
        self.add_item(self.emoji)
        self.add_item(self.style)

    async def on_submit(self, interaction: discord.Interaction):
        style = self.style.value.strip().lower()
        if style not in BUTTON_STYLES:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error(f"Couleur invalide — choisissez parmi : {', '.join(BUTTON_STYLE_NAMES)}.")), ephemere=True)
        raw_emoji = self.emoji.value.strip()
        emoji = parse_component_emoji(raw_emoji, interaction.client)
        if raw_emoji and emoji is None:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('L’emoji indiqué n’est pas utilisable par le bot. Utilisez un emoji Unicode ou collez un emoji Discord complet, animé ou non.')), ephemere=True)
        settings = await get_button_settings(self.cog.bot, self.guild_id)
        settings[self.key]["label"] = self.label.value.strip()
        settings[self.key]["emoji"] = str(emoji) if emoji else None
        settings[self.key]["style"] = style
        await save_button_settings(self.cog.bot, self.guild_id, settings)
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Bouton **{self.label.value}** mis à jour.')), ephemere=True)


class CloseReasonModal(discord.ui.Modal, title="🔒 Fermer le ticket"):
    def __init__(self, cog: "Tickets", ticket_id: int):
        super().__init__()
        self.cog = cog
        self.ticket_id = ticket_id
        self.reason = discord.ui.TextInput(
            label="Motif de fermeture (recommandé)",
            placeholder="Ex. : demande résolue, assistance terminée",
            style=discord.TextStyle.paragraph, required=False, max_length=500,
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        # La confirmation de clôture concerne uniquement l'auteur de l'action.
        # Une réponse différée publique était laissée « en chargement » car
        # le gestionnaire n'envoyait pas d'accusé de fermeture.
        await interaction.response.defer(ephemeral=True)
        await self.cog.close_ticket(interaction, self.ticket_id, self.reason.value or "Non précisée")


class TicketNoteModal(discord.ui.Modal, title="📝 Note interne"):
    def __init__(self, cog: "Tickets", ticket_id: int):
        super().__init__()
        self.cog = cog
        self.ticket_id = ticket_id
        self.note = discord.ui.TextInput(label="Contenu de la note (invisible pour le membre)", style=discord.TextStyle.paragraph, max_length=1000)
        self.add_item(self.note)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.bot.db.execute(
            "INSERT INTO ticket_notes (ticket_id, author_id, note, timestamp) VALUES (?, ?, ?, ?)",
            (self.ticket_id, interaction.user.id, self.note.value, now()),
        )
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success('📝 Note interne enregistrée (invisible pour le membre).')), ephemere=True)
        # Le journal enregistre QU'UNE note a été prise et par qui, jamais son
        # contenu : une note interne est invisible du membre par construction,
        # la recopier dans un salon de logs annulerait exactement cela.
        await tickets_service.journaliser_evenement(
            self.cog.bot, interaction.guild, "ticket_note",
            ticket_id=self.ticket_id, channel=interaction.channel,
            acteur=interaction.user,
            extra={"✍️ Longueur": f"{len(self.note.value)} caractères"},
        )


class TicketRenameModal(discord.ui.Modal, title="✏️ Renommer le ticket"):
    def __init__(self, cog: "Tickets", channel: discord.TextChannel):
        super().__init__()
        self.cog = cog
        self.channel = channel
        self.new_name = discord.ui.TextInput(label="Nouveau nom du salon", default=channel.name, max_length=90)
        self.add_item(self.new_name)

    async def on_submit(self, interaction: discord.Interaction):
        ancien_nom = self.channel.name
        name = slugify_channel_name(self.new_name.value, ancien_nom)
        if name == ancien_nom:
            return await sx_panels.envoyer(
                interaction.response,
                sx_panels.depuis_embed(embeds.info(f'Le salon porte déjà le nom **{name}**.')),
                ephemere=True,
            )
        try:
            await self.channel.edit(name=name)
        except discord.Forbidden:
            return await sx_panels.envoyer(
                interaction.response,
                sx_panels.depuis_embed(embeds.error(
                    "SentriX n'a pas la permission **Gérer les salons** sur ce ticket."
                )),
                ephemere=True,
            )
        except discord.HTTPException as e:
            # Discord limite les renommages de salon à 2 par 10 minutes. Le
            # troisième attend longtemps puis échoue : sans ce message, le staff
            # voit l'erreur générique de Discord et croit le bouton cassé.
            logger.warning(
                "Renommage de ticket refusé guild=%s channel=%s : %s",
                getattr(interaction.guild, "id", None), self.channel.id, e,
            )
            return await sx_panels.envoyer(
                interaction.response,
                sx_panels.depuis_embed(embeds.error(
                    "Discord a refusé le renommage. Un salon ne peut être renommé que "
                    "**2 fois par 10 minutes** — réessayez un peu plus tard."
                )),
                ephemere=True,
            )
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Salon renommé en **{name}**.')), ephemere=True)
        ticket = await self.cog.get_ticket_by_channel(self.channel.id)
        await tickets_service.journaliser_evenement(
            self.cog.bot, interaction.guild, "ticket_rename",
            ticket_id=(ticket["id"] if ticket else None), channel=self.channel,
            acteur=interaction.user,
            # L'ancien nom doit être capturé AVANT channel.edit() : après, il
            # n'existe plus nulle part et le journal ne pourrait dire que le
            # nouveau, ce qui rend le renommage intraçable.
            # Nom BRUT, sans backticks : compact_fields encadre déjà « Avant »
            # et « Après » dans un bloc de code, et les backticks s'affichaient
            # alors à l'intérieur du bloc. Le bloc de code est le bon rendu ici —
            # il ne s'interprète pas, et un espace en fin de nom se voit.
            extra={"📛 Avant": ancien_nom, "🏷️ Après": name},
        )


# =============================================================================
# VUES — panel d'ouverture, contrôle du ticket, éditeurs de panel/type, hub /ticketsetup
# =============================================================================

#: Un émoji parlant par catégorie quand l'admin a gardé le 🎫 par défaut
#: (Jayden, 22/10/2026 : « ticket plus premium »). Un émoji choisi reste prioritaire.
_EMOJIS_DE_CATEGORIE: tuple[tuple[tuple[str, ...], str], ...] = (
    (("signal", "report", "plainte", "abus"), "🚨"),
    (("partenar", "partner", "collab"), "🤝"),
    (("achat", "commande", "boutique", "shop", "payer", "paiement", "order"), "🛒"),
    (("rembours", "refund"), "💸"),
    (("candidat", "recrut", "postul", "staff", "apply"), "📝"),
    (("bug", "erreur", "probl", "technique"), "🐛"),
    (("question", "aide", "help", "support", "info"), "❓"),
    (("unban", "débann", "deban", "appel", "contest", "sanction"), "⚖️"),
    (("giveaway", "concours", "lot", "gain", "récompense"), "🎁"),
    (("event", "évén", "tournoi"), "🎉"),
)


def emoji_de_categorie(nom: object, emoji: object) -> str:
    """L'émoji de la catégorie : celui choisi par l'admin, sinon un émoji d'après le nom."""
    choisi = str(emoji or "").strip()
    if choisi and choisi != "🎫":
        return choisi
    texte = str(nom or "").casefold()
    for mots, rendu in _EMOJIS_DE_CATEGORIE:
        if any(mot in texte for mot in mots):
            return rendu
    return "🎫"


def emoji_du_type(ticket_type, bot=None):
    """L'emoji affiché à côté du type : celui choisi s'il est utilisable, sinon d'après le nom."""
    nom = ticket_type["name"]
    return (sentrix_emojis.emoji_choisi(emoji_de_categorie(nom, ticket_type["emoji"]), bot)
            or sentrix_emojis.emoji_choisi(emoji_de_categorie(nom, None)))


class TicketOpenSelect(discord.ui.Select):
    def __init__(self, panel_id: int, types: list, language: str = language_runtime.LANG_FR, bot=None):
        options = [
            discord.SelectOption(
                label=(t["name"] or "Ticket")[:100], value=str(t["id"]),
                emoji=emoji_du_type(t, bot),
                description=(t["description"] or "")[:100] or None,
            )
            for t in types[:25]
        ]
        super().__init__(
            placeholder=(
                "Choose a category" if language == language_runtime.LANG_EN
                else "Choisir une catégorie"
            ),
            options=options, custom_id=f"ticket_open_select:{panel_id}", min_values=1, max_values=1,
        )

    async def callback(self, interaction: discord.Interaction):
        cog: "Tickets" = interaction.client.get_cog("Tickets")
        await cog.start_ticket_flow(interaction, int(self.values[0]))


class TicketOpenButton(discord.ui.Button):
    def __init__(self, ticket_type, bot=None):
        style = BUTTON_STYLES.get(ticket_type["button_style"], discord.ButtonStyle.primary)
        label = (ticket_type["button_label"] or ticket_type["name"] or "Ticket")[:80]
        super().__init__(label=label, emoji=emoji_du_type(ticket_type, bot),
                         style=style, custom_id=f"ticket_open_btn:{ticket_type['id']}")
        self.ticket_type_id = ticket_type["id"]

    async def callback(self, interaction: discord.Interaction):
        cog: "Tickets" = interaction.client.get_cog("Tickets")
        await cog.start_ticket_flow(interaction, self.ticket_type_id)


class TicketPanelView(discord.ui.View):
    """Vue affichée dans le panel envoyé aux membres. Reconstruite dynamiquement depuis la
    base de données à chaque envoi ET après chaque redémarrage (Tickets.restore_panel_views),
    donc toujours à jour avec les types de tickets réellement configurés."""

    def __init__(self, panel, types: list, language: str = language_runtime.LANG_FR, bot=None):
        super().__init__(timeout=None)
        if not types:
            return
        if panel["style"] == "button":
            for t in types[:25]:
                self.add_item(TicketOpenButton(t, bot))
        else:
            self.add_item(TicketOpenSelect(panel["id"], types, language, bot))


def _emoji_du_bouton(key: str, cfg: dict, default_emoji: str, bot=None):
    """Emoji d'un bouton staff, par ordre de priorité.

    1. l'emoji que le serveur a RÉELLEMENT choisi — c'est-à-dire différent du
       défaut, puisque le défaut est matérialisé dans la configuration ;
    2. l'icône SentriX de l'action ;
    3. l'emoji Unicode historique, pour que le bouton reste identique à
       aujourd'hui tant que les icônes ne sont pas téléversées.
    """
    choisi = str(cfg.get("emoji") or "").strip()
    if choisi and choisi != str(default_emoji or "").strip():
        if (rendu := sentrix_emojis.emoji_choisi(choisi, bot)) is not None:
            return rendu
    return _icone_staff(key) or parse_component_emoji(default_emoji)


def _icone_staff(key: str):
    """Icône SentriX de cette action, ou ``None`` si elle n'est pas disponible.

    ``None`` est un repli correct : l'appelant retombe alors sur l'emoji
    Unicode historique, et le bouton reste exactement celui d'aujourd'hui.
    """
    from utils.sentrix_emojis import partiel

    nom = ICONES_STAFF.get(str(key or ""))
    return partiel(nom) if nom else None


class TicketControlButton(discord.ui.Button):
    def __init__(self, key: str, cfg: dict, default_label: str, default_emoji: str, row: int = 0, bot=None):
        # Les deux actions principales restent visibles : prise en charge et
        # fermeture. Tout le reste passe par le menu « Actions staff… ».
        style = BUTTON_STYLES.get(
            cfg.get("style", DEFAULT_BUTTON_STYLE),
            discord.ButtonStyle.primary,
        )
        if key == "close":
            style = discord.ButtonStyle.danger
        elif key == "claim":
            style = discord.ButtonStyle.primary

        super().__init__(
            label=(cfg.get("label") or default_label)[:80],
            emoji=_emoji_du_bouton(key, cfg, default_emoji, bot),
            style=style,
            custom_id=f"ticket_ctrl_{key}",
            row=row,
        )
        self.key = key

    async def callback(self, interaction: discord.Interaction):
        cog: "Tickets" = interaction.client.get_cog("Tickets")
        await cog.handle_control_button(interaction, self.key)


class TicketControlSelect(discord.ui.Select):
    """Regroupe les actions secondaires pour éviter la grille de gros boutons."""

    def __init__(self, settings: dict, bot=None):
        options: list[discord.SelectOption] = []
        descriptions = {
            "unclaim": "Libérer la prise en charge",
            "add": "Donner l'accès à un membre",
            "remove": "Retirer l'accès d'un membre",
            "rename": "Changer le nom du salon",
            "transfer": "Transférer la prise en charge",
            "note": "Ajouter une note interne",
            "bump": "Relancer le membre",
        }
        for key, (default_label, default_emoji) in STAFF_BUTTONS.items():
            if key in {"claim", "close"}:
                continue
            cfg = settings.get(key, {"enabled": key in DEFAULT_ENABLED_BUTTONS})
            if not cfg.get("enabled", True):
                continue
            options.append(
                discord.SelectOption(
                    label=(cfg.get("label") or default_label)[:100],
                    value=key,
                    description=descriptions.get(key),
                    emoji=_emoji_du_bouton(key, cfg, default_emoji, bot),
                )
            )

        # Une vue persistante doit toujours reconstruire le même custom_id.
        # Quand aucune action secondaire n'est activée, on n'ajoute simplement
        # pas le menu à TicketControlView.
        super().__init__(
            placeholder="Actions staff…",
            min_values=1,
            max_values=1,
            options=options[:25] or [
                discord.SelectOption(label="Aucune action disponible", value="noop")
            ],
            custom_id="ticket_ctrl_actions",
            disabled=not bool(options),
            row=1,
        )

    async def callback(self, interaction: discord.Interaction):
        key = self.values[0]
        if key == "noop":
            return await interaction.response.defer()
        cog: "Tickets" = interaction.client.get_cog("Tickets")
        await cog.handle_control_button(interaction, key)


class TicketControlView(discord.ui.View):
    """Contrôles staff compacts : deux actions essentielles + un menu secondaire.

    `button_settings=None` sert aussi à l'enregistrement persistant au boot.
    Le custom_id du menu reste fixe ; les valeurs sélectionnées sont routées
    vers les mêmes handlers que les anciens boutons.
    """

    def __init__(self, button_settings: dict | None = None, bot=None):
        super().__init__(timeout=None)
        settings = button_settings if button_settings is not None else default_button_settings()

        for key in ("claim", "close"):
            default_label, default_emoji = STAFF_BUTTONS[key]
            cfg = settings.get(key, {"enabled": key in DEFAULT_ENABLED_BUTTONS})
            if cfg.get("enabled", True):
                self.add_item(
                    TicketControlButton(
                        key,
                        cfg,
                        default_label,
                        default_emoji,
                        row=0,
                        bot=bot,
                    )
                )

        secondary_enabled = any(
            settings.get(key, {"enabled": key in DEFAULT_ENABLED_BUTTONS}).get("enabled", True)
            for key in STAFF_BUTTONS
            if key not in {"claim", "close"}
        )
        if secondary_enabled:
            self.add_item(TicketControlSelect(settings, bot))


class TicketRatingButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"ticket_rate:(?P<value>[1-5]):(?P<ticket_id>[0-9]+)",
):
    """Bouton de notation post-ticket. Son custom_id encode la note ET l'ID du ticket,
    ce qui permet à Discord de le faire fonctionner même si le bot a redémarré depuis
    l'envoi du message en DM — voir RatingView. Avant ce correctif, les 5 boutons
    partageaient le custom_id fixe "rate_1".."rate_5" (jamais liés à un ticket précis)
    et n'étaient jamais réenregistrés via bot.add_view()/add_dynamic_items() au
    démarrage : un redémarrage dans les 24h suivant l'envoi cassait définitivement la
    notation (voir l'audit tickets livré)."""

    def __init__(self, value: int, ticket_id: int):
        super().__init__(
            discord.ui.Button(
                label="⭐" * value, style=discord.ButtonStyle.secondary,
                custom_id=f"ticket_rate:{value}:{ticket_id}",
            )
        )
        self.value = value
        self.ticket_id = ticket_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match, /):
        return cls(int(match["value"]), int(match["ticket_id"]))

    async def callback(self, interaction: discord.Interaction):
        # guild_id est indispensable : ce bouton arrive en message privé, donc
        # interaction.guild vaut None et le journal n'aurait aucun serveur où
        # aller. Le salon du ticket, lui, est déjà supprimé à ce stade.
        ticket = await interaction.client.db.fetchone(
            "SELECT id, guild_id, user_id, status, rating FROM tickets WHERE id = ?",
            (self.ticket_id,),
        )
        if not ticket:
            return await interaction.response.send_message(
                "Ce ticket n'existe plus.",
                ephemeral=True,
            )
        if int(ticket["user_id"]) != interaction.user.id:
            return await interaction.response.send_message(
                "Seul le créateur de ce ticket peut le noter.",
                ephemeral=True,
            )
        if ticket["status"] == "ouvert":
            return await interaction.response.send_message(
                "Ce ticket est encore ouvert.",
                ephemeral=True,
            )
        if ticket["rating"] is not None:
            return await interaction.response.send_message(
                "Vous avez déjà noté ce ticket.",
                ephemeral=True,
            )

        cur = await interaction.client.db.execute(
            "UPDATE tickets SET rating = ? WHERE id = ? AND rating IS NULL",
            (self.value, self.ticket_id),
        )
        if getattr(cur, "rowcount", 0) != 1:
            return await interaction.response.send_message(
                "La note a déjà été enregistrée.",
                ephemeral=True,
            )
        await interaction.response.edit_message(
            content=f"Merci pour votre note : {'⭐' * self.value}",
            view=None,
        )
        guild = interaction.client.get_guild(int(ticket["guild_id"])) if ticket["guild_id"] else None
        if guild is not None:
            await tickets_service.journaliser_evenement(
                interaction.client, guild, "ticket_rating",
                ticket_id=self.ticket_id, acteur=interaction.user,
                extra={"⭐ Note": f"{'⭐' * self.value} ({self.value}/5)"},
                # Le salon est supprimé depuis longtemps quand la note arrive.
                avec_bouton=False,
            )


class RatingView(discord.ui.View):
    """5 étoiles envoyées après la fermeture d'un ticket pour noter le support reçu."""

    def __init__(self, cog: "Tickets", ticket_id: int):
        super().__init__(timeout=86400)
        self.cog = cog
        self.ticket_id = ticket_id
        for i in range(1, 6):
            self.add_item(TicketRatingButton(i, ticket_id))


class PanelEditView(discord.ui.View):
    """L'éditeur d'un panneau : il se met à jour sur place, sans message à chaque réglage."""

    OPTIONS = (
        ("communs", "Équipe, catégorie et logs", "🛡️"),
        ("texte", "Titre et description", "📝"),
        ("media", "Image et couleur", "🎨"),
        ("limite", "Limite par membre", "🔢"),
        ("style", "Menu déroulant ou boutons", "🔘"),
        ("bande", "Bande de couleur en haut", "➖"),
    )

    def __init__(self, cog: "Tickets", panel_id: int, author_id: int, types=(), salon=None):
        super().__init__(timeout=600)
        self.cog = cog
        self.panel_id = panel_id
        self.author_id = author_id
        if salon is not None:
            self.select_channel.default_values = [
                discord.SelectDefaultValue(id=salon.id, type=discord.SelectDefaultValueType.channel)]
        self.options.options = [discord.SelectOption(label=t, value=v, emoji=e) for v, t, e in self.OPTIONS]
        if types:
            self.choisir_type.options = [
                discord.SelectOption(
                    label=str(t["name"] or "Ticket")[:100], value=str(t["id"]),
                    emoji=emoji_du_type(t, cog.bot),
                ) for t in types[:25]
            ]
        else:
            self.remove_item(self.choisir_type)
        self.send_panel.disabled = self.preview.disabled = not types
        self.send_panel.disabled = self.send_panel.disabled or salon is None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Seul l'auteur de la commande peut modifier ce panneau.", ephemeral=True)
            return False
        return True

    async def rafraichir(self, interaction: discord.Interaction):
        await sx_panels.editer(
            interaction.response, await self.cog.ecran_panneau(interaction.guild, self.panel_id, self.author_id))

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="📌 Salon où publier le panneau", row=0)
    async def select_channel(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        await self.cog.bot.db.execute("UPDATE ticket_panels_v2 SET channel_id = ? WHERE id = ?", (select.values[0].id, self.panel_id))
        await self.rafraichir(interaction)

    @discord.ui.select(placeholder="🎫 Régler un type en particulier", row=1)
    async def choisir_type(self, interaction: discord.Interaction, select: discord.ui.Select):
        t = await self.cog.get_type(int(select.values[0]))
        if not t:
            return await self.rafraichir(interaction)
        await sx_panels.envoyer(interaction.response, sx_panels.avec_composants(
            sx_panels.depuis_embed(embeds.neutral(f"🎫 {t['name']}", "Ces réglages ne changent que ce type.")),
            TypeEditView(self.cog, t["id"], self.author_id)), ephemere=True)

    @discord.ui.select(placeholder="⚙️ Personnaliser (facultatif)", row=2)
    async def options(self, interaction: discord.Interaction, select: discord.ui.Select):
        choix = select.values[0]
        panel = await self.cog.get_panel(self.panel_id)
        if not panel:
            return await sx_panels.texte_court(interaction, "Ce panneau n'existe plus.", ephemere=True)
        if choix == "communs":
            types = await self.cog.get_panel_types(self.panel_id)
            return await interaction.response.send_modal(
                ReglagesCommunsModal(self.cog, self.panel_id, *self.cog.ressources_communes(interaction.guild, types)))
        if choix in {"texte", "media", "limite"}:
            modal = {"texte": PanelTextModal, "media": PanelMediaModal, "limite": PanelMaxModal}[choix]
            return await interaction.response.send_modal(modal(self.cog, panel))
        if choix == "style":
            await self.cog.bot.db.execute(
                "UPDATE ticket_panels_v2 SET style = ? WHERE id = ?",
                ("button" if panel["style"] == "select" else "select", self.panel_id))
        else:
            await self.cog.bot.db.execute(
                "UPDATE ticket_panels_v2 SET banner_enabled = ? WHERE id = ?",
                (0 if panel["banner_enabled"] else 1, self.panel_id))
        await self.rafraichir(interaction)

    @discord.ui.button(label="Publier", style=discord.ButtonStyle.success, row=3)
    async def send_panel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.send_panel(interaction, self.panel_id)
        # Réponse différée = publication tentée : l'éditeur affiche alors le nouvel état.
        if interaction.response.type is discord.InteractionResponseType.deferred_message_update:
            await sx_panels.editer(interaction, await self.cog.ecran_panneau(interaction.guild, self.panel_id, self.author_id))

    @discord.ui.button(label="Aperçu", style=discord.ButtonStyle.secondary, row=3)
    async def preview(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.send_panel_preview(interaction, self.panel_id)

    @discord.ui.button(label="Ajouter un type de ticket", style=discord.ButtonStyle.secondary, row=3)
    async def add_type_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PanelAddTypeModal(self.cog, self.panel_id, interaction.guild.id))


class ChoisirPanneauView(discord.ui.View):
    """Ouvre l'éditeur d'un panneau existant depuis la liste."""

    def __init__(self, cog: "Tickets", panneaux: list, author_id: int):
        super().__init__(timeout=300)
        self.cog, self.author_id = cog, author_id
        self.choisir.options = [discord.SelectOption(label=str(p["name"])[:100], value=str(p["id"])) for p in panneaux[:25]]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Ce menu ne vous appartient pas.", ephemeral=True)
            return False
        return True

    @discord.ui.select(placeholder="Modifier un panneau")
    async def choisir(self, interaction: discord.Interaction, select: discord.ui.Select):
        ecran = await self.cog.ecran_panneau(interaction.guild, int(select.values[0]), self.author_id)
        await sx_panels.envoyer(interaction.response, ecran, ephemere=True)


class TypeEditView(discord.ui.View):
    def __init__(self, cog: "Tickets", type_id: int, author_id: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.type_id = type_id
        self.author_id = author_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Seul l'auteur de la commande peut modifier ce type de ticket.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Texte / Nom / Emoji", style=discord.ButtonStyle.secondary, emoji="📝", row=0)
    async def edit_text(self, interaction: discord.Interaction, button: discord.ui.Button):
        t = await self.cog.get_type(self.type_id)
        await interaction.response.send_modal(TypeTextModal(self.cog, t))

    @discord.ui.button(label="Message d'ouverture", style=discord.ButtonStyle.secondary, emoji="💬", row=0)
    async def edit_message(self, interaction: discord.Interaction, button: discord.ui.Button):
        t = await self.cog.get_type(self.type_id)
        await interaction.response.send_modal(TypeOpenMessageModal(self.cog, t))

    @discord.ui.button(label="Limites (max/autoclose)", style=discord.ButtonStyle.secondary, emoji="🔢", row=0)
    async def edit_numbers(self, interaction: discord.Interaction, button: discord.ui.Button):
        t = await self.cog.get_type(self.type_id)
        await interaction.response.send_modal(TypeNumbersModal(self.cog, t))

    @discord.ui.button(label="Formulaire on/off", style=discord.ButtonStyle.secondary, emoji="📋", row=1)
    async def toggle_form(self, interaction: discord.Interaction, button: discord.ui.Button):
        t = await self.cog.get_type(self.type_id)
        new_val = 0 if t["use_form"] else 1
        await self.cog.bot.db.execute("UPDATE ticket_types SET use_form = ? WHERE id = ?", (new_val, self.type_id))
        state = "activé" if new_val else "désactivé"
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Formulaire {state}.')), ephemere=True)

    @discord.ui.button(label="Ajouter une question", style=discord.ButtonStyle.secondary, row=1)
    async def add_form_question(self, interaction: discord.Interaction, button: discord.ui.Button):
        t = await self.cog.get_type(self.type_id)
        if not t:
            return await interaction.response.send_message("Ce type de ticket n'existe plus.", ephemeral=True)
        if not t["use_form"]:
            return await interaction.response.send_message(
                "Activez d'abord le formulaire avec le bouton Formulaire on/off.",
                ephemeral=True,
            )
        questions = await self.cog.bot.db.fetchall(
            "SELECT id FROM ticket_form_questions WHERE ticket_type_id = ? ORDER BY position",
            (self.type_id,),
        )
        if len(questions) >= 5:
            return await interaction.response.send_message(
                "Ce formulaire contient déjà le maximum de 5 questions.",
                ephemeral=True,
            )
        await interaction.response.send_modal(FormQuestionModal(self.cog, self.type_id))

    @discord.ui.button(label="Mention staff on/off", style=discord.ButtonStyle.secondary, emoji="🔔", row=1)
    async def toggle_mention(self, interaction: discord.Interaction, button: discord.ui.Button):
        t = await self.cog.get_type(self.type_id)
        new_val = 0 if t["mention_staff"] else 1
        await self.cog.bot.db.execute("UPDATE ticket_types SET mention_staff = ? WHERE id = ?", (new_val, self.type_id))
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f"Mention du rôle staff {('activée' if new_val else 'désactivée')} à l'ouverture.")), ephemere=True)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="🛡️ Rôle staff à mentionner / autoriser", row=2)
    async def select_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if select.values[0].id == interaction.guild_id:
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error("Choisissez un vrai rôle : avec @everyone, tout le serveur lirait les tickets.")), ephemere=True)
        await self.cog.bot.db.execute("UPDATE ticket_types SET staff_role_id = ? WHERE id = ?", (select.values[0].id, self.type_id))
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Rôle staff défini sur {select.values[0].mention}.')), ephemere=True)

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="📂 Catégorie où créer les salons", row=3)
    async def select_category(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        await self.cog.bot.db.execute("UPDATE ticket_types SET category_id = ? WHERE id = ?", (select.values[0].id, self.type_id))
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Catégorie définie sur **{select.values[0].name}**.')), ephemere=True)

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="📄 Salon de logs pour ce type", row=4)
    async def select_logs(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        await self.cog.bot.db.execute("UPDATE ticket_types SET log_channel_id = ? WHERE id = ?", (select.values[0].id, self.type_id))
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success(f'Salon de logs défini sur {select.values[0].mention}.')), ephemere=True)


class ButtonSettingsView(discord.ui.View):
    """Active/désactive et personnalise les 9 boutons staff, un par bouton (label court
    obligatoire côté Discord — pas la place de tout mettre sur une seule ligne)."""

    def __init__(self, cog: "Tickets", guild_id: int, author_id: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.author_id = author_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Seul l'auteur de la commande peut modifier ces réglages.", ephemeral=True)
            return False
        return True

    @discord.ui.select(
        placeholder="🔘 Choisir un bouton à activer / désactiver / personnaliser",
        options=[discord.SelectOption(label=label, value=key, emoji=emoji) for key, (label, emoji) in STAFF_BUTTONS.items()],
        row=0,
    )
    async def pick_button(self, interaction: discord.Interaction, select: discord.ui.Select):
        key = select.values[0]
        default_label, default_emoji = STAFF_BUTTONS[key]
        settings = await get_button_settings(self.cog.bot, self.guild_id)
        cfg = settings[key]
        view = discord.ui.View(timeout=120)

        toggle_btn = discord.ui.Button(
            label="Désactiver" if cfg["enabled"] else "Activer",
            style=discord.ButtonStyle.danger if cfg["enabled"] else discord.ButtonStyle.success,
        )

        async def toggle_cb(inter: discord.Interaction):
            settings2 = await get_button_settings(self.cog.bot, self.guild_id)
            settings2[key]["enabled"] = not settings2[key]["enabled"]
            await save_button_settings(self.cog.bot, self.guild_id, settings2)
            state = "activé ●" if settings2[key]["enabled"] else "désactivé ○"
            await sx_panels.envoyer(inter.response, sx_panels.depuis_embed(embeds.success(f'Bouton **{default_label}** {state}.')), ephemere=True)

        toggle_btn.callback = toggle_cb
        view.add_item(toggle_btn)

        customize_btn = discord.ui.Button(label="Personnaliser (libellé/emoji/couleur)", style=discord.ButtonStyle.secondary)

        async def customize_cb(inter: discord.Interaction):
            settings3 = await get_button_settings(self.cog.bot, self.guild_id)
            await inter.response.send_modal(ButtonCustomizeModal(self.cog, self.guild_id, key, settings3[key], default_label, default_emoji))

        customize_btn.callback = customize_cb
        view.add_item(customize_btn)

        role_select = discord.ui.RoleSelect(placeholder="🛡️ Restreindre à un rôle (optionnel)")

        async def role_cb(inter: discord.Interaction):
            settings4 = await get_button_settings(self.cog.bot, self.guild_id)
            settings4[key]["role_id"] = role_select.values[0].id
            await save_button_settings(self.cog.bot, self.guild_id, settings4)
            await sx_panels.envoyer(inter.response, sx_panels.depuis_embed(embeds.success(f'Bouton **{default_label}** restreint au rôle {role_select.values[0].mention}.')), ephemere=True)

        role_select.callback = role_cb
        view.add_item(role_select)

        state_text = "● Activé" if cfg["enabled"] else "○ Désactivé"
        e = embeds.neutral(f"{cfg.get('emoji') or default_emoji} {cfg.get('label') or default_label}", f"État actuel : {state_text}")
        await sx_panels.envoyer(interaction.response, sx_panels.avec_composants(sx_panels.depuis_embed(e), view), ephemere=True)


class TicketSetupHubView(discord.ui.View):
    """Vue affichée par +ticketsetup : point d'entrée unique vers toutes les sections."""

    def __init__(self, cog: "Tickets", author_id: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.author_id = author_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Ce menu est privé — ouvrez `/setup`, puis Tickets, pour avoir le vôtre.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Panels", style=discord.ButtonStyle.primary, emoji="📋", row=0)
    async def panels_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.list_panels(interaction)

    @discord.ui.button(label="Types de tickets", style=discord.ButtonStyle.primary, emoji="🎫", row=0)
    async def types_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.list_types(interaction, panel_id=None)

    @discord.ui.button(label="Boutons staff", style=discord.ButtonStyle.primary, emoji="🔘", row=0)
    async def buttons_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        e = embeds.neutral("🔘 Boutons staff", "Choisissez un bouton dans le menu pour l'activer/désactiver ou le personnaliser.")
        await sx_panels.envoyer(interaction.response, sx_panels.avec_composants(sx_panels.depuis_embed(e), ButtonSettingsView(self.cog, interaction.guild.id, interaction.user.id)), ephemere=True)

    @discord.ui.button(label="Statistiques", style=discord.ButtonStyle.secondary, emoji="📊", row=1)
    async def stats_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.send_stats(interaction)

    @discord.ui.button(label="Motif de fermeture", style=discord.ButtonStyle.secondary, row=1)
    async def close_reason_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        requested = await ask_close_reason(self.cog.bot, interaction.guild.id)
        view = discord.ui.View(timeout=90)
        toggle = discord.ui.Button(
            label="Ne plus demander" if requested else "Demander un motif",
            style=discord.ButtonStyle.secondary,
        )

        async def toggle_cb(inter: discord.Interaction):
            if inter.user.id != self.author_id:
                return await inter.response.send_message("Ce réglage est réservé à l'administrateur.", ephemeral=True)
            new_value = not await ask_close_reason(self.cog.bot, inter.guild.id)
            await set_ask_close_reason(self.cog.bot, inter.guild.id, new_value)
            await inter.response.send_message(
                "Motif demandé à la fermeture." if new_value else "Fermeture directe, sans demander de motif.",
                ephemeral=True,
            )

        toggle.callback = toggle_cb
        view.add_item(toggle)
        e = embeds.neutral("Motif de fermeture", "Actuellement : demandé." if requested else "Actuellement : non demandé.")
        await sx_panels.envoyer(
            interaction.response, sx_panels.avec_composants(sx_panels.depuis_embed(e), view), ephemere=True
        )

    @discord.ui.button(label="Nouveau panneau", style=discord.ButtonStyle.success, emoji="➕", row=1)
    async def new_panel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.ouvrir_creation(interaction)


# =============================================================================
# COG
# =============================================================================

class Tickets(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ticket_open_locks: dict[tuple[int, int, int], asyncio.Lock] = {}
        self._panel_publish_locks: dict[int, asyncio.Lock] = {}
        self.check_autoclose.start()

    def cog_unload(self):
        self.check_autoclose.cancel()

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        """Répare immédiatement l'état DB quand un salon de ticket disparaît.

        Aucune fermeture officielle (bouton, +ticket-reopen...) ne passe par ici : ce
        listener couvre précisément les cas hors de ce chemin — suppression manuelle par
        un staff, purge anti-nuke, suppression de la catégorie — qui laissaient sinon la
        ligne bloquée à status='ouvert' pour toujours (aucun listener ne le faisait avant
        ce correctif, voir count_genuinely_open_tickets pour le filet de sécurité
        complémentaire côté ouverture d'un nouveau ticket).
        """
        row = await self.bot.db.fetchone(
            "SELECT id FROM tickets WHERE channel_id = ? AND status = 'ouvert'", (channel.id,)
        )
        if row:
            await self.bot.db.execute("UPDATE tickets SET status = 'supprime' WHERE id = ?", (row["id"],))

    async def restore_panel_views(self) -> int:
        """Restaure les panels persistants et migre les anciens embeds vers le rendu V2."""
        rows = await self.bot.db.fetchall(
            "SELECT * FROM ticket_panels_v2 WHERE enabled = 1 AND message_id IS NOT NULL"
        )
        restored = 0
        for panel in rows:
            types = await self.get_panel_types(panel["id"])
            if not types:
                continue
            language = await language_runtime.get_language(self.bot, int(panel["guild_id"]))
            message_id = int(panel["message_id"])
            guild = self.bot.get_guild(int(panel["guild_id"]))
            channel = guild.get_channel(int(panel["channel_id"])) if guild and panel["channel_id"] else None

            # Migration non destructive : envoyer et enregistrer le nouveau
            # message AVANT de supprimer l'ancien. Le redémarrage ne doit jamais
            # faire perdre un panneau si Discord ou la base sont indisponibles.
            if channel is not None:
                try:
                    old = await channel.fetch_message(message_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    old = None
                if old is not None and old.embeds:
                    new_message = None
                    try:
                        public = await self.build_public_panel(panel, types)
                        new_message = await sx_panels.envoyer(channel, public)
                        if new_message is None or getattr(new_message, "id", None) is None:
                            raise RuntimeError("Le panneau migré n'a pas de message Discord.")
                        await self.bot.db.execute(
                            "UPDATE ticket_panels_v2 SET message_id=? WHERE id=?",
                            (new_message.id, panel["id"]),
                        )
                    except Exception:
                        logger.exception(
                            "Migration du panneau ticket #%s échouée ; l'ancien message est conservé.",
                            panel["id"],
                        )
                        if new_message is not None:
                            try:
                                await new_message.delete()
                            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                                logger.exception(
                                    "Rollback du message de migration #%s impossible.",
                                    getattr(new_message, "id", None),
                                )
                    else:
                        message_id = int(new_message.id)
                        try:
                            await old.delete()
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            logger.warning(
                                "Ancien panneau ticket #%s inaccessible après migration ; "
                                "le nouveau #%s reste enregistré.",
                                getattr(old, "id", None), message_id,
                            )

            try:
                self.bot.add_view(TicketPanelView(panel, types, language), message_id=message_id)
                restored += 1
            except discord.HTTPException:
                pass
        return restored

    # ---------------------------------------------------------------- ACCÈS DB

    async def get_panel(self, panel_id: int):
        return await self.bot.db.fetchone("SELECT * FROM ticket_panels_v2 WHERE id = ?", (panel_id,))

    async def get_panel_by_name(self, guild_id: int, name: str):
        return await self.bot.db.fetchone(
            "SELECT * FROM ticket_panels_v2 WHERE guild_id = ? AND LOWER(name) = LOWER(?)", (guild_id, name)
        )

    async def get_panel_types(self, panel_id: int):
        return await self.bot.db.fetchall("SELECT * FROM ticket_types WHERE panel_id = ? ORDER BY position, id", (panel_id,))

    async def get_type(self, type_id: int):
        return await self.bot.db.fetchone("SELECT * FROM ticket_types WHERE id = ?", (type_id,))

    async def get_type_by_name(self, guild_id: int, name: str):
        return await self.bot.db.fetchone(
            "SELECT * FROM ticket_types WHERE guild_id = ? AND LOWER(name) = LOWER(?)", (guild_id, name)
        )

    async def get_ticket_by_channel(self, channel_id: int):
        return await self.bot.db.fetchone("SELECT * FROM tickets WHERE channel_id = ?", (channel_id,))

    async def create_panel(self, guild_id: int, name: str) -> int:
        cur = await self.bot.db.execute(
            "INSERT INTO ticket_panels_v2 (guild_id, name, title, description, created_at) VALUES (?, ?, ?, ?, ?)",
            (guild_id, name, f"🎫 {name}", "Choisissez une option ci-dessous pour ouvrir un ticket.", now()),
        )
        return cur.lastrowid

    async def add_type(self, guild_id: int, panel_id: int, name: str) -> int:
        """Logique partagée entre `+tickettype add` et le bouton "➕ Type de ticket" de
        l'éditeur de panel — un seul endroit pour créer un type, pour ne jamais désynchroniser
        les deux chemins."""
        count = await self.bot.db.fetchone("SELECT COUNT(*) c FROM ticket_types WHERE panel_id = ?", (panel_id,))
        cur = await self.bot.db.execute(
            "INSERT INTO ticket_types (panel_id, guild_id, name, name_format, position) VALUES (?, ?, ?, ?, ?)",
            (panel_id, guild_id, name, f"ticket-{{pseudo}}", count["c"]),
        )
        return cur.lastrowid

    async def ajouter_types(self, guild_id: int, panel_id: int, texte: str) -> list[str]:
        """Crée les types écrits un par ligne ; rend les noms refusés (déjà pris, ou plus de 25)."""
        existants = await self.get_panel_types(panel_id)
        guild = self.bot.get_guild(int(guild_id))
        communs = [x.id if x else None for x in self.ressources_communes(guild, existants)] if existants and guild else []
        libres, refuses = 25 - len(existants), []
        for nom, emoji in lire_types(texte):
            if libres <= 0 or await self.get_type_by_name(guild_id, nom):
                refuses.append(nom)
                continue
            type_id = await self.add_type(guild_id, panel_id, nom)
            libres -= 1
            if emoji:
                await self.bot.db.execute("UPDATE ticket_types SET emoji = ? WHERE id = ?", (emoji, type_id))
            if any(communs):
                await self.bot.db.execute(
                    "UPDATE ticket_types SET staff_role_id = NULLIF(?, guild_id), category_id = ?, log_channel_id = ? WHERE id = ?",
                    (*communs, type_id))
        return refuses

    async def reglages_communs(self, panel_id: int, role_id=None, category_id=None, log_id=None) -> None:
        """Applique équipe, catégorie et logs à tous les types ; ``None`` ne change rien."""
        await self.bot.db.execute(
            "UPDATE ticket_types SET staff_role_id = COALESCE(NULLIF(?, guild_id), staff_role_id), "  # jamais @everyone
            "category_id = COALESCE(?, category_id), log_channel_id = COALESCE(?, log_channel_id) WHERE panel_id = ?",
            (role_id, category_id, log_id, panel_id),
        )

    @staticmethod
    def ressources_communes(guild: discord.Guild, types) -> tuple:
        """(rôle, catégorie, logs) partagés par tous les types ; ``None`` s'ils diffèrent."""
        rendu = []
        for champ, trouver in (("staff_role_id", guild.get_role), ("category_id", guild.get_channel), ("log_channel_id", guild.get_channel)):
            ids = {t[champ] for t in types}
            unique = ids.pop() if len(ids) == 1 else None
            rendu.append(trouver(int(unique)) if unique else None)
        return tuple(rendu)

    async def ouvrir_creation(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        conf = await self.bot.db.get_guild_config(guild.id)
        role = guild.get_role(int((conf["mod_role"] if conf else 0) or 0))
        categorie = guild.get_channel(int((conf["ticket_category"] if conf else 0) or 0))
        logs = guild.get_channel(int((conf["ticket_log_channel"] if conf else 0) or 0))
        await interaction.response.send_modal(NouveauPanneauModal(
            self, role,
            categorie if isinstance(categorie, discord.CategoryChannel) else None,
            logs if isinstance(logs, discord.TextChannel) else None,
            # Un nom de type est unique par serveur : on ne propose pas ceux déjà pris.
            "\n".join([
                f"{emoji} {nom}" for emoji, nom in (("🎫", "Support"), ("💰", "Achat"), ("🤝", "Partenariat"))
                if not await self.get_type_by_name(guild.id, nom)
            ]),
        ))

    async def ecran_panneau(self, guild: discord.Guild, panel_id: int, author_id: int, refuses=()) -> "sx_panels.Panneau":
        """L'éditeur : où en est le panneau, ses types, ses réglages."""
        panel = await self.get_panel(panel_id)
        if not panel or int(panel["guild_id"]) != guild.id:
            return sx_panels.depuis_embed(embeds.error("Ce panneau n'existe plus."))
        types = await self.get_panel_types(panel_id)
        salon = guild.get_channel(int(panel["channel_id"] or 0))
        if not types:
            etat = "Ajoutez au moins un type de ticket."
        elif salon is None:
            etat = "Choisissez le salon où publier."
        elif panel["message_id"]:
            etat = f"Déjà publié dans {salon.mention}. « Publier » applique vos changements."
        else:
            etat = f"Prêt à publier dans {salon.mention}."
        if refuses:
            etat += "\nNon ajoutés (nom déjà pris, ou plus de 25 types) : " + ", ".join(refuses)[:250]

        def reglage(champ: str, objet, vide: str) -> str:
            if objet is not None:
                return objet.mention
            valeurs = {t[champ] for t in types}
            return "différent selon le type" if len(valeurs) > 1 else ("supprimé, à rechoisir" if any(valeurs) else vide)

        role, categorie, logs = self.ressources_communes(guild, types)
        noms = "\n".join(f"{emoji_de_categorie(t['name'], t['emoji'])} {discord.utils.escape_markdown(str(t['name']))}" for t in types[:25])
        panneau = sx_panels.Panneau(
            titre=str(panel["title"] or panel["name"]), sous_titre=etat, kind="tickets",
            sections=(
                sx_panels.Section("Types de tickets", texte=noms or "Aucun pour le moment."),
                sx_panels.Section("Réglages", (
                    sx_panels.Ligne("Équipe", reglage("staff_role_id", role, "administrateurs seulement")),
                    sx_panels.Ligne("Catégorie", reglage("category_id", categorie, "aucune")),
                    sx_panels.Ligne("Logs", reglage("log_channel_id", logs, "aucun salon choisi")),
                    sx_panels.Ligne("Affichage", "boutons" if panel["style"] == "button" else "menu déroulant"),
                )),
            ),
        )
        return sx_panels.avec_composants(panneau, PanelEditView(self, panel_id, author_id, types, salon))

    # ---------------------------------------------------------------- LOGS

    async def log_action(self, guild: discord.Guild, embed: discord.Embed, log_channel_id: int | None = None):
        """Priorité 1 : salon dédié à CE type de ticket (+ticketlogs), inchangé — reste
        indépendant du réglage général ci-dessous, c'est un choix explicite déjà fait par
        un admin. Priorité 2 (repli) : catégorie "tickets" de /logsetup (utils/log_service),
        qui reprend automatiquement l'ancien réglage `ticket_log_channel` au premier accès
        (migration non destructive — voir log_service._migrate_from_legacy)."""
        if log_channel_id:
            channel = guild.get_channel(log_channel_id)
            if channel:
                try:
                    await sx_panels.envoyer(channel, sx_panels.depuis_embed(embed))
                    return
                except discord.HTTPException:
                    pass
        from utils import log_service
        await log_service.send_log(self.bot, guild, "tickets", embed)

    # ---------------------------------------------------------------- OUVERTURE

    async def build_public_panel(self, panel, types):
        """Rendu compact Components V2 ; aucun paramètre du serveur n'est remplacé."""
        language = await language_runtime.get_language(self.bot, int(panel["guild_id"]))
        guild = self.bot.get_guild(int(panel["guild_id"]))
        icone = guild.icon.url if guild is not None and guild.icon else None
        public = SlimTicketPanel(panel, icone)
        return sx_panels.avec_composants(
            public, TicketPanelView(panel, types, language, self.bot)
        )

    async def refresh_public_panels(self, guild_id: int) -> int:
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            return 0
        rows = await self.bot.db.fetchall(
            "SELECT * FROM ticket_panels_v2 WHERE guild_id=? AND enabled=1 AND channel_id IS NOT NULL AND message_id IS NOT NULL",
            (int(guild_id),),
        )
        changed = 0
        for panel in rows:
            channel = guild.get_channel(int(panel["channel_id"]))
            if channel is None:
                continue
            types = await self.get_panel_types(panel["id"])
            if not types:
                continue
            try:
                old = await channel.fetch_message(int(panel["message_id"]))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                continue
            public = await self.build_public_panel(panel, types)
            try:
                if old.embeds:
                    msg = await sx_panels.envoyer(channel, public)
                    await old.delete()
                else:
                    await sx_panels.editer(old, public)
                    msg = old
                await self.bot.db.execute(
                    "UPDATE ticket_panels_v2 SET message_id=? WHERE id=?",
                    (msg.id, panel["id"]),
                )
                changed += 1
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Rafraîchissement du panel ticket #%s impossible.", panel["id"])
        return changed

    async def send_panel_preview(self, interaction: discord.Interaction, panel_id: int):
        panel = await self.get_panel(panel_id)
        types = await self.get_panel_types(panel_id)
        language = await language_runtime.get_language(self.bot, interaction.guild_id)
        if not types:
            text = (
                "This panel has no ticket type yet."
                if language == language_runtime.LANG_EN
                else "Ce panel n’a encore aucun type de ticket."
            )
            return await sx_panels.envoyer(
                interaction.response,
                sx_panels.depuis_embed(embeds.warning(text)),
                ephemere=True,
            )
        await sx_panels.envoyer(
            interaction.response,
            await self.build_public_panel(panel, types),
            ephemere=True,
        )

    async def send_panel(self, interaction: discord.Interaction, panel_id: int):
        """Sérialise les republications d'un panneau dans cette instance du bot."""
        locks = getattr(self, "_panel_publish_locks", None)
        if locks is None:
            # Tests et anciens chargeurs qui créent le cog sans __init__.
            locks = self._panel_publish_locks = {}
        lock = locks.setdefault(int(panel_id), asyncio.Lock())
        async with lock:
            return await self._send_panel_locked(interaction, panel_id)

    async def _send_panel_locked(self, interaction: discord.Interaction, panel_id: int):
        panel = await self.get_panel(panel_id)
        types = await self.get_panel_types(panel_id)
        language = await language_runtime.get_language(self.bot, interaction.guild_id)
        if not panel["channel_id"]:
            text = "Choose the destination channel first." if language == language_runtime.LANG_EN else "Choisissez d’abord le salon de destination."
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error(text)), ephemere=True)
        if not types:
            text = "Add at least one ticket type before publishing." if language == language_runtime.LANG_EN else "Ajoutez au moins un type de ticket avant de publier."
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error(text)), ephemere=True)
        channel = interaction.guild.get_channel(panel["channel_id"])
        if not channel:
            text = "The configured channel no longer exists." if language == language_runtime.LANG_EN else "Le salon configuré n’existe plus."
            return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error(text)), ephemere=True)

        await interaction.response.defer(ephemeral=True)
        old_message_id = panel["message_id"]

        # Si le panneau existe encore dans le même salon, le rafraîchir sur
        # place : même message, même lien et aucun doublon. S'il est absent ou
        # si la destination a changé, publier d'abord le remplacement ; une
        # erreur ne doit jamais supprimer l'ancien panneau fonctionnel.
        old = None
        if old_message_id:
            try:
                old = await channel.fetch_message(int(old_message_id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                old = None
        try:
            new_panel = await self.build_public_panel(panel, types)
            if old is not None:
                await sx_panels.editer(old, new_panel)
                msg = old
            else:
                msg = await sx_panels.envoyer(channel, new_panel)
            if msg is None or getattr(msg, "id", None) is None:
                raise RuntimeError("Le message du nouveau panneau est introuvable.")
        except Exception:
            logger.exception(
                "Publication du panneau ticket #%s impossible dans %s ; ancien panneau conservé.",
                panel_id, getattr(channel, "id", None),
            )
            return await sx_panels.texte_court(
                interaction, "Impossible de publier le panneau. L'ancien reste disponible.",
                ephemere=True,
            )

        # Une édition sur place conserve déjà les identifiants enregistrés.
        # Seul un vrai message de remplacement nécessite une écriture en base.
        if old is None:
            try:
                await self.bot.db.execute(
                    "UPDATE ticket_panels_v2 SET message_id=?, channel_id=? WHERE id=?",
                    (msg.id, channel.id, panel_id),
                )
            except Exception:
                logger.exception(
                    "Enregistrement du panneau ticket #%s impossible ; nouveau message annulé.",
                    panel_id,
                )
                try:
                    await msg.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Nouveau message ticket #%s non supprimé après échec DB.",
                        getattr(msg, "id", None),
                    )
                return await sx_panels.texte_court(
                    interaction, "Impossible d'enregistrer le panneau. L'ancien reste disponible.",
                    ephemere=True,
                )

        # Un panneau publié et enregistré est une configuration complète :
        # il devient disponible sans seconde étape « Activer les tickets ».
        from cogs import setup_v2_core as setup_core
        try:
            await setup_core.set_module_enabled(
                self.bot, interaction.guild_id, "tickets", True,
                actor_id=getattr(getattr(interaction, "user", None), "id", None),
            )
        except setup_core.ModuleSetupRequired as exc:
            logger.warning(
                "Panneau publié, activation Tickets impossible guild=%s : %s",
                interaction.guild.id, exc,
            )
            return await sx_panels.texte_court(
                interaction,
                f"Panneau publié dans {channel.mention}, mais Tickets n'est pas actif : {exc}",
                ephemere=True,
            )

        confirmation = (
            f"Ticket panel refreshed in {channel.mention}."
            if language == language_runtime.LANG_EN
            else f"Panneau de tickets actualisé dans {channel.mention}."
        )
        await sx_panels.texte_court(interaction, confirmation, ephemere=True)

    async def start_ticket_flow(self, interaction: discord.Interaction, type_id: int):
        started = time.monotonic()
        guild_id = interaction.guild.id if interaction.guild else None
        user_id = interaction.user.id if interaction.user else None
        try:
            ticket_type = await self.get_type(type_id)
            if not ticket_type:
                return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error("Ce type de ticket n'existe plus.")), ephemere=True)

            limit = ticket_type["max_per_member"] or 1
            open_count = await count_genuinely_open_tickets(self.bot, interaction.guild, interaction.user.id, type_id)
            if open_count >= limit:
                return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.warning(f"Vous avez déjà **{open_count}** ticket(s) « {ticket_type['name']} » ouvert(s) (maximum : {limit}).")), ephemere=True)

            if ticket_type["use_form"]:
                questions = await self.bot.db.fetchall(
                    "SELECT * FROM ticket_form_questions WHERE ticket_type_id = ? ORDER BY position", (type_id,)
                )
                if questions:
                    return await interaction.response.send_modal(TicketFormModal(self, ticket_type, questions))

            await interaction.response.defer(ephemeral=True)
            await self.create_ticket(interaction, ticket_type, [])
        except discord.InteractionResponded:
            logger.info("Interaction déjà répondue pour l'ouverture du type #%s (guild=%s, user=%s).", type_id, guild_id, user_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as e:
            logger.error("Erreur Discord à l'ouverture du ticket type #%s (guild=%s, user=%s) : %s", type_id, guild_id, user_id, e)
            if not interaction.response.is_done():
                try:
                    await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Une erreur Discord est survenue. Réessayez dans un instant.')), ephemere=True)
                except discord.HTTPException:
                    pass
        except Exception:
            logger.error(
                "Exception non gérée à l'ouverture du ticket type #%s (guild=%s, user=%s) :\n%s",
                type_id, guild_id, user_id, traceback.format_exc(),
            )
            try:
                if interaction.response.is_done():
                    await sx_panels.envoyer(interaction.followup, sx_panels.depuis_embed(embeds.error('Une erreur inattendue est survenue. Le staff a été informé.')), ephemere=True)
                else:
                    await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Une erreur inattendue est survenue. Le staff a été informé.')), ephemere=True)
            except discord.HTTPException:
                pass
        finally:
            elapsed = time.monotonic() - started
            level = logger.warning if elapsed > 2.0 else logger.info
            level("Ouverture ticket type #%s traitée en %.2fs (guild=%s, user=%s).", type_id, elapsed, guild_id, user_id)

    def _ticket_open_lock(
        self,
        guild_id: int,
        user_id: int,
        type_id: int,
    ) -> asyncio.Lock:
        key = (int(guild_id), int(user_id), int(type_id))
        lock = self._ticket_open_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._ticket_open_locks[key] = lock

        # Garde mémoire bornée : les clés anciennes et libres sont éliminées
        # uniquement quand le registre devient gros. On ne retire jamais un lock
        # actif, ce qui préserverait mal la sérialisation des interactions en attente.
        if len(self._ticket_open_locks) > 5000:
            for candidate, candidate_lock in list(self._ticket_open_locks.items()):
                if candidate != key and not candidate_lock.locked():
                    self._ticket_open_locks.pop(candidate, None)
                    if len(self._ticket_open_locks) <= 4000:
                        break
        return lock

    async def create_ticket(self, interaction: discord.Interaction, ticket_type, answers: list):
        guild = interaction.guild
        user = interaction.user
        if guild is None or user is None:
            return

        type_id = int(ticket_type["id"])
        lock = self._ticket_open_lock(guild.id, user.id, type_id)

        async with lock:
            # Recontrôle SOUS verrou. Le contrôle précédent dans start_ticket_flow
            # améliore l'UX, celui-ci garantit réellement la limite en cas de double
            # clic, formulaire soumis deux fois ou deux interactions concurrentes.
            limit = int(ticket_type["max_per_member"] or 1)
            open_count = await count_genuinely_open_tickets(
                self.bot,
                guild,
                user.id,
                type_id,
            )
            if open_count >= limit:
                return await sx_panels.envoyer(
                    interaction,
                    sx_panels.depuis_embed(
                        embeds.warning(
                            f"Vous avez déjà **{open_count}** ticket(s) "
                            f"« {ticket_type['name']} » ouvert(s) (maximum : {limit})."
                        )
                    ),
                    ephemere=True,
                )

            return await self._create_ticket_locked(interaction, ticket_type, answers)

    async def _create_ticket_locked(self, interaction: discord.Interaction, ticket_type, answers: list):
        guild = interaction.guild
        user = interaction.user

        count_row = await self.bot.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id = ?", (guild.id,))
        number = (count_row["c"] or 0) + 1
        channel_name = format_channel_name(ticket_type["name_format"], user, number)

        # @everyone n'a JAMAIS accès : c'est la toute première ligne des overwrites, quoi
        # qu'il arrive dans la configuration du type de ticket.
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, manage_permissions=True),
        }
        staff_role = guild.get_role(ticket_type["staff_role_id"]) if ticket_type["staff_role_id"] else None
        if staff_role == guild.default_role:
            staff_role = None  # @everyone choisi comme équipe : le ticket serait public.
        if staff_role:
            overwrites[staff_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

        category = guild.get_channel(ticket_type["category_id"]) if ticket_type["category_id"] else None
        category = category if isinstance(category, discord.CategoryChannel) else None

        try:
            channel = await guild.create_text_channel(
                channel_name, overwrites=overwrites, category=category, reason=f"Ticket « {ticket_type['name']} » ouvert par {user}",
            )
        except discord.HTTPException:
            return await sx_panels.envoyer(interaction.followup, sx_panels.depuis_embed(embeds.error('Impossible de créer le salon (permissions du bot ou catégorie pleine).')), ephemere=True)

        try:
            cur = await self.bot.db.execute(
                "INSERT INTO tickets (guild_id, channel_id, user_id, status, category, type_id, priority, created_at, last_activity_at) "
                "VALUES (?, ?, ?, 'ouvert', ?, ?, 'normale', ?, ?)",
                (
                    guild.id,
                    channel.id,
                    user.id,
                    ticket_type["name"],
                    ticket_type["id"],
                    now(),
                    now(),
                ),
            )
            ticket_id = cur.lastrowid
        except Exception:
            # Le salon Discord existe déjà : si la persistance échoue, le garder
            # créerait un ticket orphelin que SentriX ne peut plus retrouver ni fermer.
            logger.exception(
                "Persistance du ticket impossible après création du salon guild=%s channel=%s user=%s type=%s.",
                guild.id,
                channel.id,
                user.id,
                ticket_type["id"],
            )
            try:
                await channel.delete(
                    reason="SentriX : rollback d'un ticket non persisté"
                )
            except discord.HTTPException:
                logger.exception(
                    "Rollback du salon ticket orphelin impossible guild=%s channel=%s.",
                    guild.id,
                    channel.id,
                )
            return await sx_panels.envoyer(
                interaction,
                sx_panels.depuis_embed(
                    embeds.error(
                        "Le ticket n'a pas pu être enregistré. "
                        "Aucun ticket incomplet n'a été conservé."
                    )
                ),
                ephemere=True,
            )
        for label, value in answers:
            if not value:
                continue
            try:
                await self.bot.db.execute(
                    "INSERT INTO ticket_answers (ticket_id, question_label, answer) VALUES (?, ?, ?)",
                    (ticket_id, label, value[:1000]),
                )
            except Exception:
                # La réponse du formulaire est secondaire par rapport au ticket déjà
                # créé. Une seule réponse défectueuse ne doit jamais transformer un
                # ticket valide en échec complet.
                logger.exception(
                    "Réponse de formulaire ticket non persistée ticket=%s label=%r.",
                    ticket_id,
                    label,
                )

        # Le panneau ticket utilise la même famille de composants que les
        # logs, avec une vraie bannière et une seule carte structurée.
        # Discord refuse content + Components V2 dans un même message :
        # les mentions sont intégrées au texte et autorisées explicitement.
        try:
            button_settings = await get_button_settings(self.bot, guild.id)
        except Exception:
            logger.exception(
                "Configuration des boutons ticket indisponible guild=%s ; valeurs par défaut utilisées.",
                guild.id,
            )
            button_settings = default_button_settings()

        intro = (
            ticket_type["open_message"]
            or f"Bonjour {user.mention}, un membre du staff vous répondra ici."
        )
        staff_ping = staff_role if (ticket_type["mention_staff"] and staff_role) else None
        control_card = sx_panels.avec_composants(
            ticket_panels_v3.opening_card(
                ticket_number=number,
                ticket_type=str(ticket_type["name"]),
                opener=user,
                description=intro,
                staff_role=staff_ping,
                answers=answers,
            ),
            TicketControlView(button_settings, self.bot),
        )
        try:
            await channel.send(
                view=control_card,
                files=control_card.fichiers(),
                allowed_mentions=discord.AllowedMentions(
                    users=[user],
                    roles=[staff_ping] if staff_ping else [],
                    everyone=False,
                    replied_user=False,
                ),
            )
        except discord.HTTPException:
            # Sans message de contrôle, le ticket est inutilisable. On revient à un
            # état propre au lieu de conserver salon + DB partiellement initialisés.
            logger.exception(
                "Message de contrôle ticket impossible guild=%s channel=%s ticket=%s ; rollback.",
                guild.id,
                channel.id,
                ticket_id,
            )
            try:
                await self.bot.db.execute(
                    "DELETE FROM ticket_answers WHERE ticket_id = ?",
                    (ticket_id,),
                )
                await self.bot.db.execute(
                    "DELETE FROM tickets WHERE id = ?",
                    (ticket_id,),
                )
            except Exception:
                logger.exception(
                    "Rollback DB du ticket #%s incomplet.",
                    ticket_id,
                )
            try:
                await channel.delete(
                    reason="SentriX : rollback d'un ticket sans message de contrôle"
                )
            except discord.HTTPException:
                logger.exception(
                    "Rollback du salon ticket #%s impossible channel=%s.",
                    ticket_id,
                    channel.id,
                )
            return await sx_panels.envoyer(
                interaction,
                sx_panels.depuis_embed(
                    embeds.error(
                        "Le ticket n'a pas pu être initialisé correctement. "
                        "La création a été annulée proprement."
                    )
                ),
                ephemere=True,
            )

        # Jayden, 27/10/2026 : une phrase et la vraie mention du salon, rien de
        # plus. Le panneau public n'est JAMAIS modifié : followup en éphémère
        # (après un defer d'update, edit_original_response réécrirait le panneau).
        texte = f"Votre ticket a bien été ouvert : {channel.mention}"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(
                    texte, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await interaction.response.send_message(
                    texte, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                )
        except (discord.NotFound, discord.HTTPException):
            logger.debug("Confirmation d'ouverture du ticket #%s non envoyée.", ticket_id, exc_info=True)

        ticket_extra = {
            "📂 Type": ticket_type["name"],
            "🔢 Numéro": f"#{number}",
            "🕒 Ouvert": f"<t:{int(now())}:F>",
        }
        if staff_role:
            ticket_extra["👥 Rôle support"] = staff_role.mention
        # Passe par la primitive plutôt que par log_action : l'ouverture gagne
        # ainsi sa ligne d'audit, sa référence citable et le bouton « Voir le
        # ticket ». Le titre était « 🎫 Ticket ouvert » et ne tombait juste que
        # par le repli de l'ancienne heuristique — « ferm » n'y figure pas. Le
        # type est explicite maintenant.
        #
        # « 📌 Salon » et « 🆔 Ticket » sont retirés d'ici : la primitive les
        # pose elle-même, à l'identique pour les quatorze événements. Les laisser
        # les aurait dupliqués dans l'embed.
        # Le journal part EN FOND. Personne n'attend son résultat : le ticket,
        # son salon et sa carte de contrôle existent déjà, et le membre a reçu
        # sa confirmation plus haut. L'attendre ici ajoutait son aller-retour
        # Discord au temps d'ouverture — mesuré 2,35 s en production, assez
        # lent pour que le bot le signale lui-même.
        #
        # La tâche garde une référence forte : sans elle, le ramasse-miettes
        # peut l'annuler avant la fin et le journal disparaîtrait en silence.
        async def _journaliser_en_fond() -> None:
            try:
                await tickets_service.journaliser_evenement(
                    self.bot,
                    guild,
                    "ticket_open",
                    ticket_id=ticket_id,
                    channel=channel,
                    # Pas de `cible` : sur une ouverture, l'auteur EST le membre
                    # concerné, et le renseigner deux fois afficherait la même
                    # personne sur deux champs côte à côte.
                    acteur=user,
                    extra=ticket_extra,
                )
            except Exception:
                # Le ticket et son message de contrôle existent déjà : une panne
                # du journal ne doit pas faire croire que l'ouverture a échoué.
                logger.exception(
                    "Journal d'ouverture ticket indisponible guild=%s ticket=%s.",
                    guild.id,
                    ticket_id,
                )

        tache = asyncio.create_task(_journaliser_en_fond())
        _TACHES_JOURNAL.add(tache)
        tache.add_done_callback(_TACHES_JOURNAL.discard)

    # ---------------------------------------------------------------- BOUTONS STAFF

    async def handle_control_button(self, interaction: discord.Interaction, key: str):
        # Log de diagnostic — voir en-tête du fichier : trace complète de chaque clic sur un
        # bouton de contrôle de ticket, pour retrouver précisément quelle interaction a
        # échoué (custom_id, utilisateur, serveur, ticket, durée) sans avoir à deviner.
        started = time.monotonic()
        guild_id = interaction.guild.id if interaction.guild else None
        user_id = interaction.user.id if interaction.user else None
        try:
            ticket = await self.get_ticket_by_channel(interaction.channel.id)
            if not ticket:
                return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error("Ce salon n'est pas (ou plus) un ticket.")), ephemere=True)
            if ticket["status"] != "ouvert" and key != "close":
                return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Ce ticket est fermé.')), ephemere=True)

            settings = await get_button_settings(self.bot, interaction.guild.id)
            cfg = settings.get(key, {})
            role_id = cfg.get("role_id")
            if role_id:
                role = interaction.guild.get_role(role_id)
                member = interaction.user
                allowed = (
                    (role and role in getattr(member, "roles", []))
                    or member.guild_permissions.manage_channels
                    or member.id == interaction.guild.owner_id
                )
                if not allowed:
                    return await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error(f"Seuls les membres avec le rôle {(role.mention if role else 'configuré')} peuvent utiliser ce bouton.")), ephemere=True)

            await self.touch_activity(ticket["id"])
            handler = getattr(self, f"btn_{key}", None)
            if handler:
                await handler(interaction, ticket)
            else:
                logger.warning(
                    "Bouton ticket_ctrl_%s cliqué mais aucun handler btn_%s n'existe (guild=%s, user=%s).",
                    key, key, guild_id, user_id,
                )
                if not interaction.response.is_done():
                    await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error("Ce bouton n'est pas encore relié à une action.")), ephemere=True)
        except discord.InteractionResponded:
            # Déjà répondu ailleurs (ex: double clic très rapide) — on ne relance jamais une
            # deuxième réponse dessus, Discord le refuserait de toute façon.
            logger.info("Interaction déjà répondue pour ticket_ctrl_%s (guild=%s, user=%s).", key, guild_id, user_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as e:
            logger.error("Erreur Discord sur ticket_ctrl_%s (guild=%s, user=%s) : %s", key, guild_id, user_id, e)
            if not interaction.response.is_done():
                try:
                    await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Une erreur Discord est survenue. Réessayez dans un instant.')), ephemere=True)
                except discord.HTTPException:
                    pass
        except Exception:
            # Ne JAMAIS laisser une exception inattendue empêcher toute réponse à
            # l'interaction : c'est exactement ce qui produit "L'application ne répond
            # plus" côté membre, sans aucune erreur visible côté staff.
            logger.error(
                "Exception non gérée sur ticket_ctrl_%s (guild=%s, user=%s, channel=%s) :\n%s",
                key, guild_id, user_id, getattr(interaction.channel, "id", None), traceback.format_exc(),
            )
            if not interaction.response.is_done():
                try:
                    await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.error('Une erreur inattendue est survenue. Le staff a été informé.')), ephemere=True)
                except discord.HTTPException:
                    pass
        finally:
            elapsed = time.monotonic() - started
            if elapsed > 2.0:
                logger.warning("Bouton ticket_ctrl_%s traité en %.2fs (guild=%s, user=%s) — proche ou au-delà du délai Discord.", key, elapsed, guild_id, user_id)
            else:
                logger.info("Bouton ticket_ctrl_%s traité en %.2fs (guild=%s, user=%s).", key, elapsed, guild_id, user_id)

    async def touch_activity(self, ticket_id: int):
        await self.bot.db.execute("UPDATE tickets SET last_activity_at = ? WHERE id = ?", (now(), ticket_id))

    async def btn_claim(self, interaction: discord.Interaction, ticket):
        cur = await self.bot.db.execute(
            "UPDATE tickets SET claimed_by = ? "
            "WHERE id = ? AND status = 'ouvert' AND claimed_by IS NULL",
            (interaction.user.id, ticket["id"]),
        )
        if getattr(cur, "rowcount", 0) == 1:
            return await sx_panels.envoyer(
                interaction.response,
                sx_panels.depuis_embed(
                    embeds.success(f'🙋 {interaction.user.mention} a pris en charge ce ticket.')
                ),
            )

        current = await self.bot.db.fetchone(
            "SELECT claimed_by, status FROM tickets WHERE id = ?",
            (ticket["id"],),
        )
        if not current or current["status"] != "ouvert":
            return await sx_panels.envoyer(
                interaction.response,
                sx_panels.depuis_embed(embeds.error("Ce ticket n'est plus ouvert.")),
                ephemere=True,
            )
        claimant = current["claimed_by"]
        if claimant == interaction.user.id:
            message = "Vous avez déjà pris en charge ce ticket."
        elif claimant:
            message = f"Ce ticket est déjà pris en charge par <@{claimant}>."
        else:
            message = "Impossible de prendre en charge ce ticket pour le moment."
        await sx_panels.envoyer(
            interaction.response,
            sx_panels.depuis_embed(embeds.info(message)),
            ephemere=True,
        )

    async def btn_unclaim(self, interaction: discord.Interaction, ticket):
        await self.bot.db.execute("UPDATE tickets SET claimed_by = NULL WHERE id = ?", (ticket["id"],))
        await sx_panels.envoyer(interaction.response, sx_panels.depuis_embed(embeds.success('↩️ Prise en charge annulée.')))

    async def btn_add(self, interaction: discord.Interaction, ticket):
        select = discord.ui.UserSelect(placeholder="➕ Choisir le membre à ajouter")
        view = discord.ui.View(timeout=60)

        async def cb(inter: discord.Interaction):
            member = select.values[0]
            await inter.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
            langue = await language_runtime.get_language(self.bot, inter.guild.id)
            confirmation = language_runtime.text_for_language(
                langue,
                f'{member.mention} a été ajouté au ticket.\n'
                f'**Ajouté par :** {inter.user.mention}',
                f'{member.mention} was added to the ticket.\n'
                f'**Added by:** {inter.user.mention}',
            )
            await sx_panels.envoyer(
                inter.response,
                sx_panels.depuis_embed(embeds.success(confirmation)),
            )
            # Journalisé APRÈS le succès, jamais avant : un ajout de membre dans
            # un salon privé est précisément ce qu'un audit doit pouvoir
            # reconstituer, et journaliser une tentative échouée le brouillerait.
            await tickets_service.journaliser_evenement(
                self.bot, inter.guild, "ticket_member_add",
                ticket_id=ticket["id"], channel=inter.channel,
                acteur=inter.user, cible=member,
            )

        select.callback = cb
        view.add_item(select)
        await interaction.response.send_message("Qui voulez-vous ajouter à ce ticket ?", view=view, ephemeral=True)

    async def btn_remove(self, interaction: discord.Interaction, ticket):
        select = discord.ui.UserSelect(placeholder="➖ Choisir le membre à retirer")
        view = discord.ui.View(timeout=60)

        async def cb(inter: discord.Interaction):
            member = select.values[0]
            if member.id == ticket["user_id"]:
                return await sx_panels.envoyer(inter.response, sx_panels.depuis_embed(embeds.error('Impossible de retirer le créateur du ticket.')), ephemere=True)
            await inter.channel.set_permissions(member, overwrite=None)
            langue = await language_runtime.get_language(self.bot, inter.guild.id)
            confirmation = language_runtime.text_for_language(
                langue,
                f'{member.mention} a été retiré du ticket.\n'
                f'**Retiré par :** {inter.user.mention}',
                f'{member.mention} was removed from the ticket.\n'
                f'**Removed by:** {inter.user.mention}',
            )
            await sx_panels.envoyer(
                inter.response,
                sx_panels.depuis_embed(embeds.success(confirmation)),
            )
            await tickets_service.journaliser_evenement(
                self.bot, inter.guild, "ticket_member_remove",
                ticket_id=ticket["id"], channel=inter.channel,
                acteur=inter.user, cible=member,
            )

        select.callback = cb
        view.add_item(select)
        await interaction.response.send_message("Qui voulez-vous retirer de ce ticket ?", view=view, ephemeral=True)

    async def btn_rename(self, interaction: discord.Interaction, ticket):
        await interaction.response.send_modal(TicketRenameModal(self, interaction.channel))

    async def btn_transfer(self, interaction: discord.Interaction, ticket):
        select = discord.ui.UserSelect(placeholder="🔀 Transférer à un membre du staff")
        view = discord.ui.View(timeout=60)

        async def cb(inter: discord.Interaction):
            member = select.values[0]
            ancien_id = ticket["claimed_by"]
            await self.bot.db.execute("UPDATE tickets SET claimed_by = ? WHERE id = ?", (member.id, ticket["id"]))
            await inter.channel.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
            await sx_panels.envoyer(inter.response, sx_panels.depuis_embed(embeds.success(f'🔀 Ticket transféré à {member.mention}.')))
            ancien = inter.guild.get_member(int(ancien_id)) if ancien_id else None
            await tickets_service.journaliser_evenement(
                self.bot, inter.guild, "ticket_transfer",
                ticket_id=ticket["id"], channel=inter.channel,
                acteur=inter.user, cible=member,
                # Qui perd la charge est l'information la plus utile d'un
                # transfert ; sans elle le journal dit seulement qui l'a reçue.
                extra={"↩️ Précédemment en charge": (ancien.mention if ancien else "personne")},
            )

        select.callback = cb
        view.add_item(select)
        await interaction.response.send_message("À quel membre du staff transférer ce ticket ?", view=view, ephemeral=True)

    async def btn_note(self, interaction: discord.Interaction, ticket):
        await interaction.response.send_modal(TicketNoteModal(self, ticket["id"]))

    async def btn_bump(self, interaction: discord.Interaction, ticket):
        owner = interaction.guild.get_member(ticket["user_id"])
        await interaction.response.send_message(f"🔔 {owner.mention if owner else 'Utilisateur'}, rappel : nous attendons votre réponse sur ce ticket.")
        await tickets_service.journaliser_evenement(
            self.bot, interaction.guild, "ticket_bump",
            ticket_id=ticket["id"], channel=interaction.channel,
            acteur=interaction.user, cible=owner,
        )

    async def btn_close(self, interaction: discord.Interaction, ticket):
        if await ask_close_reason(self.bot, interaction.guild.id):
            await interaction.response.send_modal(CloseReasonModal(self, ticket["id"]))
            return
        # Même circuit de fermeture sécurisé que le modal, sans popup inutile.
        await interaction.response.defer(ephemeral=True)
        await self.close_ticket(interaction, ticket["id"], "Non précisée")

    # ---------------------------------------------------------------- FERMETURE

    async def _fetch_transcript_text(self, channel: discord.TextChannel) -> str:
        return await tickets_service.fetch_transcript_text(channel)

    def _transcript_file(self, channel: discord.TextChannel, text: str) -> discord.File:
        return tickets_service.transcript_file(channel, text)

    async def generate_transcript(self, channel: discord.TextChannel) -> discord.File:
        text = await self._fetch_transcript_text(channel)
        ticket = await self.get_ticket_by_channel(channel.id)
        return ticket_transcript_html.transcript_html_file(
            channel, text,
            ticket_id=int(ticket["id"]) if ticket else None,
            subject=channel.name,
            created_at=ticket["created_at"] if ticket else None,
            closed_at=ticket["closed_at"] if ticket else None,
        )
    async def close_ticket(self, interaction: discord.Interaction, ticket_id: int, reason: str):
        ticket = await self.bot.db.fetchone("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
        if not ticket:
            return
        channel = interaction.guild.get_channel(ticket["channel_id"])
        if not channel:
            return
        ticket_type = await self.get_type(ticket["type_id"]) if ticket["type_id"] else None
        conf = await self.bot.db.get_guild_config(interaction.guild.id)

        close_cursor = await self.bot.db.execute(
            "UPDATE tickets SET status = 'ferme', closed_at = ?, locked = 1 "
            "WHERE id = ? AND status = 'ouvert'",
            (now(), ticket_id),
        )
        if getattr(close_cursor, "rowcount", 0) != 1:
            try:
                await interaction.response.send_message(
                    "Ce ticket est déjà fermé ou n'est plus disponible.",
                    ephemeral=True,
                )
            except discord.InteractionResponded:
                pass
            return

        owner_member, owner = await ticket_transcript_html.resolve_ticket_recipient(
            self.bot, interaction.guild, int(ticket["user_id"])
        )
        if owner_member:
            # CLOSE = le membre ne voit plus du tout le salon. Les permissions
            # staff/rôles du ticket restent intactes, donc le support garde accès.
            overwrite = channel.overwrites_for(owner_member)
            overwrite.view_channel = False
            overwrite.send_messages = False
            overwrite.read_message_history = False
            try:
                await channel.set_permissions(
                    owner_member,
                    overwrite=overwrite,
                    reason=f"Ticket fermé par {interaction.user}",
                )
            except discord.HTTPException:
                # Ne jamais annoncer un ticket fermé si Discord n'a pas appliqué
                # l'isolation demandée. On remet l'état précédent.
                await self.bot.db.execute(
                    "UPDATE tickets SET status='ouvert', closed_at=NULL, locked=0 "
                    "WHERE id=? AND status='ferme'",
                    (ticket_id,),
                )
                try:
                    await interaction.response.send_message(
                        "Impossible de fermer le ticket : Discord a refusé de masquer le salon au membre.",
                        ephemeral=True,
                    )
                except discord.InteractionResponded:
                    pass
                return

        # Une seule lecture de l'historique sert au message staff, au log et au DM.
        try:
            transcript_text = await self._fetch_transcript_text(channel)
        except discord.HTTPException:
            transcript_text = "Transcription indisponible (erreur lors de la lecture du salon)."

        # Fermer n'est PLUS supprimer : aucune tâche de suppression automatique
        # n'est programmée ici. Le salon reste invisible au membre jusqu'à ce
        # qu'un staff clique sur « Rouvrir » ou « Supprimer le salon ».
        try:
            closed_panel = sx_panels.avec_composants(
                sx_panels.depuis_embed(
                    embeds.warning(
                        f"Ticket fermé par {interaction.user.mention}.\n"
                        f"Raison : {reason}\n\n"
                        "Le membre ne peut plus voir ce salon. "
                        "Le staff peut le **rouvrir** ou le **supprimer définitivement**."
                    )
                ),
                tickets_service.vue_ticket_ferme(ticket_id),
            )
            await sx_panels.envoyer(
                channel,
                closed_panel,
            )
        except discord.HTTPException:
            pass

        log_e = embeds.log_entry(
            "🔒 Ticket fermé", 0xED4245, cible=owner or ticket["user_id"], acteur=interaction.user, raison=reason,
            extra={"📌 Salon": channel.mention},
        )
        log_channel_id = ticket_type["log_channel_id"] if ticket_type else None
        target_channel = channel.guild.get_channel(log_channel_id) if log_channel_id else None
        if not target_channel:
            log_conf = await self.bot.db.get_guild_config(interaction.guild.id)
            fallback_id = log_conf["ticket_log_channel"] if log_conf else None
            target_channel = channel.guild.get_channel(fallback_id) if fallback_id else None
        if target_channel:
            try:
                await sx_panels.envoyer(target_channel, sx_panels.depuis_embed(log_e))
            except discord.HTTPException:
                await helpers.send_log(self.bot, interaction.guild, "moderation", log_e)
        else:
            await helpers.send_log(self.bot, interaction.guild, "moderation", log_e)

        if owner and (not conf or conf["ticket_transcript_dm"]):
            try:
                transcript_url = await ticket_transcript_links.publish_link(
                    self.bot, ticket_id=ticket_id, guild_id=interaction.guild.id,
                    channel_id=channel.id, channel_name=channel.name,
                    transcript_text=transcript_text, viewer_id=owner.id,
                    closer_name=str(interaction.user), close_reason=reason,
                )
                await ticket_transcript_html.send_closure_dm(
                    owner, interaction.guild, channel, transcript_text,
                    ticket_id=ticket_id, created_at=ticket["created_at"],
                    closed_at=now(), closer=interaction.user, reason=reason,
                    subject=await self._sujet_du_ticket(ticket, channel), transcript_url=transcript_url,
                )
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning(
                    "Ticket #%s : MP HTML refusé au membre %s (%s).",
                    ticket_id, ticket["user_id"], type(exc).__name__,
                )
            if not conf or conf["ticket_rating_enabled"]:
                try:
                    await owner.send(
                        content="Pouvez-vous noter le support reçu ?", view=RatingView(self, ticket_id),
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass

    async def _sujet_du_ticket(self, ticket, channel) -> str:
        """La catégorie choisie par le membre (« Aide »), sinon le nom du salon."""
        try:
            type_id = ticket["type_id"]
        except (KeyError, IndexError, TypeError):
            type_id = None
        if type_id:
            try:
                row = await self.get_type(int(type_id))
                if row and row["name"]:
                    return str(row["name"])
            except Exception:
                logger.debug("Type du ticket illisible pour le MP.", exc_info=True)
        return str(getattr(channel, "name", "") or "")

    async def _auto_delete(self, channel: discord.TextChannel, ticket_id: int, delay: int):
        await asyncio.sleep(delay)
        current = await self.bot.db.fetchone("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
        if not current or current["status"] != "ferme":
            return  # rouvert entre-temps (+ticket-reopen), on annule la suppression
        await self.bot.db.execute("UPDATE tickets SET status = 'supprime' WHERE id = ?", (ticket_id,))
        # ATTENTION — cette méthode est REMPLACÉE au démarrage par
        # cogs/v17_tickets_logs.py::auto_delete_v17, qui la réimplémente avec
        # une fenêtre de réouverture et n'appelle jamais celle-ci. Mesuré sur le
        # bot booté le 28/09/2026 : _auto_delete pointe sur v17_tickets_logs.py.
        # Le journal ticket_delete est donc posé LÀ-BAS, pas ici. En ajouter un
        # ici donnerait un journal qui ne s'exécute jamais — ou, si l'ordre de
        # chargement changeait un jour, deux journaux pour une suppression.
        try:
            await channel.delete(reason="Ticket fermé : suppression automatique.")
        except discord.HTTPException:
            pass

    # ---------------------------------------------------------------- FERMETURE AUTOMATIQUE (INACTIVITÉ)

    @tasks.loop(minutes=15)
    async def check_autoclose(self):
        try:
            rows = await self.bot.db.fetchall(
                "SELECT t.*, tt.autoclose_hours, tt.log_channel_id FROM tickets t "
                "JOIN ticket_types tt ON tt.id = t.type_id "
                "WHERE t.status = 'ouvert' AND tt.autoclose_hours > 0"
            )
        except Exception:
            logger.exception(
                "Lecture des tickets à fermer automatiquement impossible ; "
                "nouvel essai au prochain cycle."
            )
            return

        for row in rows:
            try:
                await self._process_autoclose_row(row)
            except Exception:
                logger.exception(
                    "Auto-fermeture du ticket #%s impossible ; les autres tickets "
                    "continuent d'être traités.",
                    row["id"],
                )

    async def _process_autoclose_row(self, row) -> None:
        if row["last_activity_at"] is None:
            return

        elapsed = now() - row["last_activity_at"]
        if elapsed < row["autoclose_hours"] * 3600:
            return

        guild, etat = cluster.etat_serveur(self.bot, row["guild_id"])
        if guild is None and etat != cluster.PARTI:
            return  # autre processus ou serveur indisponible : le ticket n'est pas perdu
        channel = guild.get_channel(row["channel_id"]) if guild else None
        if not guild or not channel:
            await self.bot.db.execute(
                "UPDATE tickets SET status = 'supprime' WHERE id = ?",
                (row["id"],),
            )
            return

        cursor = await self.bot.db.execute(
            "UPDATE tickets SET status = 'ferme', closed_at = ?, locked = 1 "
            "WHERE id = ? AND status = 'ouvert'",
            (now(), row["id"]),
        )
        if getattr(cursor, "rowcount", 0) != 1:
            return

        owner_member, owner = await ticket_transcript_html.resolve_ticket_recipient(
            self.bot, guild, int(row["user_id"])
        ) if row["user_id"] else (None, None)
        if owner_member is not None:
            overwrite = channel.overwrites_for(owner_member)
            overwrite.view_channel = False
            overwrite.send_messages = False
            overwrite.read_message_history = False
            try:
                await channel.set_permissions(
                    owner_member,
                    overwrite=overwrite,
                    reason="Ticket fermé automatiquement pour inactivité",
                )
            except discord.HTTPException:
                await self.bot.db.execute(
                    "UPDATE tickets SET status='ouvert', closed_at=NULL, locked=0 "
                    "WHERE id=? AND status='ferme'",
                    (row["id"],),
                )
                return

        transcript_text = ""
        closed_at = int(now())
        try:
            transcript_text = await self._fetch_transcript_text(channel)
        except Exception:
            logger.exception(
                "Transcription auto-close indisponible pour le ticket #%s.",
                row["id"],
            )

        # Une fermeture automatique archive elle aussi la conversation,
        # même lorsque l'envoi des transcriptions en MP est désactivé.
        try:
            await ticket_transcript_links.store_archive(
                self.bot, ticket_id=int(row["id"]), guild_id=guild.id,
                channel_id=int(channel.id), channel_name=channel.name,
                transcript_text=transcript_text,
            )
        except Exception:
            logger.exception("Archive web d'auto-fermeture ticket #%s indisponible.", row["id"])

        try:
            # Même interface que les fermetures manuelles, sans ancienne carte
            # verte "Vérification nécessaire" ni boutons de copie inutiles.
            duration = tickets_service.duree_du_ticket(row)
            panel = sx_panels.avec_composants(
                ticket_panels_v3.closed_card(
                    ticket_id=int(row["id"]),
                    opener_id=int(row["user_id"]),
                    closer=self.bot.user,
                    reason="Inactivité : délai configuré dépassé.",
                    duration=duration,
                    transcript_filename=None,
                    avatar_url=str(owner.display_avatar.url) if owner else None,
                    claimed_by_id=int(row["claimed_by"]) if row["claimed_by"] else None,
                    closed_at=int(now()),
                ),
                tickets_service.vue_ticket_ferme(row["id"]),
            )
            await sx_panels.envoyer(
                channel, panel, allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.warning(
                "Message d'auto-fermeture non envoyé pour le ticket #%s.",
                row["id"],
                exc_info=True,
            )

        try:
            await tickets_service.journaliser_evenement(
                self.bot,
                guild,
                "ticket_autoclose",
                ticket_id=row["id"],
                channel=channel,
                cible=owner,
                raison=f"Aucune activité depuis {helpers.format_duration(int(elapsed))}.",
                extra={
                    "⏳ Seuil configuré": helpers.format_duration(
                        int(row["autoclose_hours"]) * 3600
                    ),
                    "État": "Fermé · suppression manuelle",
                },
            )
        except Exception:
            logger.exception(
                "Journal auto-close indisponible pour le ticket #%s.",
                row["id"],
            )

        # Le membre reçoit la même fiche HTML que pour une fermeture manuelle.
        # Les MP sont facultatifs, conformément au réglage du serveur.
        if owner:
            try:
                conf = await self.bot.db.get_guild_config(guild.id)
                if not conf or conf["ticket_transcript_dm"]:
                    reason = "Inactivité : délai configuré dépassé."
                    transcript_url = await ticket_transcript_links.publish_link(
                        self.bot, ticket_id=int(row["id"]), guild_id=guild.id,
                        channel_id=channel.id, channel_name=channel.name,
                        transcript_text=transcript_text, viewer_id=owner.id,
                        closer_name="SentriX", close_reason=reason,
                    )
                    await ticket_transcript_html.send_closure_dm(
                        owner, guild, channel, transcript_text,
                        ticket_id=int(row["id"]), created_at=row["created_at"],
                        closed_at=closed_at, closer="SentriX",
                        reason=reason, subject=await self._sujet_du_ticket(row, channel),
                        transcript_url=transcript_url,
                    )
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning(
                    "Ticket #%s : MP HTML auto-close refusé au membre %s (%s).",
                    row["id"], row["user_id"], type(exc).__name__,
                )
            except Exception:
                logger.exception("MP de fermeture automatique impossible pour ticket #%s.", row["id"])

        # Important : auto-close ferme le ticket, mais ne détruit jamais le salon.
        # La suppression reste une action staff explicite via le bouton rouge.

    @check_autoclose.before_loop
    async def before_check_autoclose(self):
        await self.bot.wait_until_ready()

    @check_autoclose.error
    async def check_autoclose_error(self, error: BaseException) -> None:
        logger.error(
            "Boucle check_autoclose interrompue (%r) ; relance automatique.",
            error,
        )
        self.check_autoclose.restart()

    @commands.hybrid_command(name="ticket-reopen", description="Rouvrir un ticket fermé et rendre le salon au membre.", with_app_command=False)
    @checks.has_permission_or_modrole("manage_channels")
    async def ticket_reopen(self, ctx: commands.Context):
        ticket = await self.get_ticket_by_channel(ctx.channel.id)
        if not ticket:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error("Ce salon n'est pas un ticket. Lancez la commande dans le salon du ticket concerné.")))
        if ticket["status"] != "ferme":
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error("Ce ticket n'est pas fermé.")))
        # Compare-and-set sur le statut : deux +ticket-reopen simultanés passaient
        # tous les deux le contrôle ci-dessus et rouvraient deux fois. Le second
        # journaliserait une réouverture qui n'a rien rouvert.
        curseur = await self.bot.db.execute(
            "UPDATE tickets SET status = 'ouvert', closed_at = NULL, locked = 0, last_activity_at = ? "
            "WHERE id = ? AND status = 'ferme'",
            (now(), ticket["id"]),
        )
        if getattr(curseur, "rowcount", 0) != 1:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.warning("Ce ticket vient d'être rouvert par quelqu'un d'autre.")))
        owner = ctx.guild.get_member(ticket["user_id"])
        if owner:
            overwrite = ctx.channel.overwrites_for(owner)
            overwrite.view_channel = True
            overwrite.send_messages = True
            overwrite.read_message_history = True
            try:
                await ctx.channel.set_permissions(
                    owner,
                    overwrite=overwrite,
                    reason=f"Ticket rouvert par {getattr(ctx, 'author', 'staff')}",
                )
            except discord.HTTPException:
                await self.bot.db.execute(
                    "UPDATE tickets SET status='ferme', closed_at=?, locked=1 WHERE id=?",
                    (now(), ticket["id"]),
                )
                return await sx_panels.envoyer(
                    ctx,
                    sx_panels.depuis_embed(
                        embeds.error("Discord a refusé de rendre le ticket visible au membre.")
                    ),
                )
        reference = await tickets_service.journaliser_evenement(
            self.bot, ctx.guild, "ticket_reopen",
            ticket_id=ticket["id"], channel=ctx.channel,
            # getattr et non ctx.author : à ce point le ticket EST déjà rouvert
            # en base. Toute exception levée ici transformerait une réouverture
            # réussie en erreur affichée au staff — la faute exacte que ce lot
            # est censé supprimer. Un Context réel a toujours .author ; ce qui
            # appelle sans en avoir un n'a pas à en pâtir.
            acteur=getattr(ctx, "author", None), cible=owner,
            extra={"👁️ Visibilité membre": "rétablie"},
        )
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f'🔓 Le ticket a été rouvert.\nRéférence : `{reference}`')))

    # ---------------------------------------------------------------- COMMANDES : OUVERTURE (MEMBRES)

    @commands.hybrid_command(name="ticket", description="Ouvrir un ticket de support.")
    async def ticket_cmd(self, ctx: commands.Context):
        """Point d'entrée pour un membre qui veut ouvrir un ticket sans passer par un panel
        déjà envoyé dans un salon. Tout vient de la base de données (panels/types actifs
        sur CE serveur) — rien n'est jamais écrit en dur, exactement comme les panels."""
        if not ctx.guild:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error('Cette commande doit être utilisée dans un serveur.')))

        panels = await self.bot.db.fetchall(
            "SELECT * FROM ticket_panels_v2 WHERE guild_id = ? AND enabled = 1", (ctx.guild.id,)
        )
        available = []
        for p in panels:
            types = await self.get_panel_types(p["id"])
            if types:
                available.append((p, types))

        if not available:
            # Impasse frequente : le membre veut de l'aide et tombe sur un refus.
            # Le panneau dit qui peut debloquer la situation et avec quoi.
            return await sx_panels.envoyer(
                ctx,
                sx_panels.Panneau(
                    titre="Tickets",
                    sous_titre="Aucun panel de ticket n'est encore configuré sur ce serveur.",
                    kind="warning",
                    sections=[
                        sx_panels.Section(
                            "Ce que cela veut dire",
                            [
                                sx_panels.Ligne(
                                    "Pour vous",
                                    "Il n'y a pas encore de canal de support à ouvrir",
                                ),
                                sx_panels.Ligne(
                                    "Ce n'est pas une erreur",
                                    "Rien n'a échoué : la fonctionnalité n'est simplement pas activée",
                                ),
                            ],
                        ),
                        sx_panels.Section(
                            "Pour le staff",
                            [
                                sx_panels.Ligne("`/setup`", "Onglet Fonctions, puis Tickets"),
                                sx_panels.Ligne("Bouton Nouveau panel", "Créer puis configurer un panel sans commande cachée"),
                            ],
                        ),
                    ],
                    pied="Tickets",
                ),
                ephemere=bool(ctx.interaction),
            )

        if len(available) == 1:
            panel, types = available[0]
            return await sx_panels.envoyer(ctx, await self.build_public_panel(panel, types), ephemere=bool(ctx.interaction))

        # Plusieurs panels actifs sur ce serveur : on laisse d'abord choisir la catégorie
        # (les options du menu viennent toutes de la DB, jamais du code).
        e = embeds.neutral("🎫 Ouvrir un ticket", "Sélectionnez la catégorie correspondant à votre demande.")
        view = discord.ui.View(timeout=180)
        options = [
            discord.SelectOption(label=p["name"][:100], value=str(p["id"]), description=(p["description"] or "")[:100] or None)
            for p, _t in available[:25]
        ]
        select = discord.ui.Select(placeholder="Choisissez une catégorie", options=options)

        async def on_pick(inter: discord.Interaction):
            panel_id = int(select.values[0])
            panel, types = next((p, t) for p, t in available if p["id"] == panel_id)
            # build_panel_embed n'existe plus depuis le 30/09 (build_public_panel) :
            # chaque choix de catégorie échouait en production (23/10/2026).
            await sx_panels.editer(inter.response, await self.build_public_panel(panel, types))

        select.callback = on_pick
        view.add_item(select)
        await sx_panels.envoyer(ctx, sx_panels.avec_composants(sx_panels.depuis_embed(e), view), ephemeral=True if ctx.interaction else False)

    # ---------------------------------------------------------------- COMMANDES : HUB

    @commands.hybrid_command(name="ticketsetup", description="Ouvrir le menu de configuration complet du système de tickets.")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketsetup(self, ctx: commands.Context):
        e = embeds.brand(
            "🎫 Configuration des tickets",
            "Menu privé — utilisez les boutons ci-dessous pour gérer les panels, types de tickets et boutons staff. Toutes les actions proposées ici correspondent à des fonctions réellement disponibles.",
        )
        panels = await self.bot.db.fetchall("SELECT * FROM ticket_panels_v2 WHERE guild_id = ?", (ctx.guild.id,))
        types = await self.bot.db.fetchall("SELECT * FROM ticket_types WHERE guild_id = ?", (ctx.guild.id,))
        open_tickets = await self.bot.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id = ? AND status = 'ouvert'", (ctx.guild.id,))
        e.add_field(name="📋 Panels", value=str(len(panels)), inline=True)
        e.add_field(name="🎫 Types de tickets", value=str(len(types)), inline=True)
        e.add_field(name="📬 Tickets ouverts", value=str(open_tickets["c"]), inline=True)
        await sx_panels.envoyer(ctx, sx_panels.avec_composants(sx_panels.depuis_embed(e), TicketSetupHubView(self, ctx.author.id)), ephemeral=True if ctx.interaction else False)

    # ---------------------------------------------------------------- COMMANDES : PANELS

    @commands.hybrid_group(name="ticketpanel", description="Gérer les panels de tickets.")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel(self, ctx: commands.Context):
        await self.list_panels(ctx)

    async def list_panels(self, ctx_or_interaction):
        guild = ctx_or_interaction.guild
        panels = await self.bot.db.fetchall("SELECT * FROM ticket_panels_v2 WHERE guild_id = ?", (guild.id,))
        e = embeds.neutral("📋 Panels de tickets")
        if not panels:
            e.description = "Aucun panneau créé. Utilisez le bouton **Nouveau panneau**."
        else:
            for p in panels:
                types_count = await self.bot.db.fetchone("SELECT COUNT(*) c FROM ticket_types WHERE panel_id = ?", (p["id"],))
                channel = guild.get_channel(p["channel_id"]) if p["channel_id"] else None
                state = "● Actif" if p["enabled"] else "⏸️ Désactivé"
                e.add_field(
                    name=f"{p['name']} (#{p['id']})",
                    value=f"{state} • {types_count['c']} type(s) • Salon : {channel.mention if channel else 'Non défini'}",
                    inline=False,
                )
        auteur = getattr(ctx_or_interaction, "user", None) or ctx_or_interaction.author
        await self._reply(ctx_or_interaction, e, ChoisirPanneauView(self, panels, auteur.id) if panels else None)

    async def _reply(self, target, embed, view=None):
        """Reponse des commandes de tickets.

        Sans vue, l'embed devient un panneau : ses champs se transforment en
        sections. Avec une vue classique, il reste un embed — un message
        Components V2 ne peut pas porter de View, et la vue sert ici a agir sur
        le ticket. Perdre le bouton pour gagner une banniere serait un mauvais
        echange.
        """
        if view is not None:
            if isinstance(target, discord.Interaction):
                if target.response.is_done():
                    return await sx_panels.envoyer(target.followup, sx_panels.avec_composants(sx_panels.depuis_embed(embed), view), ephemere=True)
                return await sx_panels.envoyer(target.response, sx_panels.avec_composants(sx_panels.depuis_embed(embed), view), ephemere=True)
            return await sx_panels.envoyer(target, sx_panels.avec_composants(sx_panels.depuis_embed(embed), view))

        panneau = sx_panels.depuis_embed(embed)
        return await sx_panels.envoyer(
            target, panneau, ephemere=isinstance(target, discord.Interaction)
        )

    @ticketpanel.command(name="create", description="Créer un nouveau panel de tickets.")
    @app_commands.describe(nom="Le nom interne du panel (pour le retrouver dans les autres commandes)")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_create(self, ctx: commands.Context, *, nom: str):
        if await self.get_panel_by_name(ctx.guild.id, nom):
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Un panel nommé « {nom} » existe déjà.')))
        panel_id = await self.create_panel(ctx.guild.id, nom)
        await sx_panels.envoyer(ctx, await self.ecran_panneau(ctx.guild, panel_id, ctx.author.id))

    @ticketpanel.command(name="edit", description="Modifier un panel existant.")
    @app_commands.describe(nom="Le nom du panel à modifier")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_edit(self, ctx: commands.Context, *, nom: str):
        panel = await self.get_panel_by_name(ctx.guild.id, nom)
        if not panel:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {nom} ».')))
        await sx_panels.envoyer(ctx, await self.ecran_panneau(ctx.guild, panel["id"], ctx.author.id))

    @ticketpanel.command(name="delete", description="Supprimer un panel (et ses types de tickets).")
    @app_commands.describe(nom="Le nom du panel à supprimer")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_delete(self, ctx: commands.Context, *, nom: str):
        panel = await self.get_panel_by_name(ctx.guild.id, nom)
        if not panel:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {nom} ».')))
        types = await self.get_panel_types(panel["id"])
        type_ids = [t["id"] for t in types]
        for tid in type_ids:
            await self.bot.db.execute("DELETE FROM ticket_form_questions WHERE ticket_type_id = ?", (tid,))
        await self.bot.db.execute("DELETE FROM ticket_types WHERE panel_id = ?", (panel["id"],))
        await self.bot.db.execute("DELETE FROM ticket_panels_v2 WHERE id = ?", (panel["id"],))
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f"Panel **{panel['name']}** supprimé.")))

    @ticketpanel.command(name="list", description="Lister tous les panels du serveur.")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_list(self, ctx: commands.Context):
        await self.list_panels(ctx)

    @ticketpanel.command(name="preview", description="Prévisualiser un panel (visible uniquement par vous).")
    @app_commands.describe(nom="Le nom du panel à prévisualiser")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_preview(self, ctx: commands.Context, *, nom: str):
        panel = await self.get_panel_by_name(ctx.guild.id, nom)
        if not panel:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {nom} ».')))
        types = await self.get_panel_types(panel["id"])
        if not types:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.warning("Ce panel n'a aucun type de ticket.")))
        await sx_panels.envoyer(ctx, await self.build_public_panel(panel, types), ephemere=bool(ctx.interaction))

    @ticketpanel.command(name="send", description="Envoyer (ou mettre à jour) un panel dans son salon configuré.")
    @app_commands.describe(nom="Le nom du panel à envoyer")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_send(self, ctx: commands.Context, *, nom: str):
        panel = await self.get_panel_by_name(ctx.guild.id, nom)
        if not panel:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {nom} ».')))
        if ctx.interaction:
            await self.send_panel(ctx.interaction, panel["id"])
        else:
            if not panel["channel_id"]:
                return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error("Choisissez d’abord un salon depuis l’éditeur du panneau, dans `/setup` puis Tickets.")))
            types = await self.get_panel_types(panel["id"])
            if not types:
                return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error("Ce panel n'a aucun type de ticket.")))
            channel = ctx.guild.get_channel(panel["channel_id"])
            msg = await sx_panels.envoyer(channel, await self.build_public_panel(panel, types))
            await self.bot.db.execute("UPDATE ticket_panels_v2 SET message_id = ? WHERE id = ?", (msg.id, panel["id"]))
            await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f'📤 Panel envoyé dans {channel.mention}.')))

    @ticketpanel.command(name="duplicate", description="Dupliquer un panel existant (avec ses types de tickets).")
    @app_commands.describe(nom="Le nom du panel à dupliquer", nouveau_nom="Le nom du panel dupliqué")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_duplicate(self, ctx: commands.Context, nom: str, *, nouveau_nom: str):
        panel = await self.get_panel_by_name(ctx.guild.id, nom)
        if not panel:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {nom} ».')))
        if await self.get_panel_by_name(ctx.guild.id, nouveau_nom):
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Un panel nommé « {nouveau_nom} » existe déjà.')))
        cur = await self.bot.db.execute(
            "INSERT INTO ticket_panels_v2 (guild_id, name, title, description, color, image_url, thumbnail_url, footer_text, style, max_per_member, banner_enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ctx.guild.id, nouveau_nom, panel["title"], panel["description"], panel["color"], panel["image_url"],
             panel["thumbnail_url"], panel["footer_text"], panel["style"], panel["max_per_member"], panel["banner_enabled"], now()),
        )
        new_panel_id = cur.lastrowid
        types = await self.get_panel_types(panel["id"])
        for t in types:
            cur2 = await self.bot.db.execute(
                "INSERT INTO ticket_types (panel_id, guild_id, name, description, emoji, button_label, button_style, staff_role_id, "
                "category_id, name_format, open_message, max_per_member, autoclose_hours, log_channel_id, mention_staff, use_form, form_title, position) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (new_panel_id, ctx.guild.id, t["name"], t["description"], t["emoji"], t["button_label"], t["button_style"],
                 t["staff_role_id"], t["category_id"], t["name_format"], t["open_message"], t["max_per_member"],
                 t["autoclose_hours"], t["log_channel_id"], t["mention_staff"], t["use_form"], t["form_title"], t["position"]),
            )
            new_type_id = cur2.lastrowid
            questions = await self.bot.db.fetchall("SELECT * FROM ticket_form_questions WHERE ticket_type_id = ?", (t["id"],))
            for q in questions:
                await self.bot.db.execute(
                    "INSERT INTO ticket_form_questions (ticket_type_id, position, label, placeholder, style, required, min_length, max_length) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (new_type_id, q["position"], q["label"], q["placeholder"], q["style"], q["required"], q["min_length"], q["max_length"]),
                )
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f'Panel **{nom}** dupliqué en **{nouveau_nom}** (#{new_panel_id}) avec {len(types)} type(s) de ticket.')))

    @commands.hybrid_command(name="ticketpanel-toggle", description="Activer ou désactiver un panel.", with_app_command=False)
    @app_commands.describe(nom="Le nom du panel")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketpanel_toggle(self, ctx: commands.Context, *, nom: str):
        panel = await self.get_panel_by_name(ctx.guild.id, nom)
        if not panel:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {nom} ».')))
        new_val = 0 if panel["enabled"] else 1
        await self.bot.db.execute("UPDATE ticket_panels_v2 SET enabled = ? WHERE id = ?", (new_val, panel["id"]))
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f"Panel **{nom}** {('activé ●' if new_val else 'désactivé ⏸️')}.")))

    # ---------------------------------------------------------------- COMMANDES : TYPES

    @commands.hybrid_group(name="tickettype", description="Gérer les types de tickets.")
    @checks.is_owner_or_admin_for("tickets")
    async def tickettype(self, ctx: commands.Context):
        await self.list_types(ctx, panel_id=None)

    async def list_types(self, ctx_or_interaction, panel_id: int | None):
        guild = ctx_or_interaction.guild
        if panel_id:
            types = await self.get_panel_types(panel_id)
        else:
            types = await self.bot.db.fetchall("SELECT * FROM ticket_types WHERE guild_id = ? ORDER BY panel_id, position", (guild.id,))
        e = embeds.neutral("🎫 Types de tickets")
        if not types:
            e.description = "Aucun type de ticket créé. Dans `/setup` puis Tickets, ouvrez un panneau puis utilisez **Ajouter un type de ticket**."
        else:
            for t in types:
                staff = f"<@&{t['staff_role_id']}>" if t["staff_role_id"] else "Aucun"
                e.add_field(
                    name=f"{t['emoji'] or '🎫'} {t['name']} (#{t['id']})",
                    value=f"Staff : {staff} • Formulaire : {'Oui' if t['use_form'] else 'Non'} • Max/membre : {t['max_per_member']}",
                    inline=False,
                )
        await self._reply(ctx_or_interaction, e)

    @tickettype.command(name="add", description="Ajouter un type de ticket à un panel.")
    @app_commands.describe(panel="Le nom du panel", nom="Le nom de ce type de ticket (ex: Support)")
    @checks.is_owner_or_admin_for("tickets")
    async def tickettype_add(self, ctx: commands.Context, panel: str, *, nom: str):
        panel_row = await self.get_panel_by_name(ctx.guild.id, panel)
        if not panel_row:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun panel nommé « {panel} ».')))
        if await self.get_type_by_name(ctx.guild.id, nom):
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Un type nommé « {nom} » existe déjà sur ce serveur.')))
        type_id = await self.add_type(ctx.guild.id, panel_row["id"], nom)
        e = embeds.success(f"Type **{nom}** créé sur le panel « {panel} » (#{type_id}). Configurez-le ci-dessous.")
        await sx_panels.envoyer(ctx, sx_panels.avec_composants(sx_panels.depuis_embed(e), TypeEditView(self, type_id, ctx.author.id)))

    @tickettype.command(name="edit", description="Modifier un type de ticket.")
    @app_commands.describe(nom="Le nom du type de ticket à modifier")
    @checks.is_owner_or_admin_for("tickets")
    async def tickettype_edit(self, ctx: commands.Context, *, nom: str):
        t = await self.get_type_by_name(ctx.guild.id, nom)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {nom} ».')))
        e = embeds.neutral(f"⚙️ Modifier le type « {t['name']} »", "Choisissez ce que vous voulez modifier.")
        await sx_panels.envoyer(ctx, sx_panels.avec_composants(sx_panels.depuis_embed(e), TypeEditView(self, t['id'], ctx.author.id)))

    @tickettype.command(name="remove", description="Supprimer un type de ticket.")
    @app_commands.describe(nom="Le nom du type de ticket à supprimer")
    @checks.is_owner_or_admin_for("tickets")
    async def tickettype_remove(self, ctx: commands.Context, *, nom: str):
        t = await self.get_type_by_name(ctx.guild.id, nom)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {nom} ».')))
        await self.bot.db.execute("DELETE FROM ticket_form_questions WHERE ticket_type_id = ?", (t["id"],))
        await self.bot.db.execute("DELETE FROM ticket_types WHERE id = ?", (t["id"],))
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f"Type **{t['name']}** supprimé.")))

    @tickettype.command(name="list", description="Lister tous les types de tickets du serveur.")
    @checks.is_owner_or_admin_for("tickets")
    async def tickettype_list(self, ctx: commands.Context):
        await self.list_types(ctx, panel_id=None)

    # ---------------------------------------------------------------- COMMANDES : FORMULAIRES

    @commands.hybrid_group(name="ticketform", description="Gérer le formulaire d'un type de ticket.")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketform(self, ctx: commands.Context):
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.info('La gestion publique des formulaires se fait dans `/setup` puis Tickets, depuis l’éditeur du type de ticket.')))

    @ticketform.command(name="add", description="Ajouter une question au formulaire d'un type de ticket (max 5).")
    @app_commands.describe(type_ticket="Le nom du type de ticket")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketform_add(self, ctx: commands.Context, *, type_ticket: str):
        t = await self.get_type_by_name(ctx.guild.id, type_ticket)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {type_ticket} ».')))
        if ctx.interaction:
            await ctx.interaction.response.send_modal(FormQuestionModal(self, t["id"]))
        else:
            await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.warning('Utilisez la version slash `/ticketform add` pour ouvrir le formulaire (obligatoire pour un modal Discord).')))

    @ticketform.command(name="edit", description="Modifier une question existante.")
    @app_commands.describe(type_ticket="Le nom du type de ticket", position="La position de la question (1, 2, 3...)")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketform_edit(self, ctx: commands.Context, type_ticket: str, position: int):
        t = await self.get_type_by_name(ctx.guild.id, type_ticket)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {type_ticket} ».')))
        questions = await self.bot.db.fetchall("SELECT * FROM ticket_form_questions WHERE ticket_type_id = ? ORDER BY position", (t["id"],))
        if position < 1 or position > len(questions):
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Position invalide (ce type a {len(questions)} question(s)).')))
        question = questions[position - 1]
        if ctx.interaction:
            await ctx.interaction.response.send_modal(FormQuestionModal(self, t["id"], question=question))
        else:
            await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.warning('Utilisez la version slash `/ticketform edit` pour ouvrir le formulaire (obligatoire pour un modal Discord).')))

    @ticketform.command(name="remove", description="Supprimer une question du formulaire.")
    @app_commands.describe(type_ticket="Le nom du type de ticket", position="La position de la question (1, 2, 3...)")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketform_remove(self, ctx: commands.Context, type_ticket: str, position: int):
        t = await self.get_type_by_name(ctx.guild.id, type_ticket)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {type_ticket} ».')))
        questions = await self.bot.db.fetchall("SELECT * FROM ticket_form_questions WHERE ticket_type_id = ? ORDER BY position", (t["id"],))
        if position < 1 or position > len(questions):
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Position invalide (ce type a {len(questions)} question(s)).')))
        question = questions[position - 1]
        await self.bot.db.execute("DELETE FROM ticket_form_questions WHERE id = ?", (question["id"],))
        remaining = await self.bot.db.fetchall("SELECT * FROM ticket_form_questions WHERE ticket_type_id = ? ORDER BY position", (t["id"],))
        for i, q in enumerate(remaining):
            await self.bot.db.execute("UPDATE ticket_form_questions SET position = ? WHERE id = ?", (i, q["id"]))
        if not remaining:
            await self.bot.db.execute("UPDATE ticket_types SET use_form = 0 WHERE id = ?", (t["id"],))
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f"Question « {question['label']} » supprimée.")))

    # ---------------------------------------------------------------- RÉGLAGES RAPIDES

    @commands.hybrid_command(name="ticketconfig", description="Réglages généraux du système de tickets (boutons, transcript, notes).", with_app_command=False)
    @checks.is_owner_or_admin_for("tickets")
    async def ticketconfig(self, ctx: commands.Context):
        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        e = embeds.neutral("⚙️ Réglages généraux des tickets")
        e.add_field(name="Délai avant suppression après fermeture", value=helpers.format_duration(conf["ticket_delete_delay"] or 30), inline=True)
        e.add_field(name="Transcript envoyé en DM au membre", value="Oui" if conf["ticket_transcript_dm"] else "Non", inline=True)
        e.add_field(name="Note de satisfaction demandée", value="Oui" if conf["ticket_rating_enabled"] else "Non", inline=True)
        e.add_field(name="Motif de fermeture demandé", value="Oui" if await ask_close_reason(self.bot, ctx.guild.id) else "Non", inline=True)
        e.description = "Utilisez les boutons ci-dessous pour changer ces réglages, ou `/setup` puis Tickets pour gérer les panels et boutons staff."
        view = discord.ui.View(timeout=180)

        toggle_dm = discord.ui.Button(label="Transcript DM on/off", style=discord.ButtonStyle.secondary)

        async def dm_cb(inter: discord.Interaction):
            c = await self.bot.db.get_guild_config(ctx.guild.id)
            await self.bot.db.set_guild_config(ctx.guild.id, "ticket_transcript_dm", 0 if c["ticket_transcript_dm"] else 1)
            await sx_panels.envoyer(inter.response, sx_panels.depuis_embed(embeds.success('Réglage mis à jour.')), ephemere=True)

        toggle_dm.callback = dm_cb
        view.add_item(toggle_dm)

        toggle_rating = discord.ui.Button(label="Note de satisfaction on/off", style=discord.ButtonStyle.secondary)

        async def rating_cb(inter: discord.Interaction):
            c = await self.bot.db.get_guild_config(ctx.guild.id)
            await self.bot.db.set_guild_config(ctx.guild.id, "ticket_rating_enabled", 0 if c["ticket_rating_enabled"] else 1)
            await sx_panels.envoyer(inter.response, sx_panels.depuis_embed(embeds.success('Réglage mis à jour.')), ephemere=True)

        toggle_rating.callback = rating_cb
        view.add_item(toggle_rating)

        toggle_reason = discord.ui.Button(label="Motif de fermeture on/off", style=discord.ButtonStyle.secondary)

        async def reason_cb(inter: discord.Interaction):
            if inter.user.id != ctx.author.id:
                return await inter.response.send_message("Ce réglage est réservé à l'administrateur.", ephemeral=True)
            enabled = not await ask_close_reason(self.bot, ctx.guild.id)
            await set_ask_close_reason(self.bot, ctx.guild.id, enabled)
            await inter.response.send_message(
                "Motif demandé." if enabled else "Fermeture sans motif activée.", ephemeral=True
            )

        toggle_reason.callback = reason_cb
        view.add_item(toggle_reason)

        await sx_panels.envoyer(ctx, sx_panels.avec_composants(sx_panels.depuis_embed(e), view))

    @commands.hybrid_command(name="ticketlogs", description="Définir rapidement le salon de logs d'un type de ticket.", with_app_command=False)
    @app_commands.describe(type_ticket="Le nom du type de ticket", salon="Le salon de logs")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketlogs(self, ctx: commands.Context, type_ticket: str, salon: discord.TextChannel):
        t = await self.get_type_by_name(ctx.guild.id, type_ticket)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {type_ticket} ».')))
        await self.bot.db.execute("UPDATE ticket_types SET log_channel_id = ? WHERE id = ?", (salon.id, t["id"]))
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f"Logs du type **{t['name']}** définis sur {salon.mention}.")))

    @commands.hybrid_command(name="ticketlimit", description="Définir rapidement la limite de tickets par membre d'un type.", with_app_command=False)
    @app_commands.describe(type_ticket="Le nom du type de ticket", nombre="Nombre maximum de tickets ouverts simultanément par membre")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketlimit(self, ctx: commands.Context, type_ticket: str, nombre: app_commands.Range[int, 1, 20]):
        t = await self.get_type_by_name(ctx.guild.id, type_ticket)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {type_ticket} ».')))
        await self.bot.db.execute("UPDATE ticket_types SET max_per_member = ? WHERE id = ?", (nombre, t["id"]))
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(f"Limite du type **{t['name']}** définie à **{nombre}** ticket(s) par membre.")))

    @commands.hybrid_command(name="ticketautoclose", description="Définir rapidement la fermeture automatique par inactivité d'un type.", with_app_command=False)
    @app_commands.describe(type_ticket="Le nom du type de ticket", heures="Heures d'inactivité avant fermeture (0 pour désactiver)")
    @checks.is_owner_or_admin_for("tickets")
    async def ticketautoclose(self, ctx: commands.Context, type_ticket: str, heures: app_commands.Range[int, 0, 720]):
        t = await self.get_type_by_name(ctx.guild.id, type_ticket)
        if not t:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error(f'Aucun type nommé « {type_ticket} ».')))
        await self.bot.db.execute("UPDATE ticket_types SET autoclose_hours = ? WHERE id = ?", (heures, t["id"]))
        msg = f"Fermeture automatique désactivée pour **{t['name']}**." if heures == 0 else f"**{t['name']}** se fermera après **{heures}h** d'inactivité (sans prise en charge, note ou relance)."
        await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.success(msg)))

    @commands.hybrid_command(name="tickettranscript", description="Générer la transcription de ce ticket sans le fermer.")
    @checks.has_permission_or_modrole("manage_channels")
    async def tickettranscript(self, ctx: commands.Context):
        ticket = await self.get_ticket_by_channel(ctx.channel.id)
        if not ticket:
            return await sx_panels.envoyer(ctx, sx_panels.depuis_embed(embeds.error("Ce salon n'est pas un ticket. Lancez la commande dans le salon du ticket concerné.")))
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        try:
            text = await self._fetch_transcript_text(ctx.channel)
            url = await ticket_transcript_links.publish_link(
                self.bot, ticket_id=int(ticket["id"]), guild_id=ctx.guild.id,
                channel_id=ctx.channel.id, channel_name=ctx.channel.name,
                transcript_text=text, viewer_id=ctx.author.id,
                closer_name="Consultation staff", close_reason="Archive demandée",
            )
        except Exception:
            logger.exception("Lien de transcription manuelle indisponible ticket #%s.", ticket["id"])
            url = None
        notice = (
            f"Transcription privée : {url}\nCe lien est personnel (90 jours)."
            if url else "La transcription est temporairement indisponible."
        )
        if ctx.interaction:
            await ctx.interaction.followup.send(
                notice, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            try:
                await ctx.author.send(notice, allowed_mentions=discord.AllowedMentions.none())
                await ctx.send("Lien privé envoyé en message direct.")
            except discord.HTTPException:
                await ctx.send("Impossible d'envoyer le lien privé en message direct.")

    async def send_stats(self, ctx_or_interaction):
        guild = ctx_or_interaction.guild
        total = await self.bot.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id = ?", (guild.id,))
        open_ = await self.bot.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id = ? AND status = 'ouvert'", (guild.id,))
        closed = await self.bot.db.fetchone("SELECT COUNT(*) c FROM tickets WHERE guild_id = ? AND status = 'ferme'", (guild.id,))
        avg_rating = await self.bot.db.fetchone("SELECT AVG(rating) a FROM tickets WHERE guild_id = ? AND rating IS NOT NULL", (guild.id,))
        by_type = await self.bot.db.fetchall(
            "SELECT tt.name AS name, COUNT(*) AS c FROM tickets t JOIN ticket_types tt ON tt.id = t.type_id "
            "WHERE t.guild_id = ? GROUP BY tt.name ORDER BY c DESC LIMIT 10",
            (guild.id,),
        )
        e = embeds.neutral("📊 Statistiques des tickets")
        e.add_field(name="Total", value=total["c"], inline=True)
        e.add_field(name="Ouverts", value=open_["c"], inline=True)
        e.add_field(name="Fermés", value=closed["c"], inline=True)
        e.add_field(name="Note moyenne", value=f"{avg_rating['a']:.1f}/5 ⭐" if avg_rating["a"] else "N/A", inline=True)
        if by_type:
            e.add_field(name="Répartition par type", value="\n".join(f"**{r['name']}** : {r['c']}" for r in by_type), inline=False)
        await self._reply(ctx_or_interaction, e)

    @commands.hybrid_command(name="ticketstats", description="Afficher les statistiques des tickets du serveur.")
    @checks.has_permission_or_modrole("manage_channels")
    async def ticketstats(self, ctx: commands.Context):
        await self.send_stats(ctx)


class TicketFormModal(discord.ui.Modal):
    """Formulaire présenté au membre avant l'ouverture du ticket, généré dynamiquement à
    partir des questions configurées par l'administrateur pour ce type (5 max, limite Discord)."""

    def __init__(self, cog: Tickets, ticket_type, questions: list):
        super().__init__(title=(ticket_type["form_title"] or f"🎫 {ticket_type['name']}")[:45])
        self.cog = cog
        self.ticket_type = ticket_type
        self._inputs = []
        for q in questions[:5]:
            style = TEXT_STYLES.get(q["style"], discord.TextStyle.short)
            max_len = q["max_length"] or (4000 if style == discord.TextStyle.paragraph else 500)
            ti = discord.ui.TextInput(
                label=q["label"][:45],
                style=style,
                placeholder=(q["placeholder"] or "")[:100],
                required=bool(q["required"]),
                min_length=q["min_length"] or 0,
                max_length=min(max_len, 4000),
            )
            self.add_item(ti)
            self._inputs.append((q["label"], ti))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        answers = [(label, ti.value) for label, ti in self._inputs]
        await self.cog.create_ticket(interaction, self.ticket_type, answers)


async def setup(bot: commands.Bot):
    from services.ticket_transcript_staff_button import StaffTranscriptButton

    # Les boutons des anciens logs survivent aux redémarrages ; Discord
    # reconstruit le callback depuis le custom_id sans garder la vue en RAM.
    if hasattr(bot, "add_dynamic_items"):
        bot.add_dynamic_items(StaffTranscriptButton)
    await bot.add_cog(Tickets(bot))

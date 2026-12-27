"""Giveaway V2 interactif de SentriX.

Cette couche est volontairement séparée du moteur historique ``giveaway-*`` :
``+giveaway create`` ouvre un vrai assistant sans arguments, tandis que les anciennes
commandes restent disponibles comme filet de compatibilité.
"""
from __future__ import annotations

import io
import json
import logging
import random
import time
from dataclasses import dataclass, field

import discord
from discord.ext import commands, tasks

from utils import helpers
from utils import sentrix_emojis as sxemoji
from utils import sentrix_panels as panels

logger = logging.getLogger("bot.giveaway")


SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS giveaways_v2 (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL UNIQUE,
        prize TEXT NOT NULL,
        winners_count INTEGER NOT NULL DEFAULT 1,
        end_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'actif',
        created_by INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        ping_role_id INTEGER,
        image_url TEXT,
        description TEXT,
        custom_condition TEXT,
        min_invites INTEGER NOT NULL DEFAULT 0,
        min_account_age_days INTEGER NOT NULL DEFAULT 0,
        min_server_age_days INTEGER NOT NULL DEFAULT 0,
        min_level INTEGER NOT NULL DEFAULT 0,
        required_roles_json TEXT NOT NULL DEFAULT '[]',
        excluded_roles_json TEXT NOT NULL DEFAULT '[]',
        bonus_roles_json TEXT NOT NULL DEFAULT '{}',
        winners_json TEXT NOT NULL DEFAULT '[]',
        result_message_id INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS giveaway_entries_v2 (
        giveaway_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        PRIMARY KEY (giveaway_id, user_id)
    )
    """,
)


def _ids(raw: str | None) -> list[int]:
    try:
        return [int(x) for x in json.loads(raw or "[]")]
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _bonus(raw: str | None) -> dict[int, int]:
    try:
        data = json.loads(raw or "{}")
        return {int(k): max(1, int(v)) for k, v in data.items()}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _weighted_unique(pool: list[tuple[int, int]], count: int) -> list[int]:
    remaining = list(pool)
    winners: list[int] = []
    for _ in range(min(count, len(remaining))):
        total = sum(max(1, weight) for _, weight in remaining)
        pick = random.uniform(0, total)
        cursor = 0.0
        for index, (user_id, weight) in enumerate(remaining):
            cursor += max(1, weight)
            if cursor >= pick:
                winners.append(user_id)
                remaining.pop(index)
                break
    return winners


_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _is_image_attachment(attachment: discord.Attachment) -> bool:
    content_type = str(getattr(attachment, "content_type", "") or "").casefold()
    filename = str(getattr(attachment, "filename", "") or "").casefold()
    return content_type.startswith("image/") or filename.endswith(_IMAGE_EXTENSIONS)


def _stable_attachment_url(attachment: discord.Attachment) -> str:
    # Les URLs Discord peuvent être signées : leur query-string fait partie de
    # l'URL valide et ne doit jamais être supprimée.
    return str(attachment.url)


@dataclass
class BuilderState:
    author_id: int
    guild_id: int
    prize: str | None = None
    duration_text: str | None = None
    duration_seconds: int | None = None
    winners: int = 1
    channel_id: int | None = None
    description: str | None = None
    image_url: str | None = None
    # Média choisi depuis Discord avant publication. Les octets restent en
    # mémoire jusqu'à l'envoi afin que le giveaway possède une vraie pièce
    # jointe durable, plutôt qu'une URL d'upload temporaire.
    image_bytes: bytes | None = field(default=None, repr=False)
    image_filename: str | None = None
    ping_role_id: int | None = None
    required_roles: list[int] = field(default_factory=list)
    excluded_roles: list[int] = field(default_factory=list)
    bonus_roles: list[int] = field(default_factory=list)
    # Compatibilité dashboard/anciens appels : si aucun multiplicateur individuel
    # n'est défini, cette valeur reste le défaut.
    bonus_multiplier: int = 2
    # Nouveau modèle Discord : chaque rôle bonus possède son propre multiplicateur.
    # La base stocke déjà un JSON role_id -> multiplicateur, aucune migration nécessaire.
    bonus_multipliers: dict[int, int] = field(default_factory=dict)
    min_invites: int = 0
    min_account_age_days: int = 0
    min_server_age_days: int = 0
    min_level: int = 0
    custom_condition: str | None = None


CHANCES_INVALIDES = "Les chances vont de 1 à 100. Les autres réglages sont bien gardés."


def _chances(texte: str) -> int | None:
    """« 3 » → 3 ; None si ce n'est pas un nombre de 1 à 100."""
    return int(texte) if texte.isdecimal() and 1 <= int(texte) <= 100 else None


class BaseModal(discord.ui.Modal, title="Giveaway — informations obligatoires"):
    prize = discord.ui.TextInput(label="Lot / récompense", placeholder="Nitro, rôle VIP, item...", max_length=180)
    duration = discord.ui.TextInput(label="Durée", placeholder="30m, 2h, 3j...", max_length=32)
    winners = discord.ui.TextInput(label="Nombre de gagnants", default="1", max_length=3)
    description = discord.ui.TextInput(label="Description (facultatif)", required=False, max_length=900, style=discord.TextStyle.paragraph)

    def __init__(self, owner: "GiveawayBuilderView"):
        super().__init__()
        self.owner = owner
        state = owner.state
        saisie = owner.saisie or (state.prize, state.duration_text, str(state.winners), state.description)
        for champ, valeur in zip((self.prize, self.duration, self.winners, self.description), saisie):
            champ.default = valeur or None

    async def on_submit(self, interaction: discord.Interaction):
        # Une erreur ne fait pas tout retaper : le formulaire rouvre avec ce qui a été écrit.
        self.owner.saisie = tuple(str(x.value or "") for x in (self.prize, self.duration, self.winners, self.description))
        rouvrir = " Rouvrez **Lot et durée** : votre saisie est gardée."
        seconds = helpers.parse_duration(str(self.duration.value))
        try:
            winners = int(str(self.winners.value).strip())
        except ValueError:
            return await interaction.response.send_message("Le nombre de gagnants doit être un entier." + rouvrir, ephemeral=True)
        if not seconds:
            return await interaction.response.send_message("Durée invalide. Exemples : `30m`, `2h`, `3j`." + rouvrir, ephemeral=True)
        if not 1 <= winners <= 50:
            return await interaction.response.send_message("Choisissez entre 1 et 50 gagnants." + rouvrir, ephemeral=True)
        self.owner.saisie = None
        self.owner.state.prize = str(self.prize.value).strip()
        self.owner.state.duration_text = str(self.duration.value).strip()
        self.owner.state.duration_seconds = seconds
        self.owner.state.winners = winners
        self.owner.state.description = str(self.description.value).strip() or None
        await self.owner.refresh(interaction)


class ConditionsModal(discord.ui.Modal, title="Giveaway — conditions facultatives"):
    min_invites = discord.ui.TextInput(label="Invitations minimum", default="0", max_length=6)
    account_age = discord.ui.TextInput(label="Âge minimum du compte (jours)", default="0", max_length=6)
    server_age = discord.ui.TextInput(label="Présence minimum serveur (jours)", default="0", max_length=6)
    min_level = discord.ui.TextInput(label="Niveau XP minimum", default="0", max_length=6)
    custom = discord.ui.TextInput(label="Condition personnalisée (information)", required=False, max_length=500, style=discord.TextStyle.paragraph)

    def __init__(self, owner: "GiveawayBuilderView"):
        super().__init__()
        self.owner = owner
        self.min_invites.default = str(owner.state.min_invites)
        self.account_age.default = str(owner.state.min_account_age_days)
        self.server_age.default = str(owner.state.min_server_age_days)
        self.min_level.default = str(owner.state.min_level)
        if owner.state.custom_condition:
            self.custom.default = owner.state.custom_condition

    async def on_submit(self, interaction: discord.Interaction):
        try:
            values = [int(str(x.value).strip() or "0") for x in (self.min_invites, self.account_age, self.server_age, self.min_level)]
        except ValueError:
            return await interaction.response.send_message("Invitations, ancienneté et niveau doivent être des nombres entiers.", ephemeral=True)
        if any(value < 0 or value > 100000 for value in values):
            return await interaction.response.send_message("Les minimums doivent être entre 0 et 100 000.", ephemeral=True)
        self.owner.state.min_invites, self.owner.state.min_account_age_days, self.owner.state.min_server_age_days, self.owner.state.min_level = values
        self.owner.state.custom_condition = str(self.custom.value).strip() or None
        await self.owner.refresh(interaction)


class MediaModal(discord.ui.Modal, title="Giveaway — média"):
    """Upload natif Discord : plus aucune URL image/GIF à copier."""

    def __init__(self, owner: "GiveawayBuilderView"):
        super().__init__()
        self.owner = owner
        self.upload = discord.ui.FileUpload(
            custom_id="sentrix:giveaway:v2:media",
            required=False,
            min_values=0,
            max_values=1,
        )
        self.remove = discord.ui.TextInput(
            default="non",
            required=False,
            max_length=8,
            placeholder="non / oui",
        )
        self.add_item(
            discord.ui.Label(
                text="Image / GIF",
                description="Choisissez directement un fichier depuis votre appareil.",
                component=self.upload,
            )
        )
        self.add_item(
            discord.ui.Label(
                text="Retirer le média actuel ?",
                description="Écrivez oui uniquement si vous voulez supprimer l'image déjà choisie.",
                component=self.remove,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        values = list(getattr(self.upload, "values", None) or [])
        attachment = values[0] if values else None
        remove = str(self.remove.value or "").strip().casefold() in {"oui", "yes", "o", "y"}

        if attachment is not None and not _is_image_attachment(attachment):
            return await interaction.response.send_message(
                "Le fichier doit être une image PNG, JPG, WEBP ou GIF.",
                ephemeral=True,
            )

        if remove:
            self.owner.state.image_url = None
            self.owner.state.image_bytes = None
            self.owner.state.image_filename = None
        elif attachment is not None:
            try:
                payload = await attachment.read()
            except Exception:
                payload = None
            if payload:
                filename = str(getattr(attachment, "filename", "") or "giveaway-media.png")
                filename = filename.replace("/", "_").replace("\\", "_")[:120]
                self.owner.state.image_bytes = bytes(payload)
                self.owner.state.image_filename = filename
                self.owner.state.image_url = None
            else:
                # Repli exceptionnel si Discord ne fournit pas les octets.
                self.owner.state.image_url = _stable_attachment_url(attachment)
                self.owner.state.image_bytes = None
                self.owner.state.image_filename = None

        await self.owner.refresh(interaction)


class RolesModal(discord.ui.Modal, title="Giveaway — rôles et chances"):
    """Tous les rôles en un seul formulaire.

    23/12/2026 (l'organisateur : « envie de mourir comme c'est dur ») : remplace un second
    panneau de quatre menus, puis un menu et un formulaire par rôle bonus.
    """

    def __init__(self, owner: "GiveawayBuilderView"):
        super().__init__()
        self.owner = owner
        state = owner.state

        def menu(ids, maximum: int) -> discord.ui.RoleSelect:
            # Un rôle supprimé entre-temps ferait refuser tout le formulaire par Discord.
            actuels = [discord.Object(id=x) for x in ids if owner.ctx.guild.get_role(int(x))]
            return discord.ui.RoleSelect(
                required=False, min_values=0, max_values=maximum, default_values=actuels[:maximum],
            )

        self.required = menu(state.required_roles, 10)
        self.excluded = menu(state.excluded_roles, 10)
        self.bonus = menu(state.bonus_roles, 5)
        self.ping = menu([state.ping_role_id] if state.ping_role_id else [], 1)
        valeurs = {owner.multiplicateur(x) for x in state.bonus_roles} or {state.bonus_multiplier}
        self.chances = discord.ui.TextInput(
            required=False, max_length=3, placeholder="2",
            default=str(valeurs.pop()) if len(valeurs) == 1 else None,
        )
        for texte, aide, champ in (
            ("Rôles obligatoires", "Il faut tous les avoir pour participer.", self.required),
            ("Rôles interdits", "Ces membres ne peuvent pas participer.", self.excluded),
            ("Rôles avec plus de chances", "5 rôles au plus.", self.bonus),
            ("Chances multipliées par", "Vide : chaque rôle garde sa valeur. Par rôle : menu Options.", self.chances),
            ("Rôle à mentionner au lancement", None, self.ping),
        ):
            self.add_item(discord.ui.Label(text=texte, description=aide, component=champ))

    async def on_submit(self, interaction: discord.Interaction):
        state = self.owner.state
        state.required_roles = [role.id for role in self.required.values]
        state.excluded_roles = [role.id for role in self.excluded.values]
        state.bonus_roles = [role.id for role in self.bonus.values]
        state.ping_role_id = self.ping.values[0].id if self.ping.values else None
        # Une valeur illisible ne perd pas les rôles choisis : ils sont gardés, on le dit après.
        saisie = str(self.chances.value or "").strip().lower().lstrip("x")
        valeur = _chances(saisie)
        state.bonus_multipliers = {
            x: valeur or self.owner.multiplicateur(x) for x in state.bonus_roles
        }
        await self.owner.refresh(interaction)
        if saisie and valeur is None:
            await interaction.followup.send(CHANCES_INVALIDES, ephemeral=True)


class ChancesModal(discord.ui.Modal, title="Giveaway — chances par rôle"):
    """Une ligne par rôle, toutes sur le même écran."""

    def __init__(self, owner: "GiveawayBuilderView"):
        super().__init__()
        self.owner = owner
        self.champs: dict[int, discord.ui.TextInput] = {}
        for role_id in owner.state.bonus_roles[:5]:
            role = owner.ctx.guild.get_role(role_id)
            champ = discord.ui.TextInput(max_length=3, default=str(owner.multiplicateur(role_id)))
            self.champs[role_id] = champ
            self.add_item(discord.ui.Label(text=(role.name if role else f"Rôle {role_id}")[:45], component=champ))

    async def on_submit(self, interaction: discord.Interaction):
        valeurs = {x: _chances(str(champ.value).strip().lower().lstrip("x")) for x, champ in self.champs.items()}
        self.owner.state.bonus_multipliers.update({x: v for x, v in valeurs.items() if v})
        await self.owner.refresh(interaction)
        if None in valeurs.values():
            await interaction.followup.send(CHANCES_INVALIDES, ephemeral=True)


class DestinationSelect(discord.ui.ChannelSelect):
    def __init__(self, builder: "GiveawayBuilderView"):
        self.builder = builder
        super().__init__(
            placeholder="📢 Salon où publier le giveaway",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )

    async def callback(self, interaction: discord.Interaction):
        self.builder.state.channel_id = self.values[0].id
        await self.builder.refresh(interaction)


class GiveawayBuilderView(discord.ui.View):
    OPTIONS = (
        discord.SelectOption(label="Rôles, mention et chances", value="roles", emoji="🎭"),
        discord.SelectOption(label="Conditions de participation", value="conditions", emoji="📋"),
        discord.SelectOption(label="Image ou GIF", value="media", emoji="🖼️"),
    )
    CHANCES_PAR_ROLE = discord.SelectOption(label="Chances différentes par rôle", value="chances", emoji="🍀")

    def __init__(self, cog: "GiveawayV2", ctx: commands.Context):
        super().__init__(timeout=600)
        self.cog = cog
        self.bot = cog.bot
        self.ctx = ctx
        self.state = BuilderState(author_id=ctx.author.id, guild_id=ctx.guild.id)
        self.message: discord.Message | None = None
        self._publishing = False
        self._published_url: str | None = None
        self.saisie: tuple[str, ...] | None = None
        self.modele: BuilderState | None = None
        # 23/12/2026, Jayden : « un grand panneau moche et nul ». Le salon se choisit dans
        # le panneau, tout le facultatif tient dans un menu.
        self.salon = DestinationSelect(self)
        facultatif = {
            "roles": RolesModal, "chances": ChancesModal,
            "conditions": ConditionsModal, "media": MediaModal,
        }
        self.options = menu = discord.ui.Select(
            placeholder="⚙️ Options (facultatif)",
            options=list(self.OPTIONS),
        )

        async def choisir(interaction: discord.Interaction):
            await interaction.response.send_modal(facultatif[menu.values[0]](self))

        menu.callback = choisir
        self.disposer()

    def disposer(self) -> None:
        """« Comme le dernier » n'apparaît que tant que rien n'est commencé."""
        self.clear_items()
        reprise = (self.reprendre,) if self.modele and not self.state.prize else ()
        for item in (self.salon, self.options, self.base, *reprise, self.preview, self.publish, self.cancel):
            self.add_item(item)

    def multiplicateur(self, role_id: int) -> int:
        return self.state.bonus_multipliers.get(role_id, self.state.bonus_multiplier)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.state.author_id:
            await interaction.response.send_message("Ce setup appartient à une autre personne.", ephemeral=True)
            return False
        return True

    def resume(self) -> str:
        """L'essentiel, puis seulement les options réellement choisies."""
        state = self.state

        def escape(value: object, limit: int = 160) -> str:
            return discord.utils.escape_markdown(discord.utils.escape_mentions(str(value).strip()))[:limit]

        def pluriel(nombre: int, mot: str) -> str:
            return f"{nombre} {mot}{'s' if nombre > 1 else ''}"

        lignes = [f"🎁 **{escape(state.prize)}**" if state.prize else "🎁 *Lot à choisir*"]
        lignes.append(
            f"⏱️ {escape(state.duration_text, 32)} · fin <t:{int(time.time()) + int(state.duration_seconds)}:R>"
            if state.duration_seconds else "⏱️ *Durée à choisir*"
        )
        lignes.append(f"🏆 {pluriel(state.winners, 'gagnant')}")
        channel = self.ctx.guild.get_channel(state.channel_id) if state.channel_id else None
        lignes.append(f"📢 {channel.mention}" if channel else "📢 *Salon à choisir*")

        options = []
        if state.description:
            options.append(f"📝 {escape(state.description, 260)}")
        conditions = [
            texte for valeur, texte in (
                (state.min_level, f"niveau {state.min_level}"),
                (state.min_invites, pluriel(state.min_invites, "invitation")),
                (state.min_account_age_days, f"compte de {pluriel(state.min_account_age_days, 'jour')}"),
                (state.min_server_age_days, f"{pluriel(state.min_server_age_days, 'jour')} sur le serveur"),
            ) if valeur
        ]
        if conditions:
            options.append("📋 Minimum : " + ", ".join(conditions))
        if state.custom_condition:
            options.append(f"📋 {escape(state.custom_condition, 350)} *(à vérifier vous-même)*")
        if state.required_roles:
            options.append("✅ Réservé à " + ", ".join(f"<@&{x}>" for x in state.required_roles))
        if state.excluded_roles:
            options.append("🚫 Interdit à " + ", ".join(f"<@&{x}>" for x in state.excluded_roles))
        if state.bonus_roles:
            options.append("🍀 Chances : " + ", ".join(
                f"<@&{x}> x{self.multiplicateur(x)}" for x in state.bonus_roles
            ))
        if state.ping_role_id:
            options.append(f"🔔 <@&{state.ping_role_id}>")
        if state.image_url or state.image_bytes:
            options.append("🖼️ Image ajoutée")
        return "\n".join(lignes + ([""] + options if options else []))

    def manquants(self) -> list[str]:
        missing = self.cog.missing_base(self.state)
        if self.state.channel_id and self.ctx.guild.get_channel(self.state.channel_id) is None:
            missing.append("un salon valide (celui choisi n'existe plus)")
        if set(self.state.required_roles) & set(self.state.excluded_roles):
            missing.append("un choix clair des rôles (le même est obligatoire et interdit)")
        return missing

    def setup_panel(self) -> panels.Panneau:
        missing = self.manquants()
        self.disposer()
        self.options.options = [
            *self.OPTIONS, *([self.CHANCES_PAR_ROLE] if len(self.state.bonus_roles) > 1 else []),
        ]
        self.publish.disabled = self.preview.disabled = bool(missing) or bool(self._published_url)
        self.base.style = discord.ButtonStyle.secondary if self.state.prize else discord.ButtonStyle.primary
        self.salon.default_values = [
            discord.SelectDefaultValue(id=self.state.channel_id, type=discord.SelectDefaultValueType.channel)
        ] if self.state.channel_id else []
        if self._published_url:
            etat = f"**Giveaway publié.** [Ouvrir le concours]({self._published_url})"
        elif missing:
            etat = "Il manque : " + ", ".join(missing) + "."
        else:
            etat = "Prêt à publier."
        panneau = panels.Panneau(titre="Nouveau giveaway", sous_titre=etat, kind="evenements", banniere=True)
        container = next(item for item in panneau.children if isinstance(item, discord.ui.Container))
        container.add_item(discord.ui.TextDisplay(self.resume()))
        return panels.avec_composants(panneau, self)

    async def refresh(self, interaction: discord.Interaction):
        panneau = self.setup_panel()
        await panels.editer(interaction.response, panneau)

    async def sync_main_message(self):
        if self.message is None:
            return
        try:
            panneau = self.setup_panel()
            await panels.editer(self.message, panneau)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

    @discord.ui.button(label="Lot et durée", emoji="🎁", style=discord.ButtonStyle.primary)
    async def base(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.send_modal(BaseModal(self))

    @discord.ui.button(label="Comme le dernier", emoji="🔁", style=discord.ButtonStyle.secondary)
    async def reprendre(self, interaction: discord.Interaction, _button: discord.ui.Button):
        self.state = self.modele
        await self.refresh(interaction)

    @discord.ui.button(label="Aperçu", style=discord.ButtonStyle.secondary)
    async def preview(self, interaction: discord.Interaction, _button: discord.ui.Button):
        missing = self.manquants()
        if missing:
            return await interaction.response.send_message("Il manque : " + ", ".join(missing) + ".", ephemeral=True)
        end_at = int(time.time()) + int(self.state.duration_seconds or 0)
        preview_file = self.cog.media_file(self.state)
        await panels.envoyer(
            interaction.response,
            self.cog.build_public_panel(
                self.ctx.guild,
                self.state,
                end_at,
                self.ctx.author,
                count=0,
                interactive=False,
            ),
            ephemere=True,
            file=preview_file,
        )

    @discord.ui.button(label="Publier", style=discord.ButtonStyle.success)
    async def publish(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if self._publishing:
            return await interaction.response.send_message("La publication est déjà en cours.", ephemeral=True)
        missing = self.manquants()
        if missing:
            return await interaction.response.send_message("À compléter : " + ", ".join(missing) + ".", ephemeral=True)
        self._publishing = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            msg = await self.cog.publish(self.ctx.guild, self.state, self.ctx.author)
        except Exception as exc:
            self._publishing = False
            return await interaction.followup.send(f"Publication impossible : {str(exc)[:220] or 'réessayez.'}", ephemeral=True)
        self._published_url = msg.jump_url
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                panneau = self.setup_panel()
                await panels.editer(self.message, panneau)
            except discord.HTTPException:
                pass
        self.stop()
        await interaction.followup.send(f"Giveaway publié : {msg.jump_url}", ephemeral=True)

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        self.stop()
        panneau = panels.avec_composants(
            panels.depuis_embed(
                discord.Embed(
                    title="Création annulée",
                    description="Aucun giveaway n’a été publié.",
                    colour=discord.Colour.dark_grey(),
                )
            ),
            self,
        )
        await panels.editer(interaction.response, panneau)

    async def on_timeout(self) -> None:
        """Sans ça, le panneau restait affiché avec des boutons morts."""
        if self.message is None or self._published_url:
            return
        try:
            await panels.editer(self.message, panels.depuis_embed(discord.Embed(
                title="Création expirée",
                description="Aucun giveaway n’a été publié. Relancez `/giveaway create` pour recommencer.",
                colour=discord.Colour.dark_grey(),
            )))
        except discord.HTTPException:
            pass


class AdvancedGiveawayView(discord.ui.View):
    def __init__(self, count: int | None = None):
        super().__init__(timeout=None)
        label = "Participer" if count is None else f"Participer • {count}"
        button = discord.ui.Button(
            label=label,
            emoji=sxemoji.partiel("giveaway") or sxemoji.partiel("gift"),
            style=discord.ButtonStyle.primary,
            custom_id="sentrix:giveaway:v2:enter",
        )
        button.callback = self.enter
        self.add_item(button)

    async def enter(self, interaction: discord.Interaction):
        cog: GiveawayV2 | None = interaction.client.get_cog("GiveawayV2")
        if cog is None:
            return await interaction.response.send_message("Le module giveaway redémarre. Réessayez dans quelques secondes.", ephemeral=True)
        await cog.toggle_entry(interaction)


class GiveawayResultView(discord.ui.LayoutView):
    """Annonce de gagnant simple, proche d'un message Discord natif premium."""

    def __init__(self, cog: "GiveawayV2", row, winners: list[int]):
        super().__init__(timeout=None)
        self.cog = cog
        self.giveaway_id = int(row["id"])
        self.guild_id = int(row["guild_id"])
        self.channel_id = int(row["channel_id"])
        self.message_id = int(row["message_id"])

        winner_mentions = ", ".join(f"<@{uid}>" for uid in winners)
        if winners:
            verb = "a gagné" if len(winners) == 1 else "ont gagné"
            result_text = f"{winner_mentions} {verb} le giveaway de **{row['prize']}** !"
        else:
            result_text = f"Aucun participant éligible pour **{row['prize']}**."

        container = discord.ui.Container()
        container.add_item(discord.ui.TextDisplay("## Félicitations ! 🎉" if winners else "## Tirage terminé"))
        container.add_item(discord.ui.TextDisplay(result_text))
        container.add_item(
            discord.ui.TextDisplay(f"**Organisé par** · <@{int(row['created_by'])}>")
        )

        actions = discord.ui.ActionRow()
        actions.add_item(
            discord.ui.Button(
                label="Aller au giveaway",
                url=(
                    f"https://discord.com/channels/{self.guild_id}/"
                    f"{self.channel_id}/{self.message_id}"
                ),
            )
        )
        reroll_button = discord.ui.Button(
            label="Relancer le tirage",
            style=discord.ButtonStyle.secondary,
            emoji=sxemoji.partiel("refresh") or sxemoji.partiel("sync"),
            custom_id=f"sentrix:giveaway:v2:result-reroll:{self.giveaway_id}",
        )
        reroll_button.callback = self.reroll
        actions.add_item(reroll_button)
        container.add_item(actions)
        self.add_item(container)

    async def reroll(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message(
                "Cette action doit être utilisée dans le serveur.",
                ephemeral=True,
            )
        perms = getattr(interaction.user, "guild_permissions", None)
        is_admin = bool(perms and perms.administrator)
        if interaction.user.id != guild.owner_id and not is_admin:
            return await interaction.response.send_message(
                "Seul le propriétaire ou un administrateur peut relancer ce tirage.",
                ephemeral=True,
            )

        row = await self.cog.bot.db.fetchone(
            "SELECT * FROM giveaways_v2 WHERE id=? AND guild_id=?",
            (self.giveaway_id, guild.id),
        )
        if row is None or row["status"] != "termine":
            return await interaction.response.send_message(
                "Ce giveaway n'est plus disponible pour un nouveau tirage.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True, thinking=True)
        receipt = {}
        winners = await self.cog.finish(row, reroll=True, receipt=receipt)
        if winners is None:
            return await interaction.followup.send(
                "Le tirage n'a pas pu être confirmé. Vérifiez l'état du giveaway avant de réessayer.",
                ephemeral=True,
            )
        message = (f"Nouveau tirage effectué : {len(winners)} gagnant(s)."
                   if winners else "Nouveau tirage effectué, mais aucun participant n'est éligible.")
        if not receipt.get("annonce_confirmee"):
            message += " L'annonce n'est pas confirmée ; ne relancez pas le tirage pour la réparer."
        await interaction.followup.send(message, ephemeral=True)


class GiveawayV2(commands.Cog, name="GiveawayV2"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._schema_ready = False
        self.check_ends.start()

    async def cog_load(self):
        await self.ensure_schema()
        self.bot.add_view(AdvancedGiveawayView())
        rows = await self.bot.db.fetchall(
            "SELECT * FROM giveaways_v2 "
            "WHERE status='termine' AND result_message_id IS NOT NULL"
        )
        for row in rows:
            try:
                self.bot.add_view(
                    GiveawayResultView(self, row, _ids(row["winners_json"])),
                    message_id=int(row["result_message_id"]),
                )
            except (TypeError, ValueError):
                continue

    def cog_unload(self):
        self.check_ends.cancel()

    async def ensure_schema(self):
        if self._schema_ready:
            return
        for statement in SCHEMA:
            await self.bot.db.execute(statement)

        # Migration additive pour les bases déjà existantes : CREATE TABLE IF NOT
        # EXISTS n'ajoute pas les nouvelles colonnes.
        columns = await self.bot.db.fetchall("PRAGMA table_info(giveaways_v2)")
        column_names = {str(row["name"]) for row in columns}
        if "result_message_id" not in column_names:
            await self.bot.db.execute(
                "ALTER TABLE giveaways_v2 ADD COLUMN result_message_id INTEGER"
            )
        if "min_level" not in column_names:
            await self.bot.db.execute(
                "ALTER TABLE giveaways_v2 ADD COLUMN min_level INTEGER NOT NULL DEFAULT 0"
            )
        self._schema_ready = True

    def missing_base(self, state: BuilderState) -> list[str]:
        missing = []
        if not state.prize: missing.append("le lot")
        if not state.duration_seconds: missing.append("la durée")
        if state.winners < 1: missing.append("le nombre de gagnants")
        if not state.channel_id: missing.append("le salon")
        return missing

    async def open_builder(self, ctx: commands.Context):
        view = GiveawayBuilderView(self, ctx)
        # Le « Salon des giveaways » de /setup est proposé d'office ; il reste modifiable.
        conf = await self.bot.db.get_guild_config(ctx.guild.id)
        salon = int((conf["giveaway_channel"] if conf else 0) or 0)
        if ctx.guild.get_channel(salon) is None:
            salon = getattr(getattr(ctx, "channel", None), "id", 0)  # à défaut, là où la commande est tapée
        if ctx.guild.get_channel(salon) is not None:
            view.state.channel_id = salon
        await self.ensure_schema()
        dernier = await self.bot.db.fetchone(
            "SELECT * FROM giveaways_v2 WHERE guild_id=? ORDER BY id DESC LIMIT 1", (ctx.guild.id,))
        if dernier:
            view.modele = self._state_from_row(dernier)
            view.modele.author_id = ctx.author.id
            view.modele.duration_text = helpers.format_duration(view.modele.duration_seconds)
            view.modele.image_url = None  # le lien d'une image Discord expire
            # Un rôle supprimé depuis serait exigé de tous : plus personne ne pourrait participer.
            for champ in ("required_roles", "excluded_roles", "bonus_roles"):
                setattr(view.modele, champ, [x for x in getattr(view.modele, champ) if ctx.guild.get_role(x)])
            if view.modele.ping_role_id and ctx.guild.get_role(int(view.modele.ping_role_id)) is None:
                view.modele.ping_role_id = None
        panneau = view.setup_panel()
        msg = await panels.envoyer(ctx, panneau)
        view.message = msg

    @staticmethod
    def media_file(state: BuilderState) -> discord.File | None:
        if not state.image_bytes or not state.image_filename:
            return None
        return discord.File(
            io.BytesIO(state.image_bytes),
            filename=state.image_filename,
        )

    def build_public_panel(
        self,
        guild: discord.Guild,
        state: BuilderState,
        end_at: int,
        author,
        *,
        count: int = 0,
        interactive: bool = True,
        status: str = "actif",
        winners: list[int] | None = None,
    ) -> panels.Panneau:
        conditions: list[str] = []
        if state.required_roles:
            conditions.append("**Obligatoire** · " + ", ".join(f"<@&{x}>" for x in state.required_roles))
        if state.excluded_roles:
            conditions.append("**Interdit** · " + ", ".join(f"<@&{x}>" for x in state.excluded_roles))
        if state.min_invites:
            conditions.append(f"**Invitations** · {state.min_invites} minimum")
        if state.min_account_age_days:
            conditions.append(f"**Âge du compte** · {state.min_account_age_days} jour(s) minimum")
        if state.min_server_age_days:
            conditions.append(f"**Présence serveur** · {state.min_server_age_days} jour(s) minimum")
        if state.min_level:
            conditions.append(f"**Niveau XP** · niveau {state.min_level} minimum")
        if state.custom_condition:
            # Brief V6 : une condition libre n'est PAS vérifiée par SentriX — le dire.
            conditions.append(f"**Condition personnalisée** · {state.custom_condition} *(indicative, non vérifiée)*")

        bonus_lines = [
            f"<@&{role_id}> · **x{state.bonus_multipliers.get(role_id, state.bonus_multiplier)}**"
            for role_id in state.bonus_roles
        ]

        info_lines = [
            panels.Ligne("Fin", f"<t:{end_at}:R> · <t:{end_at}:f>"),
            panels.Ligne("Gagnants", str(state.winners)),
            # Le bouton « Participer • 12 » porte déjà le nombre.
            *([] if interactive and status == "actif" else [panels.Ligne("Participants", str(count))]),
            panels.Ligne("Organisé par", getattr(author, "mention", str(author))),
        ]
        if status == "termine":
            mentions = ", ".join(f"<@{uid}>" for uid in (winners or [])) or "Aucun participant éligible"
            info_lines.append(panels.Ligne("Résultat", mentions))
        elif status == "annule":
            info_lines.append(panels.Ligne("Statut", "Annulé"))

        sections = [
            panels.Section("", info_lines),
        ]
        if conditions:
            sections.append(panels.Section("Conditions", texte="\n".join(conditions)))
        if bonus_lines:
            sections.append(panels.Section("Chances bonus", texte="\n".join(bonus_lines)))

        description = str(state.description or "").strip()
        if status == "termine":
            description = f"{description}\nLe tirage est terminé.".strip()
        elif status == "annule":
            description = f"{description}\nCe giveaway a été annulé.".strip()

        panel = panels.Panneau(
            titre=f"🎁 {state.prize}",
            sous_titre=description or None,
            kind="info" if status == "actif" else ("success" if status == "termine" else "warning"),
            sections=sections,
            image=(
                f"attachment://{state.image_filename}"
                if state.image_bytes and state.image_filename
                else state.image_url
            ),
            # 23/12/2026 : la bande presque transparente laissait un vide en haut de la carte.
            banniere=False,
        )
        if interactive and status == "actif":
            panel = panels.avec_composants(panel, AdvancedGiveawayView(count))
        return panel

    def _state_from_row(self, row) -> BuilderState:
        bonus_map = _bonus(row["bonus_roles_json"])
        return BuilderState(
            author_id=int(row["created_by"]),
            guild_id=int(row["guild_id"]),
            prize=str(row["prize"]),
            duration_seconds=max(0, int(row["end_at"]) - int(row["created_at"])),
            winners=max(1, int(row["winners_count"] or 1)),
            channel_id=int(row["channel_id"]),
            required_roles=_ids(row["required_roles_json"]),
            excluded_roles=_ids(row["excluded_roles_json"]),
            bonus_roles=list(bonus_map.keys()),
            bonus_multiplier=2,
            bonus_multipliers=bonus_map,
            ping_role_id=row["ping_role_id"],
            min_invites=int(row["min_invites"] or 0),
            min_account_age_days=int(row["min_account_age_days"] or 0),
            min_server_age_days=int(row["min_server_age_days"] or 0),
            min_level=int(row["min_level"] or 0) if "min_level" in row.keys() else 0,
            custom_condition=row["custom_condition"],
            image_url=row["image_url"],
            description=row["description"],
        )

    async def public_panel_from_row(
        self,
        guild: discord.Guild,
        row,
        *,
        count: int | None = None,
        status: str | None = None,
        winners: list[int] | None = None,
    ) -> panels.Panneau:
        if count is None:
            count_row = await self.bot.db.fetchone(
                "SELECT COUNT(*) AS n FROM giveaway_entries_v2 WHERE giveaway_id=?",
                (row["id"],),
            )
            count = int(count_row["n"] if count_row else 0)
        state = self._state_from_row(row)
        author = guild.get_member(int(row["created_by"])) or discord.Object(id=int(row["created_by"]))
        if not hasattr(author, "mention"):
            author = f"<@{row['created_by']}>"
        return self.build_public_panel(
            guild,
            state,
            int(row["end_at"]),
            author,
            count=count,
            interactive=(status or row["status"]) == "actif",
            status=str(status or row["status"]),
            winners=winners if winners is not None else _ids(row["winners_json"]),
        )

    async def messages_actifs(self, channel_id: int) -> set[int]:
        """Panneaux de giveaway en cours dans un salon : +clear ne les efface pas."""
        lignes = await self.bot.db.fetchall(
            "SELECT message_id FROM giveaways_v2 WHERE channel_id=? AND status='actif'", (channel_id,))
        return {int(ligne["message_id"]) for ligne in lignes}

    async def publish(self, guild: discord.Guild, state: BuilderState, author) -> discord.Message:
        await self.ensure_schema()
        missing = self.missing_base(state)
        if missing:
            raise ValueError("informations manquantes : " + ", ".join(missing))
        if set(state.required_roles) & set(state.excluded_roles):
            raise ValueError("un rôle ne peut pas être obligatoire et interdit")
        channel = guild.get_channel(int(state.channel_id or 0))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)) and getattr(channel, "send", None) is None:
            raise ValueError("salon de destination introuvable")
        member = getattr(guild, "me", None)
        if member is not None and hasattr(channel, "permissions_for"):
            perms = channel.permissions_for(member)
            required = {
                "voir le salon": getattr(perms, "view_channel", False),
                "envoyer des messages": getattr(perms, "send_messages", False),
                "intégrer des liens": getattr(perms, "embed_links", False),
            }
            if state.image_bytes:
                required["joindre des fichiers"] = getattr(perms, "attach_files", False)
            denied = [label for label, ok in required.items() if not ok]
            if denied:
                raise ValueError("permissions manquantes dans le salon : " + ", ".join(denied))
        end_at = int(time.time()) + int(state.duration_seconds or 0)
        panel = self.build_public_panel(guild, state, end_at, author, count=0)

        # Le panneau Components V2 ne peut pas porter de content. Le ping éventuel
        # est donc un message minimal et temporaire, envoyé APRÈS le panneau afin
        # de ne jamais laisser un ping orphelin si le rendu échoue.
        media_file = self.media_file(state)
        msg = await panels.envoyer(channel, panel, file=media_file)
        published_image_url = state.image_url
        if state.image_filename:
            for attachment in getattr(msg, "attachments", ()) or ():
                if str(getattr(attachment, "filename", "")) == state.image_filename:
                    published_image_url = str(attachment.url)
                    break
        bonus_map = {
            str(role_id): int(state.bonus_multipliers.get(role_id, state.bonus_multiplier))
            for role_id in state.bonus_roles
        }
        try:
            await self.bot.db.execute(
                "INSERT INTO giveaways_v2 (guild_id,channel_id,message_id,prize,winners_count,end_at,status,created_by,created_at,ping_role_id,image_url,description,custom_condition,min_invites,min_account_age_days,min_server_age_days,min_level,required_roles_json,excluded_roles_json,bonus_roles_json,winners_json) VALUES (?,?,?,?,?,?,'actif',?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    guild.id, channel.id, msg.id, state.prize, state.winners, end_at,
                    author.id, int(time.time()), state.ping_role_id, published_image_url, state.description,
                    state.custom_condition, state.min_invites, state.min_account_age_days, state.min_server_age_days,
                    state.min_level, json.dumps(state.required_roles), json.dumps(state.excluded_roles), json.dumps(bonus_map), "[]",
                ),
            )
        except Exception:
            # Panneau publié mais non enregistré = bouton de participation mort.
            # On supprime ce message avant de signaler l'échec à l'administrateur.
            try:
                await msg.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException, AttributeError):
                pass
            raise
        logger.info("Giveaway publié guild=%s salon=%s message=%s fin=%s", guild.id, channel.id, msg.id, end_at)
        if state.ping_role_id:
            try:
                await channel.send(
                    f"<@&{state.ping_role_id}>",
                    allowed_mentions=discord.AllowedMentions(
                        roles=True, users=False, everyone=False, replied_user=False
                    ),
                    delete_after=5,
                )
            except discord.HTTPException:
                pass

        return msg

    async def _eligibility(self, row, member: discord.Member) -> tuple[bool, str | None, int]:
        required = _ids(row["required_roles_json"])
        excluded = _ids(row["excluded_roles_json"])
        bonus = _bonus(row["bonus_roles_json"])
        member_roles = {role.id for role in member.roles}
        blocked_roles = sorted(member_roles.intersection(excluded))
        if blocked_roles:
            return (
                False,
                "Vous avez un rôle interdit pour ce giveaway : "
                + ", ".join(f"<@&{role_id}>" for role_id in blocked_roles),
                1,
            )
        missing = [role_id for role_id in required if role_id not in member_roles]
        if missing:
            return False, "Il vous manque un rôle obligatoire : " + ", ".join(f"<@&{x}>" for x in missing), 1
        blacklisted = await self.bot.db.fetchone(
            "SELECT 1 FROM giveaway_blacklist WHERE guild_id=? AND user_id=?", (member.guild.id, member.id)
        )
        if blacklisted:
            return False, "Vous êtes sur la liste noire des giveaways de ce serveur.", 1
        if int(row["min_invites"] or 0):
            breakdown = await self.bot.db.get_invite_breakdown(member.guild.id, member.id)
            if int(breakdown.get("credited", 0)) < int(row["min_invites"]):
                return False, f"Il faut au moins **{row['min_invites']}** invitation(s) créditée(s).", 1
        if int(row["min_level"] or 0):
            level_row = await self.bot.db.get_level(member.guild.id, member.id)
            level = int(level_row["level"] or 0) if level_row else 0
            if level < int(row["min_level"]):
                reste = int(row["min_level"]) - level
                return (
                    False,
                    f"Il faut être niveau **{row['min_level']}** pour participer. Vous êtes niveau **{level}** : "
                    f"encore **{reste}** niveau{'x' if reste > 1 else ''}.",
                    1,
                )
        age = (discord.utils.utcnow() - member.created_at).days
        if age < int(row["min_account_age_days"] or 0):
            return False, f"Votre compte doit avoir au moins **{row['min_account_age_days']} jour(s)**.", 1
        if int(row["min_server_age_days"] or 0):
            if member.joined_at is None:
                return False, "Impossible de vérifier votre ancienneté sur le serveur.", 1
            server_age = (discord.utils.utcnow() - member.joined_at).days
            if server_age < int(row["min_server_age_days"]):
                return False, f"Il faut être présent depuis **{row['min_server_age_days']} jour(s)**.", 1
        weight = max([bonus.get(role_id, 1) for role_id in member_roles] or [1])
        return True, None, weight

    async def toggle_entry(self, interaction: discord.Interaction):
        await self.ensure_schema()
        row = await self.bot.db.fetchone(
            "SELECT * FROM giveaways_v2 WHERE message_id=? AND status='actif'", (interaction.message.id,)
        )
        if row is None:
            return await panels.texte_court(interaction, "Ce giveaway n’est plus actif.", ephemere=True)
        if int(row["end_at"]) <= int(time.time()):
            return await panels.texte_court(interaction, "Le giveaway est en cours de clôture.", ephemere=True)
        member = interaction.user
        if not isinstance(member, discord.Member):
            return await panels.texte_court(interaction, "Cette participation doit être faite depuis le serveur.", ephemere=True)
        existing = await self.bot.db.fetchone(
            "SELECT 1 FROM giveaway_entries_v2 WHERE giveaway_id=? AND user_id=?", (row["id"], member.id)
        )
        if existing:
            await self.bot.db.execute("DELETE FROM giveaway_entries_v2 WHERE giveaway_id=? AND user_id=?", (row["id"], member.id))
            text = "Vous ne participez plus à ce giveaway."
        else:
            ok, reason, weight = await self._eligibility(row, member)
            if not ok:
                return await panels.texte_court(
                    interaction,
                    f"**Participation refusée**\n{reason or 'Vous ne remplissez pas les conditions.'}",
                    ephemere=True,
                )
            await self.bot.db.execute("INSERT OR IGNORE INTO giveaway_entries_v2 (giveaway_id,user_id) VALUES (?,?)", (row["id"], member.id))
            text = "Participation enregistrée."
            if weight > 1:
                text += f" Votre rôle vous donne **x{weight}** chances."
            if row["custom_condition"]:
                text += " La condition personnalisée affichée par l’organisateur reste à respecter."
        count_row = await self.bot.db.fetchone("SELECT COUNT(*) AS n FROM giveaway_entries_v2 WHERE giveaway_id=?", (row["id"],))
        count = int(count_row["n"] if count_row else 0)
        # Répondre d'abord : quand beaucoup de membres cliquent, Discord ralentit les
        # modifications du panneau et la réponse arrivait après les 3 s permises.
        await panels.texte_court(interaction, text, ephemere=True)
        try:
            if interaction.message.embeds:
                # Giveaway créé avant la migration Components V2 : on conserve
                # uniquement son bouton pour ne pas tenter une conversion que
                # Discord refuse par édition.
                await interaction.message.edit(view=AdvancedGiveawayView(count))
            else:
                await panels.editer(
                    interaction.message,
                    await self.public_panel_from_row(
                        interaction.guild,
                        row,
                        count=count,
                        status="actif",
                    ),
                )
        except discord.HTTPException:
            pass

    async def _eligible_pool(self, row, guild: discord.Guild) -> list[tuple[int, int]]:
        entries = await self.bot.db.fetchall("SELECT user_id FROM giveaway_entries_v2 WHERE giveaway_id=?", (row["id"],))
        pool = []
        for entry in entries:
            member = guild.get_member(int(entry["user_id"]))
            if member is None:
                try:
                    member = await guild.fetch_member(int(entry["user_id"]))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    continue
            ok, _reason, weight = await self._eligibility(row, member)
            if ok:
                pool.append((member.id, weight))
        return pool

    async def _upsert_result_announcement(
        self,
        guild: discord.Guild,
        row,
        winners: list[int],
    ) -> discord.Message | None:
        channel = guild.get_channel(int(row["channel_id"]))
        if channel is None or getattr(channel, "send", None) is None:
            return None

        # La référence et le résultat doivent encore appartenir au tirage courant.
        # winners_json est un témoin de contenu, pas un numéro de génération (ABA possible).
        portee = (row["id"], guild.id, row["channel_id"], json.dumps(winners))
        ancien = int(row["result_message_id"] or 0)
        selection = (
            "SELECT result_message_id FROM giveaways_v2 "
            "WHERE id=? AND guild_id=? AND channel_id=? AND status='termine' "
            "AND winners_json=? AND COALESCE(result_message_id, 0)=?"
        )
        try:
            if not await self.bot.db.fetchone(selection, (*portee, ancien)):
                return None
            view = GiveawayResultView(self, row, winners)
            if ancien:
                try:
                    message = await channel.fetch_message(ancien)
                    await message.edit(view=view)
                except discord.NotFound:
                    # Seule l'absence certaine autorise un remplacement.
                    pass
                else:
                    return message if await self.bot.db.fetchone(selection, (*portee, ancien)) else None

            # Revalider après l'éventuel appel asynchrone au salon.
            if not await self.bot.db.fetchone(selection, (*portee, ancien)):
                return None
            message = await channel.send(view=view)
            if not getattr(message, "id", None):
                return None
            confirme = await self.bot.db.execute(
                "UPDATE giveaways_v2 SET result_message_id=? "
                "WHERE id=? AND guild_id=? AND channel_id=? AND status='termine' "
                "AND winners_json=? AND COALESCE(result_message_id, 0)=?",
                (message.id, *portee, ancien),
            )
            if confirme.rowcount == 0:
                return None
            # Vérifier aussi un reçu inconnu après retour normal. Pas de lecture
            # de confirmation sur une connexion dont le commit vient de lever.
            return message if await self.bot.db.fetchone(selection, (*portee, message.id)) else None
        except Exception as exc:
            logger.warning("Annonce Giveaway V2 non confirmée guild=%s id=%s erreur=%s",
                           guild.id, row["id"], type(exc).__name__)
            return None

    async def finish(self, row, *, reroll: bool = False, receipt: dict | None = None) -> list[int] | None:
        if receipt is not None:
            receipt["annonce_confirmee"] = False
        guild = self.bot.get_guild(int(row["guild_id"]))
        if guild is None:
            return None

        pool = await self._eligible_pool(row, guild)
        previous = _ids(row["winners_json"])
        if reroll and previous:
            without_previous = [(uid, weight) for uid, weight in pool if uid not in previous]
            if without_previous:
                pool = without_previous

        winners = _weighted_unique(pool, int(row["winners_count"] or 1))
        attendu = json.dumps(winners)
        try:
            if not reroll:
                claimed = await self.bot.db.execute(
                    "UPDATE giveaways_v2 SET status='termine', winners_json=? WHERE id=? AND guild_id=? AND status='actif'",
                    (attendu, row["id"], row["guild_id"]),
                )
            else:
                claimed = await self.bot.db.execute(
                    "UPDATE giveaways_v2 SET winners_json=? WHERE id=? AND guild_id=? AND status='termine' AND winners_json=?",
                    (attendu, row["id"], row["guild_id"], row["winners_json"]),
                )
            if claimed.rowcount != 1:
                return None
        except Exception as exc:
            logger.warning("Tirage Giveaway V2 non confirmé guild=%s id=%s erreur=%s",
                           guild.id, row["id"], type(exc).__name__)
            return None

        async def resultat_courant():
            return await self.bot.db.fetchone(
                "SELECT * FROM giveaways_v2 WHERE id=? AND guild_id=? AND status='termine' AND winners_json=?",
                (row["id"], row["guild_id"], attendu),
            )

        try:
            fresh = await resultat_courant()
            if fresh is None:
                return winners
            channel = guild.get_channel(int(fresh["channel_id"]))
            if channel and getattr(channel, "send", None):
                try:
                    original = await channel.fetch_message(int(fresh["message_id"]))
                    finished_panel = await self.public_panel_from_row(
                        guild, fresh, status="termine", winners=winners,
                    )
                    if original.embeds:
                        await original.edit(view=None)
                    else:
                        await panels.editer(original, finished_panel)
                except Exception as exc:
                    logger.warning("Panneau Giveaway V2 non confirmé guild=%s id=%s erreur=%s",
                                   guild.id, row["id"], type(exc).__name__)

                fresh = await resultat_courant()
                if fresh is not None:
                    annonce = await self._upsert_result_announcement(guild, fresh, winners)
                    if receipt is not None:
                        receipt["annonce_confirmee"] = annonce is not None
        except Exception as exc:
            # Le tirage a été confirmé ; une erreur d'annonce ne le rejoue pas.
            logger.warning("Publication Giveaway V2 non confirmée guild=%s id=%s erreur=%s",
                           guild.id, row["id"], type(exc).__name__)

        return winners

    async def handle_end(self, ctx: commands.Context, message_id: int) -> bool:
        row = await self.bot.db.fetchone("SELECT * FROM giveaways_v2 WHERE guild_id=? AND message_id=?", (ctx.guild.id, message_id))
        if row is None:
            return False
        if row["status"] != "actif":
            await ctx.send("Ce giveaway V2 est déjà terminé ou annulé.")
            return True
        receipt = {}
        winners = await self.finish(row, receipt=receipt)
        if winners is None:
            await ctx.send("Le tirage n'a pas pu être confirmé. Vérifiez l'état du giveaway avant de réessayer.")
            return True
        message = f"Giveaway terminé. {len(winners)} gagnant(s) tiré(s)."
        if not receipt.get("annonce_confirmee"):
            message += " L'annonce n'est pas confirmée ; ne relancez pas le tirage pour la réparer."
        await ctx.send(message)
        return True

    async def handle_reroll(
        self,
        ctx: commands.Context,
        message_id: int | None = None,
    ) -> bool:
        if message_id is None:
            row = await self.bot.db.fetchone(
                "SELECT * FROM giveaways_v2 "
                "WHERE guild_id=? AND status='termine' "
                "ORDER BY end_at DESC, id DESC LIMIT 1",
                (ctx.guild.id,),
            )
            if row is None:
                await panels.texte_court(
                    ctx,
                    "Aucun giveaway V2 terminé à relancer.",
                    ephemere=bool(ctx.interaction),
                )
                return True
        else:
            row = await self.bot.db.fetchone(
                "SELECT * FROM giveaways_v2 WHERE guild_id=? AND message_id=?",
                (ctx.guild.id, message_id),
            )
            if row is None:
                return False

        if row["status"] != "termine":
            await panels.texte_court(
                ctx,
                "Terminez d’abord ce giveaway avant de refaire un tirage.",
                ephemere=bool(ctx.interaction),
            )
            return True

        receipt = {}
        winners = await self.finish(row, reroll=True, receipt=receipt)
        if winners is None:
            message = "Le tirage n'a pas pu être confirmé. Vérifiez l'état du giveaway avant de réessayer."
        else:
            message = (f"Tirage relancé : {len(winners)} gagnant(s)."
                       if winners else "Tirage relancé : aucun participant éligible.")
            if not receipt.get("annonce_confirmee"):
                message += " L'annonce n'est pas confirmée ; ne relancez pas le tirage pour la réparer."
        await panels.texte_court(ctx, message, ephemere=bool(ctx.interaction))
        return True

    async def handle_cancel(self, ctx: commands.Context, message_id: int) -> bool:
        row = await self.bot.db.fetchone("SELECT * FROM giveaways_v2 WHERE guild_id=? AND message_id=?", (ctx.guild.id, message_id))
        if row is None:
            return False
        if row["status"] != "actif":
            await ctx.send("Aucun giveaway actif correspondant à cet ID.")
            return True
        claimed = await self.bot.db.execute(
            "UPDATE giveaways_v2 SET status='annule' WHERE id=? AND guild_id=? AND status='actif'",
            (row["id"], ctx.guild.id),
        )
        if claimed.rowcount != 1:
            await ctx.send("L'annulation n'a pas pu être confirmée. Vérifiez l'état du giveaway.")
            return True
        channel = ctx.guild.get_channel(int(row["channel_id"]))
        if channel:
            try:
                original = await channel.fetch_message(message_id)
                fresh = await self.bot.db.fetchone(
                    "SELECT * FROM giveaways_v2 WHERE id=?",
                    (row["id"],),
                ) or row
                cancelled_panel = await self.public_panel_from_row(
                    ctx.guild,
                    fresh,
                    status="annule",
                )
                if original.embeds:
                    await original.edit(view=None)
                    await panels.envoyer(channel, cancelled_panel)
                else:
                    await panels.editer(original, cancelled_panel)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass
        await panels.texte_court(ctx, "Giveaway annulé.")
        return True

    @tasks.loop(seconds=15)
    async def check_ends(self):
        if not self._schema_ready:
            return
        rows = await self.bot.db.fetchall("SELECT * FROM giveaways_v2 WHERE status='actif' AND end_at<=?", (int(time.time()),))
        for row in rows:
            try:
                receipt = {}
                winners = await self.finish(row, receipt=receipt)
                if winners is not None and not receipt.get("annonce_confirmee"):
                    logger.warning("Tirage Giveaway V2 enregistré, annonce non confirmée guild=%s id=%s",
                                   row["guild_id"], row["id"])
            except Exception:
                # Avant le tirage, le prochain passage retentera ; après, seule l'annonce manque.
                logger.exception("Clôture du giveaway %s impossible guild=%s", row["id"], row["guild_id"])

    @check_ends.before_loop
    async def before_check_ends(self):
        await self.bot.wait_until_ready()

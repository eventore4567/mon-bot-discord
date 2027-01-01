"""
Cog INTELLIGENCE ARTIFICIELLE.

Commandes :
/sentrix                          — répond dans le chat (texte brut, mention ou "sentrix ...")
/ai <question> | +ai <question>   — commande principale, avec mémoire de conversation, embed
                                     riche (Question/Réponse/Modèle) et boutons Régénérer /
                                     Plus détaillé / Plus court / Nouvelle conversation
+ai reset / +ai memory / +ai model / +ai help — sous-commandes de +ai (voir _handle du groupe)
+chat <message>                   — alias de +ai avec mémoire de conversation
/ask <question>                   — question ponctuelle (sans les boutons)
+chat-reset                       — réinitialise l'historique legacy
/summarize, +explain, +image-prompt, +rewrite, +fact-check — outils spécialisés existants
+image <description>               — génère réellement une image 4K (3840 × 2160)
+improve, +correct, +ai-translate <langue>, +code — nouveaux outils spécialisés
+aisetup (admin)                  — configuration de l'IA pour ce serveur
+aidiag (admin)                   — diagnostic technique de la connexion à l'IA (sans la clé)

Messages naturels : « SentriX ouvre-moi setup », « SentriX affiche help »,
« SentriX joue Faded », « SentriX quitte le vocal » ou « SentriX ajoute cet emoji ».
Les demandes de liens et d'informations actuelles utilisent
la recherche web publique avec des sources cliquables.

Moteur : utils/ai_service.py — AsyncOpenAI + Responses API, GPT-5.6 Terra par défaut, Sol
pour les demandes complexes (code, analyse détaillée...), reasoning effort configurable,
mémoire de conversation persistante (survit à un redémarrage) séparée par
guild_id/channel_id/user_id avec expiration, cooldown/limite par minute/limite quotidienne
configurables par serveur, modération des entrées, découpage propre des réponses longues
(jamais un bloc de code cassé) avec repli en fichier .md pour les très longues réponses.

Sécurité : la clé OPENAI_API_KEY n'est jamais journalisée, jamais affichée à un utilisateur,
jamais écrite en base de données — uniquement lue depuis la variable d'environnement (voir
config.py). Les erreurs affichées restent génériques ; le détail technique n'apparaît que
dans les logs serveur (logger "bot.ai").
"""

import asyncio
import contextlib
import contextvars
from types import SimpleNamespace
import copy
import io
import json
import logging
import re
import time
import traceback

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from services.ai_context import build_system_instructions
from utils import (
    embeds,
    checks,
    design_system,
    ai_service,
    ai_actions,
    ai_command_router,
    access_matrix,
    log_service,
)
from utils.audit_trail import journaliser
from utils import sentrix_panels as panels

logger = logging.getLogger("bot.ai")

#: Vrai pendant une demande dite en vocal : une transcription peut se tromper, donc tout ce qui
#: change le serveur demande un clic.
DEMANDE_VOCALE: contextvars.ContextVar[bool] = contextvars.ContextVar("sentrix_demande_vocale", default=False)

# Contexte d'image limité à l'exécution actuelle ; n'altère ni la signature
# publique, ni les wrappers legacy de send_sentrix_reply.
_PASSIVE_IMAGE_CONTEXT = contextvars.ContextVar("sentrix_passive_images", default=())

#: Délai entre deux images demandées en langage naturel (300 s avant le 07/11 :
#: « mieux pls » sur une image restait bloqué 5 minutes).
DELAI_IMAGE_NATURELLE = 60

# Suivi court d'une image demandée par SentriX, lié au serveur/salon/membre.
_PENDING_IMAGE_FOLLOWUPS: dict[tuple[int, int, int], tuple[float, str]] = {}



# ---------------------------------------------------------------- VUE : BOUTONS DE RÉPONSE

async def _remplacer_attente(ctx, message) -> None:
    """Efface le message « SentriX réfléchit… » avant une réponse composée.

    Ce message est du texte : il ne peut pas devenir un panneau par édition,
    Discord refusant de poser le drapeau Components V2 après coup. On le retire
    donc plutôt que de laisser deux messages, ou pire, une édition rejetée.
    """
    if message is None:
        return
    try:
        await message.delete()
    except discord.HTTPException:
        pass


_EXTENSIONS_TEXTE = (
    ".txt", ".md", ".log", ".json", ".csv", ".py", ".js", ".ts", ".html", ".css",
    ".yml", ".yaml", ".xml", ".ini", ".toml", ".sql", ".java", ".c", ".cpp", ".rs", ".go", ".sh",
)


async def _textes_from_discord_attachments(attachments, *, limite: int = ai_service.LIMITE_FICHIERS_JOINTS) -> str:
    """Contenu des fichiers texte joints (30/11/2026).

    Discord transforme un message trop long en « message.txt » : l'IA répondait
    « Je n'ai pas pu lire cette image ». Le texte est lu comme si l'auteur
    l'avait tapé (même règles, même historique), borné à ``limite`` caractères.
    """
    morceaux: list[str] = []
    reste = limite
    for attachment in list(attachments)[:3]:
        mime = str(getattr(attachment, "content_type", "") or "").split(";")[0].lower()
        nom = str(getattr(attachment, "filename", "") or "")
        if not (mime.startswith("text/") or nom.lower().endswith(_EXTENSIONS_TEXTE)):
            continue
        if int(getattr(attachment, "size", 0) or 0) > 512 * 1024:
            continue
        try:
            brut = await attachment.read()
        except Exception:  # noqa: BLE001 — un fichier illisible ne bloque pas la réponse
            logger.info("Fichier texte joint illisible : %s", nom)
            continue
        texte = brut.decode("utf-8", errors="replace").strip()
        if not texte:
            continue
        if len(texte) > reste:
            texte = texte[:reste].rstrip() + "\n[… fichier tronqué]"
        morceaux.append(f"{ai_service.MARQUE_FICHIER_JOINT}{nom}]\n{texte}")
        reste -= len(texte)
        if reste <= 0:
            break
    return "\n\n".join(morceaux)


async def _images_from_discord_attachments(attachments) -> list[str]:
    """Images autorisées par l'auteur pour une seule question ; aucune URL distante suivie.

    Les pièces jointes Discord sont lues sur le message d'origine, vérifiées,
    encodées en data URI et ne sont pas ajoutées à l'historique durable.
    Un GIF est analysé sur sa première image (pas la vidéo entière).
    """
    import base64
    import io

    from PIL import Image

    images = []
    for attachment in list(attachments)[:3]:
        mime = str(getattr(attachment, "content_type", "") or "").split(";")[0].lower()
        filename = str(getattr(attachment, "filename", "") or "").lower()
        # Certains clients Discord transmettent application/octet-stream
        # pour une capture PNG. L'extension ne suffit pas à faire confiance au
        # fichier : Pillow valide les octets juste après le téléchargement.
        known_image = mime in {"image/png", "image/jpeg", "image/webp", "image/gif"}
        image_filename = filename.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
        if not known_image and not image_filename:
            continue
        max_bytes = 12 * 1024 * 1024
        if int(getattr(attachment, "size", 0) or 0) > max_bytes:
            logger.info("Capture Discord trop volumineuse pour vision (12 Mo max).")
            continue
        try:
            raw = await attachment.read()
            if len(raw) > max_bytes:
                continue
            # Pillow valide les octets. Les GIF animés sont réduits à une
            # image, et les autres formats peuvent être compressés si besoin.
            with Image.open(io.BytesIO(raw)) as original:
                original.seek(0)
                original.thumbnail((1536, 1536))
                image = original.convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=83, optimize=True)
            images.append("data:image/jpeg;base64," +
                          base64.b64encode(output.getvalue()).decode("ascii"))
        except Exception:
            logger.debug("Pièce jointe image non lisible pour l'IA.", exc_info=True)
    return images


#: Demande courte de retouche d'une image (« mieux pls », « encore », « refais »).
_RETOUCHE_RE = re.compile(
    r"\b(?:mieu[xs]?|meilleur|encore|refai[st]?|recommence|autre|change|plus\s+\w+|moins\s+\w+|"
    r"better|again|redo|retouche|ameliore|améliore)\b",
    re.IGNORECASE,
)

class AiResponseView(discord.ui.View):
    """Boutons attachés à une réponse +ai/+chat : Régénérer, Plus détaillé, Plus court,
    Nouvelle conversation. Verrouillés à l'auteur de la demande, protégés contre le double
    clic (self.busy), avec état de chargement pendant la régénération."""

    def __init__(self, cog: "Ai", *, author_id: int, guild_id: int | None, channel_id: int,
                 question: str, model_key: str):
        super().__init__(timeout=600)
        self.cog = cog
        self.author_id = author_id
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.question = question
        self.model_key = model_key
        self.busy = False
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error("Seul l'auteur de la demande peut utiliser ces boutons.")), ephemere=True)
            return False
        if self.busy:
            await panels.envoyer(interaction.response, panels.depuis_embed(embeds.warning('Une régénération est déjà en cours — patiente un instant.')), ephemere=True)
            return False
        return True

    async def _regenerate(self, interaction: discord.Interaction, suffix: str):
        self.busy = True
        for item in self.children:
            item.disabled = True
        try:
            await panels.editer(
                interaction.response,
                panels.avec_composants(
                    panels.depuis_embed(embeds.info("🤖 SentriX réfléchit…")), self
                ),
            )
        except discord.HTTPException:
            pass
        try:
            result = await self.cog._prepare_and_generate(
                guild_id=self.guild_id, channel_id=self.channel_id, user_id=self.author_id,
                author_name=str(interaction.user), question=self.question, suffix=suffix,
                command="ai-regenerate",
            )
            for item in self.children:
                item.disabled = False
            if not result["ok"]:
                await panels.editer(
                    interaction, panels.depuis_embed(embeds.error(result["error"]))
                )
                return
            self.model_key = result["model_key"]
            answer = result["text"] or "…"
            if ai_service.needs_file_fallback(answer) or len(answer) > 1000:
                # Une régénération peut produire une réponse bien plus longue (ex: "Plus
                # détaillé") — dans ce cas on repasse par le pipeline normal de livraison
                # (fichier .md ou texte découpé) plutôt que de forcer un embed trop grand.
                # La reponse repart par le pipeline normal (fichier .md ou texte
                # decoupe). Le panneau d'origine ne peut pas accueillir du texte
                # brut — Discord refuse un content sur un message Components V2 —
                # donc on le retire au lieu de tenter une edition rejetee.
                try:
                    await interaction.delete_original_response()
                except discord.HTTPException:
                    pass
                fake_ctx = _FakeCtxForDelivery(self.cog.bot, interaction, self.channel_id)
                await self.cog._deliver_answer(fake_ctx, self.question, result, thinking_msg=None)
                return
            embed = self.cog._build_ai_embed(self.question, answer, self.model_key, interaction.user)
            await panels.editer(
                interaction, panels.avec_composants(panels.depuis_embed(embed), self)
            )
        finally:
            self.busy = False

    @discord.ui.button(label="Régénérer", style=discord.ButtonStyle.secondary, emoji="🔄", row=0)
    async def regenerate(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._regenerate(interaction, ai_service.REGENERATE_SUFFIX)

    @discord.ui.button(label="Plus détaillé", style=discord.ButtonStyle.secondary, emoji="📝", row=0)
    async def more_detail(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._regenerate(interaction, ai_service.DETAIL_SUFFIX)

    @discord.ui.button(label="Plus court", style=discord.ButtonStyle.secondary, emoji="⚡", row=0)
    async def shorter(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._regenerate(interaction, ai_service.SHORT_SUFFIX)

    @discord.ui.button(label="Nouvelle conversation", style=discord.ButtonStyle.danger, emoji="🧹", row=1)
    async def new_conversation(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.guild_id:
            await ai_service.reset_conversation(self.cog.bot, self.guild_id, self.channel_id, self.author_id)
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        await panels.envoyer(interaction.followup, panels.depuis_embed(embeds.success('🧹 Conversation réinitialisée — votre prochaine question repartira de zéro.')), ephemere=True)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item=None) -> None:
        self.busy = False
        logger.error("Erreur bouton IA (+ai) :\n%s", traceback.format_exc())
        try:
            if interaction.response.is_done():
                await panels.envoyer(interaction.followup, panels.depuis_embed(embeds.error(ai_service.GENERIC_ERROR)), ephemere=True)
            else:
                await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error(ai_service.GENERIC_ERROR)), ephemere=True)
        except discord.HTTPException:
            pass


class _FakeCtxForDelivery:
    """Petit adaptateur pour réutiliser Ai._deliver_answer() (pensé pour un commands.Context)
    depuis un bouton (discord.Interaction) — seuls .guild, .channel, .author, .interaction et
    .send() sont utilisés par _deliver_answer()."""

    def __init__(self, bot, interaction: discord.Interaction, channel_id: int):
        self.bot = bot
        self.guild = interaction.guild
        self.channel = interaction.channel or bot.get_channel(channel_id)
        self.author = interaction.user
        self.interaction = None  # force le chemin "message classique" (pas de defer() en cours)

    async def send(self, *args, **kwargs):
        return await self.channel.send(*args, **kwargs)


class _LogConfigConfirmView(discord.ui.View):
    """Confirmation des routes de logs : aucune écriture avant le clic explicite."""

    def __init__(
        self,
        cog: "Ai",
        *,
        source_message: discord.Message,
        author_id: int,
        proposals: tuple[ai_actions.LogProposal, ...],
    ):
        super().__init__(timeout=90)
        self.cog = cog
        self.source_message = source_message
        self.author_id = int(author_id)
        self.proposals = proposals
        self.message: discord.Message | None = None
        self.done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.author_id:
            await interaction.response.send_message(
                "Cette configuration appartient à une autre personne.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Confirmer", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("Cette proposition a déjà été traitée.", ephemeral=True)
        decision = await access_matrix.evaluate(
            self.cog.bot,
            command_name="setup",
            author=interaction.user,
            guild=interaction.guild,
        )
        if not decision.allowed:
            return await interaction.response.send_message(decision.message, ephemeral=True)

        valid: list[ai_actions.LogProposal] = []
        rejected: list[str] = []
        for proposal in self.proposals:
            ok, reason = log_service.validate_channel(
                interaction.guild, proposal.channel_id, needs_file=True
            )
            if ok:
                valid.append(proposal)
            else:
                rejected.append(f"{proposal.label}: {reason}")

        if not valid:
            return await interaction.response.send_message(
                "Aucune route proposée n’est encore utilisable par SentriX.", ephemeral=True
            )

        self.done = True
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content="Configuration des logs en cours…", view=self
        )

        saved: list[ai_actions.LogProposal] = []
        try:
            for proposal in valid:
                await log_service.set_log_channel(
                    self.cog.bot,
                    interaction.guild.id,
                    proposal.category,
                    proposal.channel_id,
                )
                saved.append(proposal)
            from . import setup_v2_core
            await setup_v2_core.enable_module_if_unset(
                self.cog.bot,
                interaction.guild.id,
                "logs",
                actor_id=interaction.user.id,
            )
        except Exception:
            logger.exception("Configuration naturelle des logs impossible.")
            if self.message is not None:
                try:
                    await self.message.edit(
                        content="Je n’ai pas pu appliquer toute la configuration des logs. "
                        "Aucune réussite non vérifiée ne sera annoncée.",
                        view=self,
                    )
                except discord.HTTPException:
                    pass
            return

        result = "\n".join(
            f"**{p.label}** → <#{p.channel_id}>" for p in saved
        )
        suffix = ""
        if rejected:
            suffix = "\n\nNon appliqué : " + " · ".join(rejected[:3])
        if self.message is not None:
            try:
                await self.message.edit(
                    content="Configuration appliquée :\n\n" + result + suffix,
                    view=self,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.done = True
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(content="Configuration annulée.", view=self)

    async def on_timeout(self):
        if self.done:
            return
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(content="Proposition de logs expirée.", view=self)
            except discord.HTTPException:
                pass


def _natural_action_card(title: str, detail: str) -> discord.Embed:
    """Un seul style pour l'attente, la confirmation et l'annulation."""
    return discord.Embed(title=title, description=detail)


async def _remove_natural_prompt(message: discord.Message | None, *, delay: float) -> None:
    """Supprime uniquement le panneau temporaire du bot, jamais la demande ni les logs.

    discord.py programme le delete quand 'delay' est fourni : l'interaction ne
    reste pas bloquée pendant la période d'affichage.
    """
    if message is None:
        return
    try:
        await message.delete(delay=delay)
    except discord.HTTPException:
        logger.debug("Nettoyage du panneau d'action impossible.", exc_info=True)


class _NaturalActionConfirmView(discord.ui.View):
    """Confirmation d'une commande à risque ; aucun message orphelin après le clic."""

    def __init__(self, cog: "Ai", *, message: discord.Message, command_line: str, author_id: int):
        super().__init__(timeout=45)
        self.cog = cog
        self.source_message = message
        self.command_line = command_line
        self.author_id = int(author_id)
        self.message: discord.Message | None = None
        self.done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.author_id:
            await interaction.response.send_message(
                "Cette confirmation appartient à une autre personne.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Confirmer", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("Cette action a déjà été traitée.", ephemeral=True)
        self.done = True
        self.stop()
        await interaction.response.edit_message(
            content=None,
            embed=_natural_action_card("Action en cours", "Vérification des permissions et exécution…"),
            view=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            handled = await self.cog._invoke_command_line(self.source_message, self.command_line)
            if not handled:
                await self.source_message.reply(
                    "Action impossible : la commande demandée n'est plus disponible.",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        finally:
            await _remove_natural_prompt(self.message, delay=4)

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("Cette action a déjà été traitée.", ephemeral=True)
        self.done = True
        self.stop()
        await interaction.response.edit_message(
            content=None,
            embed=_natural_action_card("Action annulée", "Aucune action n'a été exécutée."),
            view=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await _remove_natural_prompt(self.message, delay=5)

    async def on_timeout(self):
        if not self.done:
            self.done = True
            self.stop()
            await _remove_natural_prompt(self.message, delay=0)


class _NaturalPlanConfirmView(discord.ui.View):
    """Confirmation unique, et temporaire, d'un plan d'actions sensible."""

    def __init__(
        self,
        cog: "Ai",
        *,
        message: discord.Message,
        actions: tuple[ai_actions.ParsedAction, ...],
        prefix: str,
        author_id: int,
    ):
        super().__init__(timeout=75)
        self.cog = cog
        self.source_message = message
        self.actions = actions
        self.prefix = prefix
        self.author_id = int(author_id)
        self.message: discord.Message | None = None
        self.done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.author_id:
            await interaction.response.send_message(
                "Ce plan appartient à une autre personne.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Exécuter le plan", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("Ce plan a déjà été traité.", ephemeral=True)
        self.done = True
        self.stop()
        await interaction.response.edit_message(
            content=None,
            embed=_natural_action_card(
                "Plan en cours",
                f"Exécution de {len(self.actions)} étape(s) avec vérification des permissions…",
            ),
            view=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            await self.cog._execute_action_plan(
                self.source_message,
                self.actions,
                self.prefix,
                status_message=self.message,
            )
        finally:
            # Les vraies réponses et les audits partent du moteur métier. Le message
            # « Plan confirmé/traité » n'apporte rien et disparaît automatiquement.
            await _remove_natural_prompt(self.message, delay=4)

    @discord.ui.button(label="Annuler", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.done:
            return await interaction.response.send_message("Ce plan a déjà été traité.", ephemeral=True)
        self.done = True
        self.stop()
        await interaction.response.edit_message(
            content=None,
            embed=_natural_action_card("Plan annulé", "Aucune modification n'a été effectuée."),
            view=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await _remove_natural_prompt(self.message, delay=5)

    async def on_timeout(self):
        if not self.done:
            self.done = True
            self.stop()
            await _remove_natural_prompt(self.message, delay=0)


# ---------------------------------------------------------------- VUE : +aisetup

class AiLimitsModal(discord.ui.Modal, title="⏱️ Limites de l'IA"):
    def __init__(self, view: "AiSetupView"):
        super().__init__()
        self.view_ref = view
        s = view.settings
        self.cooldown_input = discord.ui.TextInput(label="Cooldown (secondes)", default=str(s["cooldown_seconds"]), max_length=4)
        self.per_minute_input = discord.ui.TextInput(label="Limite par minute", default=str(s["per_minute_limit"]), max_length=4)
        self.daily_input = discord.ui.TextInput(label="Limite par jour", default=str(s["daily_limit"]), max_length=5)
        self.max_len_input = discord.ui.TextInput(label="Longueur max d'une question", default=str(s["max_question_length"]), max_length=5)
        for item in (self.cooldown_input, self.per_minute_input, self.daily_input, self.max_len_input):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            cooldown = max(0, int(self.cooldown_input.value))
            per_minute = max(1, int(self.per_minute_input.value))
            daily = max(1, int(self.daily_input.value))
            max_len = max(50, int(self.max_len_input.value))
        except ValueError:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('Toutes les valeurs doivent être des nombres entiers.')), ephemere=True)
        bot = self.view_ref.cog.bot
        gid = self.view_ref.guild_id
        await ai_service.update_setting(bot, gid, "cooldown_seconds", cooldown)
        await ai_service.update_setting(bot, gid, "per_minute_limit", per_minute)
        await ai_service.update_setting(bot, gid, "daily_limit", daily)
        await ai_service.update_setting(bot, gid, "max_question_length", max_len)
        await self.view_ref.refresh(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        logger.error("Erreur modal limites IA (+aisetup) :\n%s", traceback.format_exc())
        try:
            if interaction.response.is_done():
                await panels.envoyer(interaction.followup, panels.depuis_embed(embeds.error(ai_service.GENERIC_ERROR)), ephemere=True)
            else:
                await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error(ai_service.GENERIC_ERROR)), ephemere=True)
        except discord.HTTPException:
            pass


class AiSetupView(discord.ui.View):
    """Panneau interactif +aisetup — un seul message, toujours réédité (jamais de nouveau
    message à chaque réglage), verrouillé à l'auteur de la commande."""

    def __init__(self, cog: "Ai", guild_id: int, author_id: int, settings: dict):
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.author_id = author_id
        self.settings = settings

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error("Seul l'auteur de la commande peut utiliser ce panneau.")), ephemere=True)
            return False
        return True

    def build_embed(self) -> discord.Embed:
        s = self.settings
        channels_text = "Tous" if not s["allowed_channel_ids"] else f"{len(s['allowed_channel_ids'])} salon(s)"
        roles_text = "Tous" if not s["allowed_role_ids"] else f"{len(s['allowed_role_ids'])} rôle(s)"
        lines = [
            f"**Activée :** {'● Oui' if s['enabled'] else '○ Non'}",
            f"**Modèle par défaut :** {ai_service.MODEL_LABELS.get(s['default_model'], s['default_model'])}",
            f"**Raisonnement :** {s['reasoning_effort']}",
            f"**Salons autorisés :** {channels_text}",
            f"**Rôles autorisés :** {roles_text}",
            f"**Cooldown :** {s['cooldown_seconds']}s • **Limite/min :** {s['per_minute_limit']} • **Limite/jour :** {s['daily_limit']}",
            f"**Longueur max question :** {s['max_question_length']} caractères",
            f"**Mémoire :** {'● activée' if s['memory_enabled'] else '○ désactivée'} ({s['memory_minutes']} min d'inactivité)",
            f"**Langue :** {s['language']} • **Logs d'utilisation :** {'●' if s['logs_enabled'] else '○'}",
        ]
        return embeds.brand("⚙️ Configuration de l'IA — SentriX", "\n".join(lines))

    async def refresh(self, interaction: discord.Interaction):
        self.settings = await ai_service.get_settings(self.cog.bot, self.guild_id)
        if interaction.response.is_done():
            await panels.editer(interaction, panels.avec_composants(panels.depuis_embed(self.build_embed()), self))
        else:
            await panels.editer(interaction.response, panels.avec_composants(panels.depuis_embed(self.build_embed()), self))

    @discord.ui.button(label="Activer / Désactiver", style=discord.ButtonStyle.secondary, emoji="🔌", row=0)
    async def toggle_enabled(self, interaction: discord.Interaction, button: discord.ui.Button):
        await ai_service.update_setting(self.cog.bot, self.guild_id, "enabled", int(not self.settings["enabled"]))
        await self.refresh(interaction)

    @discord.ui.button(label="Mémoire : activer/désactiver", style=discord.ButtonStyle.secondary, emoji="🧠", row=0)
    async def toggle_memory(self, interaction: discord.Interaction, button: discord.ui.Button):
        await ai_service.update_setting(self.cog.bot, self.guild_id, "memory_enabled", int(not self.settings["memory_enabled"]))
        await self.refresh(interaction)

    @discord.ui.button(label="Limites (cooldown / min / jour / longueur)", style=discord.ButtonStyle.primary, emoji="⏱️", row=0)
    async def edit_limits(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AiLimitsModal(self))

    @discord.ui.select(placeholder="Modèle par défaut", row=1, options=[
        discord.SelectOption(label="Luna (rapide, recommandé)", value=ai_service.MODEL_LUNA, emoji="⚡"),
        discord.SelectOption(label="Terra (équilibré)", value=ai_service.MODEL_TERRA, emoji="⚖️"),
        discord.SelectOption(label="Sol (avancé, plus cher)", value=ai_service.MODEL_SOL, emoji="🚀"),
    ])
    async def pick_model(self, interaction: discord.Interaction, select: discord.ui.Select):
        await ai_service.update_setting(self.cog.bot, self.guild_id, "default_model", select.values[0])
        await self.refresh(interaction)

    @discord.ui.select(placeholder="Niveau de raisonnement", row=2, options=[
        discord.SelectOption(label=level, value=level) for level in ai_service.VALID_REASONING_EFFORTS
    ])
    async def pick_reasoning(self, interaction: discord.Interaction, select: discord.ui.Select):
        await ai_service.update_setting(self.cog.bot, self.guild_id, "reasoning_effort", select.values[0])
        await self.refresh(interaction)

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text],
                        placeholder="📌 Salons autorisés (vide = tous les salons)", min_values=0, max_values=25, row=3)
    async def pick_channels(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        ids = [c.id for c in select.values]
        await ai_service.update_setting(self.cog.bot, self.guild_id, "allowed_channel_ids", json.dumps(ids))
        await self.refresh(interaction)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="🎭 Rôles autorisés (vide = tout le monde)",
                        min_values=0, max_values=25, row=4)
    async def pick_roles(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        ids = [r.id for r in select.values]
        await ai_service.update_setting(self.cog.bot, self.guild_id, "allowed_role_ids", json.dumps(ids))
        await self.refresh(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item=None) -> None:
        logger.error("Erreur +aisetup :\n%s", traceback.format_exc())
        try:
            if interaction.response.is_done():
                await panels.envoyer(interaction.followup, panels.depuis_embed(embeds.error(ai_service.GENERIC_ERROR)), ephemere=True)
            else:
                await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error(ai_service.GENERIC_ERROR)), ephemere=True)
        except discord.HTTPException:
            pass


# ---------------------------------------------------------------- COG

class AffichageProgressif:
    """Montre la réponse de l'IA pendant qu'elle s'écrit, au lieu d'un bloc final.

    17/11/2026, « l'IA est trop lente ». Elle ne l'était pas : OpenAI met 1,2 à
    2,3 s à écrire une réponse (mesuré en production), et SentriX attendait la
    dernière lettre avant d'afficher quoi que ce soit. L'attente était réelle,
    mais elle était entièrement passée à regarder « SentriX est en train
    d'écrire… ». Le premier texte apparaît maintenant vers 300 ms.

    Deux règles qui rendent la chose sûre :

    - on ne poste rien avant d'avoir de quoi lire (MINIMUM caractères), sinon on
      afficherait un message quasi vide, aussitôt remplacé ;
    - on ne modifie pas plus d'une fois par INTERVALLE seconde, parce que Discord
      limite le débit et qu'une modification refusée vaut moins qu'une de retard.

    Un affichage sauté n'a aucune conséquence : chaque appel reçoit le texte
    CUMULÉ, donc le suivant rattrape tout ce qui a été manqué.
    """

    #: 17/11/2026 : ce seuil était à 40 caractères, et c'était une erreur. « ouais
    #: je suis là, dis-moi 👌 » en fait 28 : les réponses courtes — justement
    #: celles où attendre trois secondes paraît absurde — n'avaient AUCUN aperçu.
    #: On affiche donc dès le premier mot reçu ; l'espacement des modifications
    #: suffit à protéger le débit Discord.
    MINIMUM = 1
    #: Discord limite les modifications ; une de retard vaut mieux qu'une refusée.
    INTERVALLE = 1.1

    def __init__(self, envoyer):
        self._envoyer = envoyer
        self.message = None
        self._derniere_ecriture = 0.0
        self._bloque = False

    @staticmethod
    def _refuse_par_les_filtres(texte: str) -> bool:
        """Les filtres de sortie, appliqués AVANT publication et non après.

        Revue Codex du 17/11/2026, et elle a raison : ai_service vérifie
        contains_sensitive_content après la fin du flux, et ai_context_v9
        appelle ai_safety.filtrer après le retour de generate. Un aperçu
        publiait donc le texte avant ces deux contrôles — et supprimer
        l'aperçu ensuite n'annule pas ce qui a été lu. Les deux filtres sont
        de simples fonctions de chaînes : les appeler ici ne coûte rien.
        """
        from utils import ai_safety
        try:
            return bool(
                ai_service.contains_sensitive_content(texte)
                # Le SUJET seul suffit à faire taire l'aperçu : attendre les deux
                # marqueurs de recette publierait le début de la recette.
                or ai_safety.sujet_sensible(texte)
            )
        except Exception:  # noqa: BLE001 — en cas de doute, on ne publie pas
            logger.debug("Filtres d'aperçu indisponibles : aperçu abandonné.", exc_info=True)
            return True

    async def afficher(self, texte_cumule: str) -> None:
        if self._bloque or len(texte_cumule) < self.MINIMUM:
            return
        if self._refuse_par_les_filtres(texte_cumule):
            # Définitif : la suite du texte contient toujours ce début.
            self._bloque = True
            await self.abandonner()
            return
        maintenant = time.monotonic()
        if self.message is not None and maintenant - self._derniere_ecriture < self.INTERVALLE:
            return
        self._derniere_ecriture = maintenant
        apercu = texte_cumule[:1900]
        try:
            if self.message is None:
                self.message = await self._envoyer(content=apercu)
            else:
                await self.message.edit(content=apercu)
        except Exception:  # noqa: BLE001 — l'aperçu ne doit jamais casser la réponse
            logger.debug("Aperçu progressif ignoré", exc_info=True)

    async def terminer(self, texte_final: str) -> bool:
        """Pose le texte définitif. Retourne True si l'aperçu a servi de message."""
        if self.message is None or self._bloque:
            return False
        try:
            await self.message.edit(content=texte_final)
            return True
        except Exception:  # noqa: BLE001
            logger.debug("Remplacement final de l'aperçu impossible", exc_info=True)
            return False

    async def abandonner(self) -> None:
        """Rien à montrer finalement : on retire l'aperçu plutôt que de le laisser."""
        if self.message is None:
            return
        try:
            await self.message.delete()
        except Exception:  # noqa: BLE001
            logger.debug("Suppression de l'aperçu impossible", exc_info=True)
        self.message = None


class Ai(commands.Cog, name="Ai"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # Historique legacy en mémoire (compatibilité /sentrix, /ask, /summarize,
        # +image-prompt, +explain, +rewrite, +fact-check) — +ai/+chat utilisent désormais la
        # mémoire persistante en base (ai_service.py), qui survit à un redémarrage du bot.
        self.histories: dict[int, list] = {}
        # Anti-spam / cooldown / limite par minute pour +ai, +chat et les nouveaux outils —
        # état en mémoire (pas besoin de survivre à un redémarrage, contrairement à la limite
        # quotidienne qui elle est suivie en base via ai_service.record_usage).
        self._last_used: dict[tuple, float] = {}
        self._minute_bucket: dict[tuple, list] = {}
        # Contexte court des actions naturelles incomplètes ("mute Tomioka" -> "10h").
        # Il est volontairement en RAM : ce n'est pas une donnée métier et il expire vite.
        self._pending_actions: dict[tuple[int, int], tuple[float, ai_actions.ParsedAction]] = {}
        self._recent_targets: dict[tuple[int, int], tuple[float, int]] = {}
        # Questions posées par SentriX (« Quel nom… ? »), par message : y répondre les complète.
        self._reponses_attendues: dict[int, tuple[float, int]] = {}  # salon → (expire, personne)
        self._questions_posees: dict[int, tuple[float, tuple[int, int], ai_actions.ParsedAction]] = {}
        # Turbo IA : évite de relire la même identité créateur et de retokeniser tout le
        # catalogue de commandes à chaque message naturel.
        self._creator_cache: tuple[float, object | None] | None = None
        self._command_index: list[tuple[commands.Command, str, set[str]]] | None = None
        self._cleanup_memory.start()

    def cog_unload(self):
        self._cleanup_memory.cancel()

    async def _channel_blocks_ai(self, guild_id: int | None, channel_id: int | None) -> bool:
        if guild_id is None or channel_id is None:
            return False
        try:
            from cogs import channel_message_rules
            return await channel_message_rules.restricts_bot_text(
                self.bot,
                int(guild_id),
                int(channel_id),
            )
        except Exception:
            logger.debug(
                "Lecture règle de salon IA impossible guild=%s channel=%s",
                guild_id,
                channel_id,
                exc_info=True,
            )
            return False

    @tasks.loop(minutes=10)
    async def _cleanup_memory(self):
        try:
            await ai_service.purge_expired_conversations(self.bot, memory_minutes=30)
        except Exception:
            logger.error("Erreur nettoyage mémoire IA :\n%s", traceback.format_exc())

    @_cleanup_memory.before_loop
    async def _before_cleanup(self):
        await self.bot.wait_until_ready()
        # 11/11/2026 : le SDK OpenAI se chargeait à la PREMIÈRE question posée,
        # sur la boucle d'événements, et la gelait 1 à 1,4 seconde — mesuré en
        # production. On paie ce coût ici, au démarrage, sur un fil, quand
        # personne n'attend. Aucun nouvel écouteur : cette boucle existait déjà.
        try:
            if await ai_service.prechauffer_le_client():
                logger.info("Client IA préchauffé hors de la boucle : plus de gel à la 1re question.")
        except Exception:  # noqa: BLE001 — un préchauffage raté n'empêche pas de répondre
            logger.debug("Préchauffage IA ignoré", exc_info=True)

    # ---------------------------------------------------------------- EMBED LEGACY (/sentrix, /ask...)

    async def _embed(self, guild_id: int | None, *, title: str, description: str = None, kind: str = "primary") -> discord.Embed:
        """Embed IA cohérent avec +designsetup (catégorie CATEGORY_STYLES["ai"])."""
        style = design_system.CATEGORY_STYLES["ai"]
        colour_key = {"primary": "primary_color", "success": "success_color", "warning": "warning_color", "danger": "danger_color"}.get(kind, "primary_color")
        default_colour = style["colour"] if kind == "primary" else getattr(design_system.COLORS, kind)
        design = await self.bot.db.get_design_settings(guild_id) if guild_id else dict(design_system.DEFAULT_DESIGN_SETTINGS)
        return design_system.create_embed(
            title=design_system.kind_title(title, kind=kind, category_emoji=style["emoji"]),
            description=description,
            colour=design.get(colour_key, default_colour),
            footer=design.get("footer"),
        )

    def _build_ai_embed(self, question: str, answer: str, model_key: str, author) -> discord.Embed:
        # Question et réponse seulement : plus de champ « Modèle » ni de pied de page.
        e = embeds.brand("🤖 SentriX AI")
        e.add_field(name="Question", value=question[:1024] or "…", inline=False)
        e.add_field(name="Réponse", value=(answer or "…")[:1024], inline=False)
        return e

    async def _build_system_instructions(
        self,
        user_id: int | None,
        author_name: str | None = None,
        guild_id: int | None = None,
    ) -> str:
        instructions, self._creator_cache = await build_system_instructions(
            self.bot,
            user_id=user_id,
            author_name=author_name,
            creator_cache=self._creator_cache,
        )
        # 03/11/2026 : serveur réglé en anglais -> l'IA répond en anglais (elle
        # répondait « Hello tomioka, ça va ? » à « sentrix hello »).
        if guild_id is not None:
            try:
                from cogs.language_runtime import get_language

                if await get_language(self.bot, guild_id) == "en":
                    instructions += (
                        "\n\nLANGUE : ce serveur Discord est réglé en ANGLAIS. Réponds toujours "
                        "entièrement en anglais, même si le message est écrit en français, sauf "
                        "si l'utilisateur demande explicitement une autre langue."
                    )
            except Exception:  # noqa: BLE001 — la langue est un plus, pas une condition
                logger.debug("Langue du serveur illisible pour l'IA.", exc_info=True)
        return instructions

    # ---------------------------------------------------------------- APPELS IA LEGACY (compat.)

    async def ask_ai(self, prompt, history: list = None, author_name: str = None, *,
                      guild_id: int = None, channel_id: int = None, user_id: int = None,
                      command: str = None, image_urls: list[str] | None = None,
                      on_delta=None) -> str:
        """Compatibilité : utilisé par /sentrix, /ask, /summarize, +image-prompt, +explain,
        +rewrite, +fact-check — délègue au moteur centralisé (Responses API, GPT-5.6
        Terra/Sol, nouvelles instructions) en gardant exactement la même signature.

        guild_id/channel_id/user_id/command : contexte optionnel transmis à ai_service.generate()
        uniquement pour les logs serveur en cas d'erreur (jamais envoyé à OpenIA côté prompt)."""
        if guild_id is not None and channel_id is not None:
            settings = await ai_service.get_settings(self.bot, guild_id)
            if not settings["enabled"]:
                return ai_service.ERROR_DISABLED
            if not ai_service.is_channel_allowed(settings, channel_id):
                return ai_service.ERROR_CHANNEL_NOT_ALLOWED

        model_key = ai_service.pick_model(prompt if isinstance(prompt, str) else "")
        reasoning_effort = ai_service.pick_reasoning_effort(model_key, "medium")
        instructions = await self._build_system_instructions(user_id, author_name, guild_id)
        # 06/11/2026 : en conversation (mention, réponse, /sentrix), SentriX lit le
        # salon et parle comme un membre du serveur (utils/ai_conversation.py).
        # (La consigne de conversation est ajoutée au niveau de ai_service.generate
        # par cogs/ai_context_v9.py : elle couvre aussi les chemins de secours.)
        # Les wrappers historiques n'acceptent pas "attachments". Le listener
        # fournit donc la sélection validée via le contexte de CETTE requête.
        if image_urls is None:
            image_urls = list(_PASSIVE_IMAGE_CONTEXT.get())
        # Le moteur ne lit jamais des fichiers tout seul : seules les images
        # explicitement jointes au message et validées passent à OpenAI.
        content = prompt
        if image_urls:
            content = [{"type": "input_text", "text": str(prompt)}] + [
                {"type": "input_image", "image_url": url, "detail": "low"}
                for url in image_urls[:3]
            ]
        input_payload = (
            list(history) + [{"role": "user", "content": content}]
            if history else ([{"role": "user", "content": content}] if image_urls else prompt)
        )
        # GIFs / emojis d'application déjà présents dans le portail. Ne jamais
        # inventer un ID Discord ni un lien GIF. L'IA reste libre de répondre
        # sobrement et n'utilise les icônes que sur demande.
        from utils import sentrix_emojis
        if any(mot in str(prompt).casefold() for mot in ("emoji", "émoji", "gif", "sticker")):
            allowed = [sentrix_emojis.emoji(name) for name in
                       ("success", "alert", "ticket", "gift", "bouclier",
                        "musique", "ai", "notification", "gamepad", "trophy")]
            allowed = [emoji for emoji in allowed if emoji.startswith("<")]
            if allowed:
                instructions += (
                    "\nTu peux inclure au maximum deux emojis SentriX adaptés à la demande "
                    "parmi ceux-ci, sans changer leurs identifiants : " + " ".join(allowed)
                    + ". N'invente jamais un lien vers un GIF."
                )
        result = await ai_service.generate(
            input_payload, model_key=model_key, reasoning_effort=reasoning_effort, instructions=instructions,
            guild_id=guild_id, channel_id=channel_id, user_id=user_id, command=command,
            web_search=ai_service.needs_web_search(prompt),
            on_delta=on_delta,
        )
        if not result.ok:
            return result.error
        return result.text

    async def ask_ai_with_confidence(self, prompt: str, history: list = None, *,
                                      guild_id: int = None, channel_id: int = None,
                                      user_id: int = None, command: str = None) -> tuple[str, int]:
        """Comme ask_ai, mais demande aussi à l'IA un indice de confiance (1-10)."""
        model_key = ai_service.pick_model(prompt)
        reasoning_effort = ai_service.pick_reasoning_effort(model_key, "medium")
        instructions = await self._build_system_instructions(user_id, guild_id=guild_id)
        instructions += (
            "\n\nTermine TOUJOURS ta réponse par une dernière ligne exactement au format "
            "'CONFIANCE: X/10' (X = ton indice de confiance dans l'exactitude de ta réponse, entre 1 et 10)."
        )
        input_payload = prompt
        if history:
            input_payload = list(history) + [{"role": "user", "content": prompt}]
        result = await ai_service.generate(
            input_payload, model_key=model_key, reasoning_effort=reasoning_effort, instructions=instructions,
            guild_id=guild_id, channel_id=channel_id, user_id=user_id, command=command,
            web_search=ai_service.needs_web_search(prompt) or command == "fact-check",
        )
        if not result.ok:
            return result.error, 0

        content = result.text or ""
        confidence = 8
        match = re.search(r"CONFIANCE\s*:\s*(\d{1,2})\s*/\s*10", content, re.IGNORECASE)
        if match:
            confidence = max(1, min(10, int(match.group(1))))
            content = content[:match.start()].rstrip(" \n-")
        return content, confidence

    async def send_sentrix_reply(self, destination, author, question: str, *,
                                 reply_to: discord.Message = None,
                                 attachments: list[discord.Attachment] | None = None):
        """Envoie la réponse de SentriX en texte brut (sans embed), demandé par Jayden pour
        /sentrix. Partagé entre la commande /sentrix et le déclenchement par simple message
        (mention du bot ou message commençant par "sentrix" / "ssentrix").

        reply_to : le message Discord précis auquel répondre (flèche "Répondre" + ping de
        l'auteur, sans @mention littéral dans le texte). Fourni uniquement quand
        `destination` est un salon brut (déclenchement passif via on_message ci-dessous) —
        pour /sentrix (destination=ctx), SentriXContext (main.py) s'en charge déjà tout
        seul pour toute commande texte, donc reply_to reste à None dans ce cas."""

        async def _send(**kwargs):
            if reply_to is not None:
                kwargs["reference"] = discord.MessageReference(
                    message_id=reply_to.id,
                    channel_id=reply_to.channel.id,
                    guild_id=reply_to.guild.id if reply_to.guild else None,
                    fail_if_not_exists=False,
                )
                kwargs.setdefault("mention_author", True)
                kwargs.setdefault("allowed_mentions", discord.AllowedMentions(
                    everyone=False, roles=False, users=[reply_to.author], replied_user=True,
                ))
            else:
                kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
            try:
                return await destination.send(**kwargs)
            except discord.HTTPException:
                kwargs.pop("reference", None)
                kwargs.pop("mention_author", None)
                return await destination.send(**kwargs)

        guild_id = getattr(getattr(destination, "guild", None), "id", None)
        channel_id = getattr(getattr(destination, "channel", destination), "id", None)
        command = "sentrix-passif" if reply_to is not None else "sentrix"
        history = self.histories.get(author.id, [])
        author_name = getattr(author, "display_name", None) or str(author)
        # Toutes les couches de compatibilité (V57, natural fallback, HA,
        # reply recovery) reçoivent reply_to mais pas le paramètre attachments.
        # Lire les pièces jointes du vrai message, pas seulement le ContextVar
        # qui peut être vide si une couche de secours a gagné la course.
        images = list(_PASSIVE_IMAGE_CONTEXT.get())
        explicit_attachments = (
            list(attachments) if attachments is not None else
            list(getattr(reply_to, "attachments", ()) or ())
        )
        if not images and explicit_attachments:
            images = await _images_from_discord_attachments(explicit_attachments)
        textes = await _textes_from_discord_attachments(explicit_attachments) if explicit_attachments else ""
        if textes:
            question = f"{question}\n\n{textes}".strip()
        if not images and not textes and explicit_attachments:
            return await _send(
                content="Je n'ai pas pu lire ce fichier. Utilisez une image (PNG, JPG, WebP, GIF, 12 Mo max) "
                        "ou un fichier texte (.txt, .md, code…, 512 Ko max)."
            )
        if images:
            logger.info(
                "Vision Discord transmise à l'IA : %s image(s), message=%s",
                len(images), getattr(reply_to, "id", None),
            )
        # 17/11/2026 : la réponse s'affiche pendant qu'elle s'écrit. Voir
        # AffichageProgressif : rien ne change à ce qui est généré, seulement au
        # moment où on le voit — 300 ms au lieu de 1,2 à 2,3 s d'écran vide.
        apercu = AffichageProgressif(_send)
        answer = await self.ask_ai(question, history, author_name=author_name,
                                    guild_id=guild_id, channel_id=channel_id,
                                    user_id=author.id, command=command, image_urls=images,
                                    on_delta=apercu.afficher)
        if ai_service.is_error_code(answer):
            # Les conversations restent en texte libre, même en cas d'erreur.
            # L'aperçu part : mieux vaut aucun texte qu'un texte interrompu.
            await apercu.abandonner()
            return await _send(content=ai_service.error_message(answer)[:1800])
        history.append({"role": "user", "content": question})
        history.append({"role": "assistant", "content": answer})
        self.histories[author.id] = history[-10:]

        content = (answer or "…").strip()
        morceaux = ai_service.split_for_discord(content) or ["…"]
        # Le premier morceau remplace l'aperçu quand il y en a un ; sinon il part
        # comme avant. Les suivants suivent dans tous les cas.
        if not await apercu.terminer(morceaux[0]):
            await _send(content=morceaux[0])
        for chunk in morceaux[1:]:
            await _send(content=chunk)

    @commands.hybrid_command(name="sentrix", description="Demandez n'importe quoi à SentriX, l'IA du bot.")
    @app_commands.describe(question="Votre question, sur n'importe quel sujet")
    async def sentrix(self, ctx: commands.Context, *, question: str):
        if ctx.guild and await self._channel_blocks_ai(ctx.guild.id, ctx.channel.id):
            if ctx.interaction:
                return await ctx.send(
                    "Ce salon est réservé aux médias ou aux messages bloqués.",
                    ephemeral=True,
                )
            return
        if ctx.interaction:
            await ctx.defer()
        async def update_slash_progress():
            if not ctx.interaction:
                return
            for delay, text in (
                (20, "🧠 SentriX analyse la demande…"),
                (35, "⏳ Le raisonnement prend un peu plus de temps, je continue…"),
                (50, "🔄 Je termine la réponse…"),
            ):
                await asyncio.sleep(delay)
                try:
                    await ctx.interaction.edit_original_response(content=text)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return

        progress_task = asyncio.create_task(update_slash_progress())
        # ctx.typing() donne un retour immédiat ("SentriX est en train d'écrire...") même
        # en préfixe, pour ne jamais laisser l'utilisateur face à un silence total pendant
        # que l'IA réfléchit (voir REQUEST_TIMEOUT_SECONDS dans ai_service.py : la réponse
        # arrive toujours, au pire sous forme d'erreur claire, rapidement ou sous forme d'erreur claire).
        from utils import ai_conversation
        jeton_salon = ai_conversation.CONTEXTE_SALON.set("")
        try:
            async with ctx.typing():
                ancre = ctx.message if ctx.interaction is None else SimpleNamespace(
                    channel=ctx.channel, reference=None,
                )
                ai_conversation.CONTEXTE_SALON.set(await ai_conversation.transcription_recente(
                    ancre, getattr(self.bot.user, "id", None),
                ))
                await self.send_sentrix_reply(ctx, ctx.author, question)
        finally:
            ai_conversation.CONTEXTE_SALON.reset(jeton_salon)
            progress_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await progress_task

    @staticmethod
    def _normalize_request(text: str) -> str:
        return ai_command_router.normalize_request(text)

    def _natural_command_line(
        self,
        question: str,
        prefix: str,
        *,
        has_attachment: bool,
    ) -> str | None:
        return ai_command_router.natural_command_line(
            self.bot,
            question,
            prefix,
            has_attachment=has_attachment,
        )
    async def _invoke_command_line(self, message: discord.Message, command_line: str) -> bool:
        """Exécute UNE commande existante sans modifier le message Discord d'origine.

        Le passage par bot.invoke() est volontaire : permission_guard/access_matrix,
        checks.action_validation, convertisseurs Discord, hiérarchie, cooldowns, services
        métier, logs et persistance restent exactement ceux de la commande classique.
        """
        synthetic_message = copy.copy(message)
        synthetic_message.content = command_line
        ctx = await self.bot.get_context(synthetic_message)
        if ctx.command is None:
            return False
        await self.bot.invoke(ctx)
        return True

    def _pending_key(self, message: discord.Message) -> tuple[int, int]:
        return (int(message.guild.id), int(message.author.id))

    def _remember_pending(self, message: discord.Message, action: ai_actions.ParsedAction) -> None:
        self._pending_actions[self._pending_key(message)] = (time.monotonic() + 120.0, action)

    def _take_pending(self, message: discord.Message) -> ai_actions.ParsedAction | None:
        key = self._pending_key(message)
        item = self._pending_actions.get(key)
        if item is None:
            return None
        expires_at, action = item
        if time.monotonic() > expires_at:
            self._pending_actions.pop(key, None)
            return None
        return action

    def _remember_recent_target(self, message: discord.Message, member: discord.Member) -> None:
        self._recent_targets[self._pending_key(message)] = (
            time.monotonic() + 90.0,
            int(member.id),
        )

    def _recent_target(self, message: discord.Message) -> discord.Member | None:
        key = self._pending_key(message)
        item = self._recent_targets.get(key)
        if item is None:
            return None
        expires_at, member_id = item
        if time.monotonic() > expires_at:
            self._recent_targets.pop(key, None)
            return None
        member = message.guild.get_member(int(member_id))
        if member is None:
            self._recent_targets.pop(key, None)
        return member

    async def _send_readonly_setup(
        self,
        message: discord.Message,
        denial: str = "",
        *,
        section: str | None = None,
    ) -> None:
        """Vue de consultation : aucune écriture, aucun composant de configuration."""
        try:
            from . import setup_control_center
            conf = await self.bot.db.get_guild_config(message.guild.id)
            statuses = await setup_control_center.module_statuses(self.bot, message.guild, conf)
            rows = []
            for key, (state, summary, errors) in statuses.items():
                if section and key != section:
                    continue
                raw_state = str(getattr(state, "value", state) or "")
                label = {
                    "active": "Actif", "inactive": "Inactif", "unconfigured": "Non configuré",
                    "error": "Erreur", "enabled": "Actif", "disabled": "Inactif",
                }.get(raw_state.casefold(), raw_state or "État inconnu")
                detail = str(summary or "").strip()
                if errors:
                    detail += (" · " if detail else "") + str(errors[0])
                rows.append(f"**{key.capitalize()}** — {label}" + (f" · {detail}" if detail else ""))
            body = "\n".join(rows[:12]) or "Aucune configuration à afficher."
        except Exception:
            logger.exception("Lecture seule du setup impossible.")
            body = "La configuration ne peut pas être chargée pour le moment."

        view = discord.ui.View(timeout=120)
        view.add_item(discord.ui.Button(
            label="Ouvrir le Dashboard",
            style=discord.ButtonStyle.link,
            url=getattr(config, "DASHBOARD_SHARE_URL", config.DASHBOARD_APP_URL),
        ))
        note = (
            "\n\n-# Mode lecture seule : vous pouvez consulter cet état, mais pas modifier "
            "la configuration sans les permissions nécessaires."
        )
        if denial:
            note += "\n-# " + denial.replace("\n", " ")[:350]
        await message.reply(
            "**SentriX — Setup (lecture seule)**\n" + body + note,
            view=view,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _propose_log_configuration(self, message: discord.Message) -> None:
        proposals = ai_actions.propose_log_routes(message.guild)
        if not proposals:
            return await message.reply(
                "Je n’ai trouvé aucun routage de logs suffisamment clair. "
                "Créez des salons explicites comme #logs-moderation, #logs-messages, "
                "#logs-vocal ou #logs-tickets, puis réessayez.",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        lines = [
            f"**{proposal.label}** → <#{proposal.channel_id}>"
            for proposal in proposals
        ]
        view = _LogConfigConfirmView(
            self,
            source_message=message,
            author_id=message.author.id,
            proposals=proposals,
        )
        sent = await message.reply(
            "J’ai analysé le nom, le sujet et la catégorie de vos salons. "
            "Je propose :\n\n" + "\n".join(lines)
            + "\n\nJe n’ai encore rien modifié. Voulez-vous appliquer cette configuration ?",
            view=view,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        view.message = sent

    async def _send_dashboard_link(self, message: discord.Message) -> None:
        view = discord.ui.View(timeout=120)
        view.add_item(discord.ui.Button(
            label="Ouvrir le Dashboard",
            style=discord.ButtonStyle.link,
            url=getattr(config, "DASHBOARD_SHARE_URL", config.DASHBOARD_APP_URL),
        ))
        await message.reply(
            "Dashboard SentriX :",
            view=view,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _ask_for_missing_action_slot(
        self,
        message: discord.Message,
        action: ai_actions.ParsedAction,
        slot: str,
        *,
        member: discord.Member | None = None,
    ) -> None:
        self._remember_pending(message, action)
        question = await message.reply(
            ai_actions.missing_prompt(action.intent, slot, target=member),
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        maintenant = time.monotonic()
        posees = {i: q for i, q in self._questions_posees.items() if q[0] > maintenant}
        if getattr(question, "id", None):
            posees[question.id] = (maintenant + 120.0, self._pending_key(message), action)
        self._questions_posees = posees
        self._reponses_attendues[message.channel.id] = (maintenant + 60.0, message.author.id)

    def _repond_a_la_question(self, message: discord.Message) -> bool:
        """« Humain » écrit juste après « Quel nom… ? », sans répondre ni mentionner : seulement le
        message suivant de la personne interrogée, s'il ne répond pas à quelqu'un d'autre."""
        attendues = self.__dict__.get("_reponses_attendues", {})
        attendue = attendues.get(message.channel.id)
        if attendue is None or attendue[1] != message.author.id:
            return False
        del attendues[message.channel.id]
        return attendue[0] > time.monotonic() and getattr(message, "reference", None) is None

    def _question_citee(self, message: discord.Message) -> ai_actions.ParsedAction | None:
        """L'action dont SentriX demandait un détail dans le message auquel on répond. Les droits
        vérifiés ensuite sont ceux de la personne qui répond."""
        cite = getattr(getattr(message, "reference", None), "message_id", None)
        item = self._questions_posees.pop(cite, None) if cite else None
        if item is None or item[0] <= time.monotonic():
            return None
        self._pending_actions.pop(item[1], None)  # la question est réglée, pour qui l'avait fait poser aussi
        return item[2]

    def _suite_de_role(self, message: discord.Message, question: str) -> ai_actions.ParsedAction | None:
        """« donne-le moi » en réponse à SentriX qui vient de nommer UN rôle existant."""
        cite = getattr(getattr(message, "reference", None), "resolved", None)
        if cite is None or getattr(getattr(cite, "author", None), "id", None) != getattr(self.bot.user, "id", 0):
            return None
        texte = str(getattr(cite, "content", "") or "")
        cible = ai_actions.suite_role(question, texte)
        if cible is None:
            return None
        noms = re.findall(r"<@&\d{15,22}>", texte) + re.findall(r"\*\*([^*\n]{1,100})\*\*", texte)
        roles = {role for nom in noms if (role := self._resolve_native_role(message.guild, nom)[0]) is not None}
        if len(roles) == 1:
            role = f"<@&{roles.pop().id}>"
        else:
            # Rôle annoncé mais jamais créé : l'action le dit, au lieu de redemander une confirmation sans fin.
            annonces = set(re.findall(r"r[oô]le \*\*([^*\n]{1,100})\*\*", texte, re.IGNORECASE))
            if roles or len(annonces) != 1:
                return None
            role = annonces.pop()
        slots = {"role": role, **({"target": cible} if cible else {})}
        return ai_actions.ParsedAction("role.give", slots, 99, "local")

    @staticmethod
    def _native_slot_grounded(message: discord.Message, value: object) -> bool:
        """Refuse qu'un classifieur IA invente une cible ou un paramètre Discord."""
        raw = str(value or "").strip()
        if not raw:
            return True
        source = ai_actions.normalize_text(message.content)
        wanted = ai_actions.normalize_text(raw)
        ids = re.findall(r"\d{15,22}", raw)
        if ids and not all(item in message.content for item in ids):
            return False
        return not wanted or wanted in source

    @staticmethod
    def _resolve_native_channel(guild: discord.Guild, raw: str, *, voice: bool | None = None):
        value = str(raw or "").strip()
        candidates = list(guild.channels)
        if voice is True:
            candidates = [c for c in candidates if isinstance(c, (discord.VoiceChannel, discord.StageChannel))]
        elif voice is False:
            candidates = [c for c in candidates if isinstance(c, (discord.TextChannel, discord.Thread))]
        match = re.fullmatch(r"<#(\d{15,22})>", value) or re.fullmatch(r"(\d{15,22})", value)
        if match:
            channel = guild.get_channel(int(match.group(1)))
            if channel in candidates:
                return channel, ()
            return None, ()
        wanted = ai_actions.normalize_text(value.lstrip("#"))
        exact = [c for c in candidates if ai_actions.normalize_text(getattr(c, "name", "")) == wanted]
        if len(exact) == 1:
            return exact[0], ()
        if len(exact) > 1:
            return None, tuple(exact[:5])
        return None, ()

    @staticmethod
    def _resolve_native_role(guild: discord.Guild, raw: str):
        value = str(raw or "").strip()
        match = re.fullmatch(r"<@&(\d{15,22})>", value) or re.fullmatch(r"(\d{15,22})", value)
        if match:
            role = guild.get_role(int(match.group(1)))
            return role, ()
        wanted = ai_actions.normalize_text(value.lstrip("@"))
        exact = [r for r in guild.roles if ai_actions.normalize_text(r.name) == wanted]
        if len(exact) == 1:
            return exact[0], ()
        if len(exact) > 1:
            return None, tuple(exact[:5])
        return None, ()

    @staticmethod
    def _resolve_native_category(guild: discord.Guild, raw: str):
        value = str(raw or "").strip()
        match = re.fullmatch(r"<#(\d{15,22})>", value) or re.fullmatch(r"(\d{15,22})", value)
        if match:
            channel = guild.get_channel(int(match.group(1)))
            return (channel, ()) if isinstance(channel, discord.CategoryChannel) else (None, ())
        wanted = ai_actions.normalize_text(value.lstrip("#"))
        exact = [cat for cat in guild.categories if ai_actions.normalize_text(cat.name) == wanted]
        if len(exact) == 1:
            return exact[0], ()
        if len(exact) > 1:
            return None, tuple(exact[:5])
        return None, ()

    @staticmethod
    def _parse_native_colour(raw: str) -> discord.Colour | None:
        value = ai_actions.normalize_text(raw)
        named = {
            "rouge": 0xED4245, "red": 0xED4245,
            "bleu": 0x3498DB, "blue": 0x3498DB,
            "vert": 0x57F287, "green": 0x57F287,
            "jaune": 0xFEE75C, "yellow": 0xFEE75C,
            "orange": 0xE67E22,
            "violet": 0x9B59B6, "purple": 0x9B59B6,
            "rose": 0xEB459E, "pink": 0xEB459E,
            "noir": 0x1F1F1F, "black": 0x1F1F1F,
            "blanc": 0xFFFFFF, "white": 0xFFFFFF,
            "gris": 0x95A5A6, "grey": 0x95A5A6, "gray": 0x95A5A6,
            # Revue Codex (PR #712) : le routeur reconnaissait aussi ces couleurs à
            # la création d'un rôle ; sans elles ici, la création était refusée.
            "turquoise": 0x1ABC9C, "teal": 0x1ABC9C, "cyan": 0x00BCD4,
            "marron": 0x8B4513, "brown": 0x8B4513,
            "or": 0xF1C40F, "gold": 0xF1C40F,
            "blurple": 0x5865F2,
        }
        if value in named:
            return discord.Colour(named[value])
        match = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(raw or "").strip())
        if match:
            return discord.Colour(int(match.group(1), 16))
        return None

    #: Une demande de ping par minute et par membre (23/11/2026).
    PING_DELAI_S = 60

    def _attente_ping(self, guild_id: int, user_id: int) -> int:
        """Secondes restantes avant le prochain ping autorisé (0 = autorisé, et noté)."""
        import time as _time

        derniers = self.__dict__.setdefault("_pings_ia", {})
        cle = (int(guild_id), int(user_id))
        maintenant = _time.monotonic()
        reste = self.PING_DELAI_S - (maintenant - derniers.get(cle, -1e9))
        if reste > 0:
            return int(reste) + 1
        if len(derniers) > 5000:
            derniers.clear()
        derniers[cle] = maintenant
        return 0

    @staticmethod
    def _membre_au_hasard(message):
        """Un membre humain, autre que l'auteur, qui voit le salon de la demande."""
        import random

        canal = message.channel
        candidats = [
            m for m in getattr(message.guild, "members", []) or []
            if not m.bot and m.id != message.author.id
            and canal.permissions_for(m).view_channel
        ]
        return random.choice(candidats) if candidats else None

    async def _message_prive(self, message, action, member, reply) -> bool:
        """« mp moi » : SentriX écrit en privé, et la conversation y continue 24 h.

        22/11/2026 : « genre ça MP la personne en lui disant "tu voulais me dire
        quoi" ». Vers soi-même, tout le monde peut le demander. Vers un autre
        membre, il faut « Modérer les membres » et un texte : le message privé
        dit qui l'envoie, pour qu'on ne puisse pas faire parler SentriX à sa place.
        """
        from utils import mp_ouvertes

        guild, actor = message.guild, message.author
        texte = str(action.slots.get("text") or "").strip()
        vers_autrui = member is not None and member.id != actor.id
        if vers_autrui:
            # Défense en profondeur : _execute_native_action a déjà vérifié
            # « Modérer les membres » avant d'arriver ici.
            perms = getattr(actor, "guild_permissions", None)
            if actor.id != guild.owner_id and not getattr(perms, "moderate_members", False):
                await reply("Il faut la permission **Modérer les membres** pour que j'écrive à un autre membre.")
                return True
            if getattr(member, "bot", False):
                await reply("Je n'écris pas en privé à un bot.")
                return True
            if not texte:
                await reply(f"Que voulez-vous que je dise à {member.mention} ?")
                return True
            corps = (
                f"📩 **Message de {actor.display_name}** (serveur **{guild.name}**) :\n"
                f"> {texte[:1500]}"
            )
            destinataire = member
        else:
            corps = (
                f"👋 Bonjour {actor.display_name} ! Vous m'avez demandé de vous écrire depuis "
                f"**{guild.name}**.\n"
                + (f"> {texte[:500]}\n" if texte else "")
                + "Vous vouliez me dire quoi ? Répondez-moi ici, je vous écoute."
            )
            destinataire = actor
        try:
            await destinataire.send(corps, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            qui = "ses" if vers_autrui else "vos"
            await reply(f"Je ne peux pas écrire en privé : {qui} messages privés sont fermés.")
            return True
        except discord.HTTPException:
            await reply("Discord a refusé l'envoi du message privé. Réessayez dans un instant.")
            return True
        if not vers_autrui:
            try:
                await mp_ouvertes.ouvrir(self.bot, actor.id, guild.id)
            except Exception:  # noqa: BLE001 — le MP est parti ; la fenêtre est un plus
                logger.warning("Fenêtre de conversation privée non ouverte pour %s.", actor.id, exc_info=True)
            await reply("📩 Je vous ai écrit en message privé.")
        else:
            await reply(f"📩 Message privé envoyé à {member.mention}.")
        return True

    async def _execute_native_action(
        self,
        message: discord.Message,
        action: ai_actions.ParsedAction,
        *,
        member: discord.Member | None = None,
    ) -> bool:
        """Exécute une petite surface Discord native, avec permissions et hiérarchie.

        Le classifieur choisit seulement un intent du registre. Toutes les décisions
        d'autorisation et toute résolution d'objet Discord restent locales.
        """
        guild = message.guild
        actor = message.author
        me = guild.me
        if me is None:
            await message.reply("SentriX n’est pas prêt sur ce serveur.", mention_author=False)
            return True

        async def reply(text: str):
            await message.reply(
                text,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        # Un slot produit par IA doit provenir textuellement de la demande. Les parseurs
        # locaux sont déjà déterministes et ne passent pas par cette garde.
        if action.source in {"ai", "plan"}:
            for key, value in action.slots.items():
                if key in {"reason", "duration", "count", "state", "section"}:
                    continue
                if not self._native_slot_grounded(message, value):
                    await reply(
                        "Je peux faire cette action, mais je ne veux pas inventer un paramètre. "
                        "Précisez le membre, rôle, salon ou nom directement dans votre demande."
                    )
                    return True

        intent = action.intent
        reason = f"Action naturelle SentriX demandée par {actor} ({actor.id})"

        if intent == "voice.join":
            voice_state = getattr(actor, "voice", None)
            channel = getattr(voice_state, "channel", None)
            if channel is None:
                await reply("Rejoignez d’abord le salon vocal dans lequel vous voulez que SentriX vienne.")
                return True
            perms = channel.permissions_for(me)
            if not perms.connect:
                await reply("Je n’ai pas la permission **Se connecter** dans ce salon vocal.")
                return True
            try:
                vc = guild.voice_client
                voix = self.bot.get_cog("VoixIA")
                parle = voix is not None and (await voix.autorisee(guild))[0]
                if vc and vc.is_connected():
                    if vc.channel.id != channel.id:
                        await vc.move_to(channel)
                    if parle:
                        await voix.venir(channel)
                        vc = guild.voice_client  # venir() peut avoir rouvert la connexion
                        if vc is None:
                            await reply("Je n’ai pas pu rejoindre ce salon vocal. Vérifiez mes permissions vocales.")
                            return True
                else:
                    if parle:
                        await reply(
                            f"J’ai rejoint **{channel.name}**. Commencez par « SentriX » pour me parler."
                            if await voix.venir(channel) else
                            "Je n’ai pas pu rejoindre ce salon vocal. Vérifiez mes permissions vocales."
                        )
                        return True
                    vc = await channel.connect()
                music = self.bot.get_cog("Music")
                if music is not None and hasattr(music, "get_queue"):
                    queue = music.get_queue(guild.id)
                    queue.voice_client = vc
                    queue.text_channel = message.channel
                await reply(f"J’ai rejoint **{channel.name}**.")
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("Action naturelle voice.join impossible: %s", exc)
                await reply("Je n’ai pas pu rejoindre ce salon vocal. Vérifiez mes permissions vocales.")
            return True

        if intent == "voice.leave":
            vc = guild.voice_client
            if vc is None or not vc.is_connected():
                await reply("Je ne suis dans aucun salon vocal sur ce serveur.")
                return True
            same_channel = bool(getattr(actor, "voice", None) and actor.voice.channel == vc.channel)
            can_manage = bool(
                actor.guild_permissions.move_members
                or actor.guild_permissions.manage_guild
                or actor.guild_permissions.administrator
            )
            if not same_channel and not can_manage:
                await reply("Vous devez être dans mon salon vocal ou avoir une permission de gestion du serveur.")
                return True
            try:
                await vc.disconnect()
                music = self.bot.get_cog("Music")
                if music is not None and hasattr(music, "get_queue"):
                    queue = music.get_queue(guild.id)
                    queue.voice_client = None
                    queue.tracks.clear()
                    queue.history.clear()
                    queue.current = None
                await reply("J’ai quitté le salon vocal et arrêté la lecture.")
            except discord.HTTPException:
                await reply("Je n’ai pas réussi à quitter le salon vocal.")
            return True

        if intent == "member.ping":
            # Ouvert à tous (23/11/2026), mais limité : jamais @everyone, @here
            # ni un rôle, un seul membre, une demande par minute et par membre.
            # Le contrôle « auteur » de ce bloc est la limite elle-même, et non
            # une permission : demander un ping n'exige aucun droit.
            if member is None:
                await reply("Qui voulez-vous que je mentionne ?")
                return True
            if getattr(member, "bot", False):
                await reply("Je ne mentionne pas un bot.")
                return True
            # Revue Codex (PR #719) : la permission EFFECTIVE du salon, pas celle du
            # serveur — SentriX peut n'avoir le droit d'écrire que par une
            # permission propre au salon (utils/channel_profiles en pose).
            droits = message.channel.permissions_for(me)
            peut_ecrire = (
                droits.send_messages_in_threads
                if isinstance(message.channel, discord.Thread)
                else droits.send_messages
            )
            if not peut_ecrire:
                await reply("Il me manque la permission **Envoyer des messages** dans ce salon.")
                return True
            attente = self._attente_ping(guild.id, actor.id)
            if attente:
                await reply(f"Doucement : encore {attente} s avant de pouvoir faire mentionner quelqu'un.")
                return True
            await message.channel.send(
                f"{member.mention} — {getattr(actor, 'display_name', 'quelqu’un')} vous appelle.",
                allowed_mentions=discord.AllowedMentions(users=[member], everyone=False, roles=False),
            )
            return True

        if intent == "member.dm":
            # Écrire à un AUTRE membre : staff seulement. « mp moi » est ouvert à
            # tous, puisque l'auteur est le destinataire.
            if (
                member is not None and member.id != actor.id
                and actor.id != guild.owner_id
                and not actor.guild_permissions.moderate_members
            ):
                await reply("Il faut la permission **Modérer les membres** pour que j'écrive à un autre membre.")
                return True
            return await self._message_prive(message, action, member, reply)

        if intent == "server.rename":
            if actor.id != guild.owner_id and not actor.guild_permissions.manage_guild:
                await reply("Il faut la permission **Gérer le serveur** pour le renommer.")
                return True
            if not me.guild_permissions.manage_guild:
                await reply("Il me manque la permission **Gérer le serveur**.")
                return True
            nom = str(action.slots.get("name") or "").strip()[:100]
            if len(nom) < 2:
                await reply("Le nom doit faire au moins 2 caractères.")
                return True
            ancien = guild.name
            try:
                await guild.edit(name=nom, reason=reason)
                await reply(f"C'est fait : **{ancien}** s'appelle maintenant **{nom}**.")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Discord a refusé le renommage du serveur.")
            return True

        if intent == "category.create":
            if not actor.guild_permissions.manage_channels:
                await reply("Vous n’avez pas la permission **Gérer les salons**.")
                return True
            if not me.guild_permissions.manage_channels:
                await reply("Il me manque la permission **Gérer les salons**.")
                return True
            name = str(action.slots.get("name") or "").strip()[:100]
            if not name:
                await reply("Le nom de la catégorie est manquant.")
                return True
            if any(ai_actions.normalize_text(cat.name) == ai_actions.normalize_text(name) for cat in guild.categories):
                await reply(f"Une catégorie **{name}** existe déjà.")
                return True
            try:
                created = await guild.create_category(name, reason=reason)
                await reply(f"Catégorie créée : **{created.name}**.")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Je n’ai pas pu créer cette catégorie.")
            return True

        if intent == "category.restrict_role":
            if not (actor.guild_permissions.manage_channels and actor.guild_permissions.manage_roles):
                await reply("Vous devez avoir **Gérer les salons** et **Gérer les rôles**.")
                return True
            if not (me.guild_permissions.manage_channels and me.guild_permissions.manage_roles):
                await reply("Il me faut **Gérer les salons** et **Gérer les rôles** pour modifier les accès.")
                return True
            category, category_ambiguous = self._resolve_native_category(
                guild, str(action.slots.get("category") or "")
            )
            role, role_ambiguous = self._resolve_native_role(
                guild, str(action.slots.get("role") or "")
            )
            if category_ambiguous or role_ambiguous:
                await reply("Le rôle ou la catégorie est ambigu. Donnez leurs noms exacts.")
                return True
            if category is None:
                await reply("Je ne trouve pas clairement cette catégorie.")
                return True
            if role is None or role.is_default() or role.managed:
                await reply("Je ne trouve pas clairement ce rôle, ou Discord ne permet pas de le gérer.")
                return True
            if actor.id != guild.owner_id and actor.top_role <= role:
                await reply("Votre rôle le plus haut doit être au-dessus du rôle autorisé.")
                return True
            if me.top_role <= role:
                await reply("Mon rôle SentriX doit être au-dessus du rôle autorisé.")
                return True
            try:
                await category.set_permissions(guild.default_role, view_channel=False, reason=reason)
                await category.set_permissions(
                    role,
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    connect=True,
                    speak=True,
                    reason=reason,
                )
                await reply(f"Accès de **{category.name}** limité à **{role.name}** (et aux permissions supérieures de Discord).")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Je n’ai pas pu modifier les permissions de cette catégorie.")
            return True

        if intent in {"channel.create_voice", "channel.create_text", "channel.rename"}:
            if not actor.guild_permissions.manage_channels:
                await reply("Vous n’avez pas la permission **Gérer les salons**.")
                return True
            if not me.guild_permissions.manage_channels:
                await reply("Il me manque la permission **Gérer les salons**.")
                return True

            if intent == "channel.rename":
                channel, ambiguous = self._resolve_native_channel(guild, str(action.slots.get("channel") or ""))
                if ambiguous:
                    await reply("Plusieurs salons portent ce nom. Mentionnez directement le salon à renommer.")
                    return True
                if channel is None:
                    await reply("Je ne trouve pas clairement le salon à renommer.")
                    return True
                try:
                    await channel.edit(name=str(action.slots["name"])[:100], reason=reason)
                    await reply(f"Salon renommé en **{channel.name}**.")
                except (discord.Forbidden, discord.HTTPException):
                    await reply("Je n’ai pas pu renommer ce salon.")
                return True

            category = None
            category_name = str(action.slots.get("category") or "").strip()
            if category_name:
                wanted = ai_actions.normalize_text(category_name)
                matches = [x for x in guild.categories if ai_actions.normalize_text(x.name) == wanted]
                if len(matches) != 1:
                    await reply("Je ne trouve pas clairement cette catégorie. Donnez son nom exact.")
                    return True
                category = matches[0]
            name = str(action.slots.get("name") or "").strip()[:100]
            try:
                if intent == "channel.create_voice":
                    created = await guild.create_voice_channel(name, category=category, reason=reason)
                    await reply(f"Salon vocal créé : **{created.name}**.")
                else:
                    created = await guild.create_text_channel(name, category=category, reason=reason)
                    await reply(f"Salon textuel créé : **#{created.name}**.")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Je n’ai pas pu créer ce salon. Vérifiez mes permissions et la limite de salons.")
            return True

        if intent in {"role.create", "role.rename", "role.color", "role.give", "role.remove"}:
            if not actor.guild_permissions.manage_roles:
                await reply("Vous n’avez pas la permission **Gérer les rôles**.")
                return True
            if not me.guild_permissions.manage_roles:
                await reply("Il me manque la permission **Gérer les rôles**.")
                return True
            if intent in {"role.color", "role.rename"}:
                role, ambiguous = self._resolve_native_role(guild, str(action.slots.get("role") or ""))
                if ambiguous:
                    await reply("Plusieurs rôles portent ce nom. Mentionnez directement le rôle.")
                    return True
                if role is None or role.is_default() or role.managed:
                    await reply("Je ne trouve pas ce rôle, ou Discord ne permet pas de le modifier.")
                    return True
                colour = self._parse_native_colour(str(action.slots.get("color") or ""))
                if intent == "role.color" and colour is None:
                    await reply("Couleur invalide. Utilisez un nom simple comme **rouge** ou un code **#RRGGBB**.")
                    return True
                if actor.id != guild.owner_id and actor.top_role <= role:
                    await reply("Votre rôle le plus haut doit être au-dessus du rôle à modifier.")
                    return True
                if me.top_role <= role:
                    await reply("Mon rôle SentriX doit être au-dessus du rôle à modifier.")
                    return True
                try:
                    if intent == "role.rename":
                        ancien = role.name
                        await role.edit(name=str(action.slots["name"])[:100], reason=reason)
                        await reply(f"Rôle **{ancien}** renommé en **{str(action.slots['name'])[:100]}**.")
                        return True
                    await role.edit(colour=colour, reason=reason)
                    await reply(f"Couleur de **{role.name}** mise à jour.")
                except (discord.Forbidden, discord.HTTPException):
                    await reply("Je n’ai pas pu modifier ce rôle.")
                return True

            if intent == "role.create":
                name = str(action.slots["name"]).strip()[:100]
                # 22/11/2026 : un deuxième « Ping live » ne sert à rien et embrouille
                # les sélecteurs de /setup : on signale celui qui existe déjà.
                existant = next(
                    (r for r in guild.roles if ai_actions.normalize_text(r.name) == ai_actions.normalize_text(name)),
                    None,
                )
                if existant is not None:
                    await reply(f"Le rôle {existant.mention} existe déjà.")
                    return True
                colour = discord.Colour.default()
                couleur = str(action.slots.get("color") or "").strip()
                if couleur:
                    parsed = self._parse_native_colour(couleur)
                    if parsed is None:
                        await reply("Couleur invalide. Utilisez un nom simple comme **rouge** ou un code **#RRGGBB**.")
                        return True
                    colour = parsed
                try:
                    role = await guild.create_role(name=name, colour=colour, reason=reason)
                    await reply(f"Rôle créé : {role.mention}.")
                except (discord.Forbidden, discord.HTTPException):
                    await reply("Je n’ai pas pu créer ce rôle.")
                return True

            role, ambiguous = self._resolve_native_role(guild, str(action.slots.get("role") or ""))
            if ambiguous:
                await reply("Plusieurs rôles portent ce nom. Mentionnez directement le rôle.")
                return True
            if role is None or role.is_default() or role.managed:
                await reply("Je ne trouve pas ce rôle, ou Discord ne permet pas de le modifier.")
                return True
            if member is None:
                await reply("Je ne trouve pas clairement le membre visé.")
                return True
            if actor.id != guild.owner_id and actor.top_role <= role:
                await reply("Votre rôle le plus haut doit être au-dessus du rôle que vous voulez gérer.")
                return True
            if me.top_role <= role:
                await reply("Mon rôle SentriX doit être placé au-dessus de ce rôle.")
                return True
            if role.permissions.administrator and not actor.guild_permissions.administrator:
                await reply("Seul un administrateur peut attribuer ou retirer un rôle **Administrateur** via SentriX.")
                return True
            try:
                if intent == "role.give":
                    await member.add_roles(role, reason=reason)
                    await reply(f"Rôle **{role.name}** ajouté à **{member.display_name}**.")
                else:
                    await member.remove_roles(role, reason=reason)
                    await reply(f"Rôle **{role.name}** retiré à **{member.display_name}**.")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Discord a refusé la modification de ce rôle. Vérifiez la hiérarchie.")
            return True

        if intent == "security.block_link":
            if not (actor.guild_permissions.manage_guild or actor.guild_permissions.manage_messages):
                await reply("Vous n’avez pas la permission **Gérer le serveur** ou **Gérer les messages**.")
                return True
            if not me.guild_permissions.manage_messages:
                await reply("Il me manque la permission **Gérer les messages** pour appliquer cette règle.")
                return True
            raw_link = str(action.slots.get("link") or "").strip()
            if action.source in {"ai", "plan"} and not self._native_slot_grounded(message, raw_link):
                await reply("Je ne veux pas inventer le lien. Collez le lien ou domaine à bloquer dans la demande.")
                return True
            if not raw_link:
                await reply("Lien ou domaine manquant.")
                return True
            try:
                await self.bot.db.execute(
                    "INSERT OR IGNORE INTO blacklist_links (guild_id, value, created_by, created_at) VALUES (?, ?, ?, CAST(strftime('%s','now') AS INTEGER))",
                    (guild.id, raw_link.casefold(), actor.id),
                )
                automod = self.bot.get_cog("Automod")
                if automod is not None:
                    cache = getattr(automod, "blacklist_links_cache", None)
                    if isinstance(cache, dict):
                        cache.pop(guild.id, None)
                    sync_targeted = getattr(automod, "_sync_native_target_links_rule", None)
                    if callable(sync_targeted):
                        await sync_targeted(guild)
                    await automod.log_action(
                        guild,
                        embeds.warning(
                            "Lien ciblé censuré via action naturelle",
                            f"Demandeur : {actor.mention} (`{actor.id}`)\nLien/domaine : `{raw_link[:250]}`\nMode : règle ciblée uniquement",
                        ),
                    )
                logger.info(
                    "Action naturelle security.block_link guild=%s actor=%s link=%r mode=targeted",
                    guild.id,
                    actor.id,
                    raw_link,
                )
                await reply("Lien ajouté à la liste noire ciblée.")
            except Exception:
                logger.exception("Action naturelle security.block_link impossible.")
                await reply("Je n’ai pas pu appliquer cette règle anti-liens.")
            return True

        if intent == "message.send":
            if not actor.guild_permissions.manage_messages:
                await reply("Vous n’avez pas la permission **Gérer les messages** pour me faire parler dans un autre salon.")
                return True
            channel, ambiguous = self._resolve_native_channel(
                guild, str(action.slots.get("channel") or ""), voice=False
            )
            if ambiguous:
                await reply("Plusieurs salons correspondent. Mentionnez directement le salon.")
                return True
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                await reply("Je ne trouve pas ce salon textuel.")
                return True
            actor_perms = channel.permissions_for(actor)
            bot_perms = channel.permissions_for(me)
            if not (actor_perms.view_channel and actor_perms.send_messages):
                await reply("Vous n’avez pas accès en écriture à ce salon.")
                return True
            if not (bot_perms.view_channel and bot_perms.send_messages):
                await reply("Je ne peux pas écrire dans ce salon.")
                return True
            text = str(action.slots.get("text") or "").strip()[:1900]
            await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            await reply(f"Message envoyé dans **#{channel.name}**.")
            return True

        if intent == "embed.send":
            if not actor.guild_permissions.manage_messages:
                await reply("Vous n’avez pas la permission **Gérer les messages** pour envoyer un embed avec SentriX.")
                return True
            raw_channel = str(action.slots.get("channel") or "").strip()
            if raw_channel:
                channel, ambiguous = self._resolve_native_channel(guild, raw_channel, voice=False)
                if ambiguous:
                    await reply("Plusieurs salons correspondent. Mentionnez directement le salon.")
                    return True
                if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                    await reply("Je ne trouve pas ce salon textuel.")
                    return True
            else:
                channel = message.channel

            actor_perms = channel.permissions_for(actor)
            bot_perms = channel.permissions_for(me)
            if not (actor_perms.view_channel and actor_perms.send_messages):
                await reply("Vous n’avez pas accès en écriture à ce salon.")
                return True
            if not (bot_perms.view_channel and bot_perms.send_messages and bot_perms.embed_links):
                await reply("Je ne peux pas envoyer d’embed dans ce salon.")
                return True

            wants_everyone = (
                str(action.slots.get("mention_everyone") or "").casefold() in {"1", "true", "yes", "oui", "on"}
                or "@everyone" in message.content
                or "@here" in message.content
            )
            if wants_everyone and not actor_perms.mention_everyone:
                await reply("Vous n’avez pas la permission **Mentionner @everyone, @here et tous les rôles**.")
                return True
            if wants_everyone and not bot_perms.mention_everyone:
                await reply("Il me manque la permission **Mentionner @everyone, @here et tous les rôles** dans ce salon.")
                return True

            text = str(action.slots.get("text") or "").strip()[:4000]
            title = str(action.slots.get("title") or "SentriX").strip()[:256] or "SentriX"
            count = action.slots.get("count")
            if count is not None and text == str(count):
                text = f"Valeur : **{int(count)}**"

            colour = discord.Colour(config.COLOR_BRAND)
            raw_colour = str(action.slots.get("color") or "").strip()
            if raw_colour:
                parsed_colour = self._parse_native_colour(raw_colour)
                if parsed_colour is None:
                    await reply("Couleur d’embed invalide. Utilisez par exemple **rouge** ou **#ff0000**.")
                    return True
                colour = parsed_colour

            embed = discord.Embed(
                title=title,
                description=text or None,
                colour=colour,
            )

            footer = str(action.slots.get("footer") or "").strip()[:2048]
            embed.set_footer(text=footer or f"SentriX • demandé par {actor.display_name}")

            image = str(action.slots.get("image") or "").strip()
            thumbnail = str(action.slots.get("thumbnail") or "").strip()
            for label, url in (("image", image), ("miniature", thumbnail)):
                if url and not re.match(r"^https?://[^\s<]+$", url, re.IGNORECASE):
                    await reply(f"URL d’{label} invalide : utilisez un lien http(s) direct.")
                    return True
            if image:
                embed.set_image(url=image[:500])
            if thumbnail:
                embed.set_thumbnail(url=thumbnail[:500])

            fields = action.slots.get("fields")
            if isinstance(fields, list):
                for field in fields[:10]:
                    if not isinstance(field, dict):
                        continue
                    name = str(field.get("name") or "").strip()[:256]
                    value = str(field.get("value") or "").strip()[:1024]
                    if name and value:
                        embed.add_field(name=name, value=value, inline=bool(field.get("inline", False)))

            view = None
            button_url = str(action.slots.get("button_url") or "").strip()
            button_label = str(action.slots.get("button_label") or "Ouvrir").strip()[:80] or "Ouvrir"
            if button_url:
                if not re.match(r"^https?://[^\s<]+$", button_url, re.IGNORECASE):
                    await reply("URL du bouton invalide : utilisez un lien http(s).")
                    return True
                view = discord.ui.View(timeout=None)
                view.add_item(discord.ui.Button(label=button_label, url=button_url[:500]))

            content = (
                "@everyone" if wants_everyone and "@everyone" in message.content
                else ("@here" if wants_everyone and "@here" in message.content else None)
            )
            await channel.send(
                content=content,
                embed=embed,
                view=view,
                allowed_mentions=discord.AllowedMentions(
                    everyone=wants_everyone,
                    roles=False,
                    users=False,
                ),
            )
            logger.info(
                "Action naturelle embed.send guild=%s actor=%s channel=%s everyone=%s title=%r chars=%s fields=%s button=%s",
                guild.id,
                actor.id,
                getattr(channel, "id", None),
                wants_everyone,
                title,
                len(text),
                len(embed.fields),
                bool(button_url),
            )
            await reply(f"Embed envoyé dans **#{getattr(channel, 'name', 'ce salon')}**.")
            return True

        if intent == "member.nickname":
            if member is None:
                await reply("Je ne trouve pas clairement le membre visé.")
                return True
            if not actor.guild_permissions.manage_nicknames:
                await reply("Vous n’avez pas la permission **Gérer les pseudos**.")
                return True
            if not me.guild_permissions.manage_nicknames:
                await reply("Il me manque la permission **Gérer les pseudos**.")
                return True
            if actor.id != guild.owner_id and actor.top_role <= member.top_role:
                await reply("Vous ne pouvez pas modifier le pseudo d’un membre au même niveau ou au-dessus de vous.")
                return True
            if me.top_role <= member.top_role:
                await reply("Mon rôle doit être au-dessus de ce membre dans la hiérarchie.")
                return True
            try:
                await member.edit(nick=str(action.slots["nickname"])[:32], reason=reason)
                await reply(f"Pseudo de **{member.display_name}** mis à jour.")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Je n’ai pas pu modifier ce pseudo.")
            return True

        if intent == "member.move_voice":
            if member is None:
                await reply("Je ne trouve pas clairement le membre visé.")
                return True
            if not actor.guild_permissions.move_members:
                await reply("Vous n’avez pas la permission **Déplacer des membres**.")
                return True
            if not me.guild_permissions.move_members:
                await reply("Il me manque la permission **Déplacer des membres**.")
                return True
            channel, ambiguous = self._resolve_native_channel(
                guild, str(action.slots.get("channel") or ""), voice=True
            )
            if ambiguous:
                await reply("Plusieurs salons vocaux correspondent. Mentionnez directement le salon.")
                return True
            if channel is None:
                await reply("Je ne trouve pas ce salon vocal.")
                return True
            if getattr(member, "voice", None) is None:
                await reply("Ce membre n’est actuellement dans aucun salon vocal.")
                return True
            try:
                await member.move_to(channel, reason=reason)
                await reply(f"**{member.display_name}** a été déplacé vers **{channel.name}**.")
            except (discord.Forbidden, discord.HTTPException):
                await reply("Je n’ai pas pu déplacer ce membre.")
            return True

        return False

    async def _grant_ticket_access_role(
        self,
        message: discord.Message,
        action: ai_actions.ParsedAction,
    ) -> bool:
        """Ajoute un rôle aux règles d'accès de tous les panels/types de tickets.

        Les règles de ping sont conservées à l'identique. Une règle spécifique à un
        type continue de surcharger son panel, mais reçoit elle aussi le rôle demandé.
        """
        guild = message.guild
        actor = message.author

        async def reply(text: str):
            await message.reply(
                text,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )

        raw_role = str(action.slots.get("role") or "").strip()
        if action.source in {"ai", "plan"} and not self._native_slot_grounded(message, raw_role):
            await reply("Je ne veux pas inventer le rôle. Mentionnez-le ou écrivez son nom dans la demande.")
            return True

        decision = await access_matrix.evaluate(
            self.bot,
            command_name="ticketsetup",
            author=actor,
            guild=guild,
        )
        if not decision.allowed:
            await reply(decision.message)
            return True

        role, ambiguous = self._resolve_native_role(guild, raw_role)
        if ambiguous:
            await reply("Plusieurs rôles portent ce nom. Mentionnez directement le rôle à autoriser.")
            return True
        if role is None or role.is_default() or role.managed:
            await reply("Je ne trouve pas clairement ce rôle, ou Discord ne permet pas de l'utiliser pour les tickets.")
            return True
        if actor.id != guild.owner_id and actor.top_role <= role and not actor.guild_permissions.administrator:
            await reply("Votre rôle le plus haut doit être au-dessus du rôle que vous voulez autoriser.")
            return True

        from . import ticket_ping_role

        panels = await self.bot.db.fetchall(
            "SELECT id FROM ticket_panels_v2 WHERE guild_id=?",
            (guild.id,),
        )
        if not panels:
            await reply("Aucun panel de tickets n’est encore configuré sur ce serveur.")
            return True

        panel_ids = {int(row["id"]) for row in panels}
        changed_panels = 0
        changed_types = 0

        for panel_id in panel_ids:
            current = await ticket_ping_role.get_ticket_role_rules(
                self.bot, guild.id, panel_id, 0
            )
            access_ids = list(current.get("access_role_ids") or [])
            if role.id not in access_ids:
                access_ids.append(role.id)
            await ticket_ping_role.set_ticket_role_rules(
                self.bot,
                guild.id,
                panel_id,
                type_id=0,
                access_role_ids=access_ids,
                ping_role_ids=current.get("ping_role_ids") or [],
            )
            changed_panels += 1

        type_rows = await self.bot.db.fetchall(
            "SELECT id,panel_id FROM ticket_types WHERE guild_id=?",
            (guild.id,),
        )
        for row in type_rows:
            panel_id = int(row["panel_id"] or 0)
            type_id = int(row["id"] or 0)
            if panel_id not in panel_ids or not type_id:
                continue
            own = await ticket_ping_role.get_ticket_role_rules(
                self.bot, guild.id, panel_id, type_id
            )
            # Sans règle spécifique, la nouvelle règle du panel est déjà héritée.
            if not own.get("configured"):
                continue
            access_ids = list(own.get("access_role_ids") or [])
            if role.id not in access_ids:
                access_ids.append(role.id)
            await ticket_ping_role.set_ticket_role_rules(
                self.bot,
                guild.id,
                panel_id,
                type_id=type_id,
                access_role_ids=access_ids,
                ping_role_ids=own.get("ping_role_ids") or [],
            )
            changed_types += 1

        await reply(
            f"Le rôle **{role.name}** a maintenant accès aux tickets de "
            f"**{changed_panels}** panel(s)"
            + (f" et **{changed_types}** règle(s) spécifique(s)." if changed_types else ".")
        )
        return True

    async def _handle_parsed_action(
        self,
        message: discord.Message,
        action: ai_actions.ParsedAction,
        prefix: str,
        *,
        confirmed: bool = False,
    ) -> bool:
        spec = action.spec
        if spec is None:
            return False

        # 01/01/2027 : SentriX demandait le nom du rôle à une personne qui n'a pas le droit d'en
        # créer. Le refus vient maintenant avant toute question.
        droit, libelle = ai_actions.DROIT_REQUIS.get(action.intent, (None, ""))
        if droit and not getattr(getattr(message.author, "guild_permissions", None), droit, False):
            self._pending_actions.pop(self._pending_key(message), None)
            await message.reply(
                ai_actions.refus(libelle),
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True

        # La confirmation vient de ai_actions.exige_confirmation(), pas d'une
        # liste d'intentions écrite ici. Avant, cette condition était
        #
        #     action.intent in {"tickets.grant_access", "category.restrict_role"}
        #
        # et ni `spec.risk` ni `spec.confirm` n'étaient lus sur ce chemin. Seul
        # le chemin multi-actions les lisait. Conséquence mesurée :
        # `moderation.purge`, pourtant classé `high`, s'exécutait sans
        # confirmation dès qu'il arrivait seul — « SentriX supprime 100
        # messages » partait directement. `security.antinuke` aussi.
        #
        # Une source unique pour les deux chemins : classer une action `high`
        # suffit maintenant à lui donner sa confirmation, sans revenir ici.
        if not confirmed and (
            ai_actions.exige_confirmation(spec) or (DEMANDE_VOCALE.get() and spec.risk != "low")
        ):
            # 25/11/2026 : « ban pp » affichait « Confirmation requise
            # (target=pp) » AVANT de chercher le membre ; le clic échouait
            # ensuite. Le membre est cherché d'abord : trouvé, la carte le
            # nomme et l'action vise sa mention ; introuvable ou ambigu, on
            # passe par le chemin normal qui le dit ou demande lequel.
            cible = str(action.slots.get("target") or "").strip()
            # Revue Codex (PR #725) : seulement pour une action qui VISE un membre.
            # Sinon (purge « de @x »), une cible introuvable faisait sauter la
            # confirmation d'une action destructrice.
            if (
                cible and not cible.startswith("__") and message.guild is not None
                and getattr(spec, "target_kind", None) == "member"
            ):
                trouve = ai_actions.resolve_member(
                    message.guild, cible, message=message,
                    bot_user_id=getattr(self.bot.user, "id", None),
                )
                if trouve.member is None:
                    # Le chemin normal refait la même recherche, sans exécuter :
                    # il cite le nom introuvable ou liste les candidats.
                    return await self._handle_parsed_action(message, action, prefix, confirmed=True)
                action = ai_actions.ParsedAction(
                    intent=action.intent, slots={**action.slots, "target": trouve.member.mention},
                    confidence=action.confidence, source=action.source,
                )
            view = _NaturalPlanConfirmView(
                self,
                message=message,
                actions=(action,),
                prefix=prefix,
                author_id=message.author.id,
            )
            sent = await message.reply(
                embed=_natural_action_card(
                    "Confirmation requise",
                    f"**Action prévue**\n{ai_actions.describe_action(action)}\n\n"
                    "Voulez-vous exécuter cette action ?",
                ),
                view=view,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.message = sent
            return True

        if action.intent == "navigation.dashboard":
            await self._send_dashboard_link(message)
            self._pending_actions.pop(self._pending_key(message), None)
            return True

        if action.intent == "desktop.open_app":
            await message.reply(
                "Aucun appareil SentriX Desktop n’est actuellement connecté. "
                "SentriX ne peut pas ouvrir une application installée sur votre ordinateur depuis Railway.",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True

        if action.intent == "config.logs.auto":
            await self._propose_log_configuration(message)
            return True

        if action.intent == "config.logs.route":
            resolution = ai_actions.resolve_text_channel(
                message.guild, str(action.slots.get("channel") or "")
            )
            if resolution.ambiguous:
                options = "\n".join(
                    f"- <#{int(ch.id)}> — #{ch.name}" for ch in resolution.ambiguous
                )
                await message.reply(
                    "J’ai trouvé plusieurs salons possibles. Lequel voulez-vous utiliser ?\n" + options,
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return True
            if resolution.channel is None:
                await message.reply(
                    "Je ne trouve pas ce salon clairement. Mentionnez directement le salon, par exemple <#123456789012345678>.",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return True
            category = str(action.slots.get("log_category") or "")
            proposal = ai_actions.LogProposal(
                category=category,
                label=ai_actions.log_category_label(category),
                channel_id=int(resolution.channel.id),
                channel_name=str(resolution.channel.name),
                score=100,
                evidence="choix explicite de l'utilisateur",
            )
            if confirmed:
                decision = await access_matrix.evaluate(
                    self.bot,
                    command_name="setup",
                    author=message.author,
                    guild=message.guild,
                )
                if not decision.allowed:
                    await message.reply(
                        decision.message,
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    return True
                ok, reason = log_service.validate_channel(
                    message.guild, proposal.channel_id, needs_file=True
                )
                if not ok:
                    await message.reply(
                        f"Je ne peux pas utiliser ce salon pour les logs : {reason}",
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    return True
                try:
                    await log_service.set_log_channel(
                        self.bot,
                        message.guild.id,
                        proposal.category,
                        proposal.channel_id,
                    )
                    from . import setup_v2_core
                    await setup_v2_core.enable_module_if_unset(
                        self.bot,
                        message.guild.id,
                        "logs",
                        actor_id=message.author.id,
                    )
                except Exception:
                    logger.exception("Configuration de logs pendant un plan impossible.")
                    await message.reply(
                        "Je n’ai pas pu appliquer cette étape de configuration des logs.",
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    return True
                await message.reply(
                    f"Logs **{proposal.label}** configurés dans <#{proposal.channel_id}>.",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return True
            view = _LogConfigConfirmView(
                self,
                source_message=message,
                author_id=message.author.id,
                proposals=(proposal,),
            )
            sent = await message.reply(
                f"Je vais envoyer les logs **{proposal.label}** dans <#{proposal.channel_id}>. "
                "Voulez-vous appliquer ce changement ?",
                view=view,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.message = sent
            return True

        if action.intent == "tickets.grant_access":
            return await self._grant_ticket_access_role(message, action)

        if action.intent == "navigation.setup":
            section = str(action.slots.get("section") or "").strip() or None
            decision = await access_matrix.evaluate(
                self.bot,
                command_name="setup",
                author=message.author,
                guild=message.guild,
            )
            if not decision.allowed:
                await self._send_readonly_setup(message, decision.reason, section=section)
                return True
            if section:
                try:
                    from . import setup_control_center
                    if section in setup_control_center.CATEGORIES:
                        view = setup_control_center.SetupView(
                            self.bot, message.guild, message.author.id
                        )
                        view.category = section
                        await view.composer()
                        await panels.envoyer(message.channel, view)
                        return True
                except Exception:
                    logger.exception("Ouverture directe d'une section Setup impossible.")
            return await self._invoke_command_line(message, f"{prefix}setup")

        member = None
        if spec.target_kind == "member":
            target_text = action.slots.get("target")
            if target_text == "__self__":
                # « donne-moi un rôle » : la personne qui écrit.
                resolution = ai_actions.MemberResolution(member=message.author)
            elif target_text == "__random__":
                # « @ un mec au hasard » : un membre humain qui voit ce salon.
                resolution = ai_actions.MemberResolution(member=self._membre_au_hasard(message))
            elif target_text == "__recent__":
                recent = self._recent_target(message)
                resolution = ai_actions.MemberResolution(
                    member=recent,
                    error=None if recent is not None else "missing",
                )
            else:
                resolution = ai_actions.resolve_member(
                    message.guild,
                    target_text,
                    message=message,
                    bot_user_id=getattr(self.bot.user, "id", None),
                )
            if resolution.ambiguous:
                names = "\n".join(
                    f"- {m.mention} — {m.display_name} (`{m.id}`)"
                    for m in resolution.ambiguous
                )
                self._remember_pending(message, action)
                await message.reply(
                    "J’ai trouvé plusieurs membres possibles. Lequel voulez-vous viser ?\n" + names,
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return True
            member = resolution.member
            if member is not None:
                self._remember_recent_target(message, member)
            # 25/11/2026 : un nom donné mais introuvable (« ban pp ») recevait
            # « Quel membre voulez-vous viser ? », comme si aucun nom n'avait été
            # donné. Le nom cherché est maintenant cité (hors marqueurs internes
            # comme « __recent__ », qui ne sont pas des noms).
            if target_text and not str(target_text).startswith("__") and member is None:
                self._remember_pending(message, action)
                await message.reply(
                    f"Je ne trouve pas de membre correspondant clairement à « {target_text} ». "
                    "Mentionnez le membre ou donnez son nom exact.",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return True
            if member is None and "target" in spec.required:
                await self._ask_for_missing_action_slot(message, action, "target")
                return True

        missing = ai_actions.missing_slots(action)
        if missing:
            await self._ask_for_missing_action_slot(message, action, missing[0], member=member)
            return True

        if action.intent.startswith(("voice.", "channel.", "category.", "role.", "message.", "member.", "embed.", "security.block_link", "server.rename")):
            handled = await self._execute_native_action(message, action, member=member)
            if handled:
                self._pending_actions.pop(self._pending_key(message), None)
                return True

        command_line = ai_actions.build_command_line(action, prefix=prefix, member=member)
        if not command_line:
            return False

        # Une suppression importante demande une confirmation explicite. Les sanctions
        # classiques (warn/mute/ban) restent directes si la demande est claire, comme les
        # commandes normales.
        if not confirmed and action.intent == "moderation.purge" and int(action.slots.get("count") or 0) >= 50:
            view = _NaturalActionConfirmView(
                self,
                message=message,
                command_line=command_line,
                author_id=message.author.id,
            )
            sent = await message.reply(
                embed=_natural_action_card(
                    "Confirmation requise",
                    f"Jusqu'à **{int(action.slots['count'])} messages** seront supprimés "
                    "dans ce salon. Continuer ?",
                ),
                view=view,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.message = sent
            return True

        self._pending_actions.pop(self._pending_key(message), None)
        return await self._invoke_command_line(message, command_line)

    async def _execute_action_plan(
        self,
        message: discord.Message,
        actions: tuple[ai_actions.ParsedAction, ...],
        prefix: str,
        *,
        status_message: discord.Message | None = None,
    ) -> None:
        """Exécute séquentiellement un plan validé, sans jamais court-circuiter les checks."""
        completed = 0
        for index, action in enumerate(actions, 1):
            try:
                handled = await self._handle_parsed_action(
                    message,
                    action,
                    prefix,
                    confirmed=True,
                )
            except Exception:
                logger.exception(
                    "Plan naturel: exception étape=%s intent=%s user=%s",
                    index,
                    action.intent,
                    message.author.id,
                )
                handled = False
            if not handled:
                await message.reply(
                    f"Plan interrompu à l’étape **{index}** : je n’ai pas pu relier "
                    f"« {action.intent} » à une action exécutable.",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                break
            completed += 1

        # Ne PAS rééditer le message interactif avec « Plan traité 1/1 ».
        # _NaturalPlanConfirmView supprime le panneau transitoire après l'action.
        # Les réponses métier (succès, refus et audits) sont conservées intactes.
        return None

    def _command_candidates(self, question: str) -> list[commands.Command]:
        """Fast prefilter of loaded commands, delegated to the dedicated router module."""
        if self._command_index is None:
            self._command_index = ai_command_router.build_command_index(self.bot)
        return ai_command_router.rank_command_candidates(
            self._command_index,
            question,
            limit=20,
        )

    @staticmethod
    def _arguments_grounded_in_question(question: str, arguments: str) -> bool:
        """Compatibility wrapper around the dedicated natural-command router."""
        return ai_command_router.arguments_grounded_in_question(question, arguments)
    async def _classify_existing_command(
        self,
        message: discord.Message,
        question: str,
        prefix: str,
    ) -> str | None:
        """Repli générique vers les commandes EXISTANTES, jamais vers du code arbitraire."""
        candidates = self._command_candidates(question)
        if not candidates:
            return None

        catalog_rows = []
        allowed: dict[str, commands.Command] = {}
        for command in candidates:
            qualified = str(command.qualified_name).strip()
            allowed[qualified.casefold()] = command
            description = str(
                getattr(command, "description", "") or getattr(command, "help", "") or ""
            ).replace("\n", " ")[:220]
            signature = str(getattr(command, "signature", "") or "").replace("\n", " ")[:180]
            catalog_rows.append(
                f"- {qualified} | paramètres: {signature or 'aucun'} | {description}"
            )

        instructions = (
            "Tu classes une demande explicite adressée à SentriX vers UNE commande Discord "
            "déjà existante. Tu n'exécutes rien et tu ne décides jamais des permissions. "
            "Retourne UNIQUEMENT du JSON: "
            '{"command": string|null, "arguments": string, "confidence": integer}. '
            "La valeur command doit être EXACTEMENT un nom de la liste ci-dessous. "
            "Si aucune commande ne correspond clairement, command=null et confidence=0. "
            "N'invente aucun ID, mention, membre, rôle, salon, durée ou raison. "
            "Les arguments doivent seulement réorganiser les informations réellement "
            "présentes dans le message, sans préfixe de commande et sans nouvelle ligne. "
            "Une commande dangereuse reste autorisée dans la classification : le backend "
            "demandera ensuite une confirmation et vérifiera les permissions.\n\n"
            "COMMANDES AUTORISÉES:\n" + "\n".join(catalog_rows)
        )
        result = await ai_service.generate(
            question,
            model_key=ai_service.MODEL_LUNA,
            reasoning_effort="none",
            instructions=instructions,
            guild_id=message.guild.id if message.guild else None,
            channel_id=getattr(message.channel, "id", None),
            user_id=message.author.id,
            command="sentrix-command-router",
            web_search=False,
            max_output_tokens=140,
        )
        if not result.ok:
            return None
        try:
            payload = json.loads(str(result.text or "").strip())
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", str(result.text or ""), re.DOTALL)
            if not match:
                return None
            try:
                payload = json.loads(match.group(0))
            except json.JSONDecodeError:
                return None
        if not isinstance(payload, dict):
            return None
        name = str(payload.get("command") or "").strip().casefold()
        if name not in allowed:
            return None
        try:
            confidence = int(payload.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0
        if confidence < 78:
            return None
        arguments = str(payload.get("arguments") or "").strip()
        if "\n" in arguments or "\r" in arguments or len(arguments) > 900:
            return None
        if not self._arguments_grounded_in_question(question, arguments):
            logger.warning(
                "Routeur naturel: paramètres non ancrés refusés command=%s user=%s",
                name,
                message.author.id,
            )
            return None

        command = allowed[name]
        # Défense en profondeur : le choix du modèle doit lui aussi être ancré.
        if not ai_command_router.command_grounded_in_question(command, question):
            logger.warning(
                "Routeur naturel : commande sans lien avec la demande refusée command=%s user=%s",
                name, message.author.id,
            )
            return None
        qualified = str(command.qualified_name).strip()
        line = f"{prefix}{qualified}" + (f" {arguments}" if arguments else "")
        return line

    def _dynamic_command_needs_confirmation(self, command_line: str, prefix: str) -> bool:
        return ai_command_router.command_needs_confirmation(command_line, prefix)
    async def _send_generated_image_natural(
        self, message: discord.Message, description: str,
    ) -> bool:
        """Répondre avec une VRAIE image jointe, jamais du SVG ni du code.

        La demande est explicitement une création visuelle, et n'est donc
        jamais soumise au routeur qui peut modifier un salon Discord.
        """
        from PIL import Image, ImageOps
        from utils.ai_image_intents import is_image_creation_request, requested_image_size

        if not is_image_creation_request(description):
            return False

        reply_kwargs = {
            "mention_author": False,
            "allowed_mentions": discord.AllowedMentions.none(),
        }

        async def reply(text: str, *, file: discord.File | None = None):
            kwargs = dict(reply_kwargs)
            if file is not None:
                kwargs["file"] = file
            try:
                return await message.reply(content=text[:1800], **kwargs)
            except discord.HTTPException:
                # Une référence Discord supprimée ne doit pas bloquer le fichier.
                kwargs.pop("mention_author", None)
                return await message.channel.send(
                    content=text[:1800], **kwargs,
                )

        guild_id = getattr(getattr(message, "guild", None), "id", None)
        channel_id = getattr(message.channel, "id", None)
        user_id = message.author.id
        max_length = 3200
        if guild_id is not None:
            settings = await ai_service.get_settings(self.bot, guild_id)
            if not settings["enabled"]:
                await reply("L'IA est désactivée sur ce serveur.")
                return True
            if not ai_service.is_channel_allowed(settings, channel_id):
                await reply("L'IA n'est pas autorisée dans ce salon.")
                return True
            roles = [role.id for role in getattr(message.author, "roles", ())]
            if not ai_service.is_role_allowed(settings, roles):
                await reply("Tu n'as pas le rôle nécessaire pour utiliser l'IA.")
                return True
            if await self._channel_blocks_ai(guild_id, channel_id):
                await reply("L'IA n'est pas autorisée dans ce salon.")
                return True
            max_length = int(settings.get("max_question_length") or 3200)

        problem = ai_service.moderate_input(description, max_length=max_length)
        if problem:
            await reply(str(problem))
            return True

        # La commande +image limite déjà à un appel par personne / 300 s.
        # Appliquer la même limite au langage naturel, sous verrou, pour ne
        # jamais facturer deux créations lors de messages simultanés.
        key = (guild_id, user_id)
        if not hasattr(self, "_natural_image_locks"):
            self._natural_image_locks = {}
            self._natural_image_recent = {}
        lock = self._natural_image_locks.setdefault(key, asyncio.Lock())
        async with lock:
            since = time.monotonic() - self._natural_image_recent.get(key, -1e10)
            if since < DELAI_IMAGE_NATURELLE:
                await reply(
                    f"Une création d'image est déjà en cours ou récente. "
                    f"Réessayez dans {int(DELAI_IMAGE_NATURELLE - since) + 1} secondes."
                )
                return True
            limite = await ai_service.limite_atteinte(self.bot, guild_id, user_id, settings, image=True)
            if limite:
                await reply(limite)
                return True

            self._natural_image_recent[key] = time.monotonic()
            try:
                async with message.channel.typing():
                    image_result = await ai_service.generate_image(
                        description[:3200], guild_id=guild_id,
                        channel_id=channel_id, user_id=user_id,
                    )
            except Exception:
                logger.exception("Création image naturelle en erreur guild=%s", guild_id)
                await reply("Je n'ai pas pu générer l'image. Réessayez plus tard.")
                return True

            if not image_result.ok:
                await reply(ai_service.error_message(image_result.error))
                return True

            try:
                dimensions = requested_image_size(description)
                with Image.open(io.BytesIO(image_result.data)) as source:
                    if dimensions:
                        visual = ImageOps.fit(
                            source.convert("RGB"), dimensions,
                            method=Image.Resampling.LANCZOS,
                        )
                    else:
                        visual = source.convert("RGB")
                    width, height = visual.size
                    encoded = None
                    for quality in (88, 78, 68, 55):
                        output = io.BytesIO()
                        visual.save(output, "JPEG", quality=quality, optimize=True)
                        if output.tell() <= 7_500_000:
                            encoded = output.getvalue()
                            break
                    if encoded is None:
                        raise ValueError("Fichier image trop lourd pour Discord")
            except (OSError, ValueError):
                logger.exception("Fichier image naturelle non exploitable guild=%s", guild_id)
                await reply("L'image a été générée, mais son fichier est illisible ou trop lourd.")
                return True

            image_file = discord.File(
                io.BytesIO(encoded), filename=f"sentrix-image-{width}x{height}.jpg",
            )
            envoye = await reply(f"Image créée · {width} × {height}", file=image_file)
            # 07/11/2026 : répondre « mieux pls » à l'image en relance une version
            # améliorée : on garde la description de chaque image envoyée.
            if envoye is not None:
                memoire = self.__dict__.setdefault("_images_generees", {})
                memoire[int(envoye.id)] = description[:3000]
                if len(memoire) > 500:
                    for ancien in list(memoire)[:250]:
                        memoire.pop(ancien, None)
            if guild_id is not None:
                try:
                    await ai_service.record_usage(
                        self.bot, guild_id, user_id, tokens_estimate=0,
                    )
                    await ai_service.record_image_usage(self.bot, guild_id, user_id)
                except Exception:
                    logger.exception("Compteur image non mis à jour guild=%s", guild_id)
            return True

    async def _invoke_natural_command(
        self,
        message: discord.Message,
        question: str,
        prefix: str,
    ) -> bool:
        # Une description de capture ou de visuel est une création d'image,
        # JAMAIS une action de permissions. Ne pas lire le mot « salon » du
        # prompt comme une demande de rendre un salon visible.
        from utils.ai_image_intents import is_image_creation_request
        if is_image_creation_request(question):
            return await self._send_generated_image_natural(message, question)

        # 1) Une réponse courte peut compléter une action commencée juste avant.
        suite = self._suite_de_role(message, question)
        if suite is not None:
            self._pending_actions.pop(self._pending_key(message), None)
            return await self._handle_parsed_action(message, suite, prefix)
        pending = self._question_citee(message) or self._take_pending(message)
        if pending is not None and ai_actions.abandonne(question):
            self._pending_actions.pop(self._pending_key(message), None)
            await message.reply("OK, j’oublie.", mention_author=False)
            return True
        if pending is not None:
            completed = ai_actions.merge_followup(pending, question)
            if completed.slots != pending.slots:
                self._remember_pending(message, completed)
                return await self._handle_parsed_action(message, completed, prefix)

        action_like = ai_actions.looks_action_request(question)
        multi_action = ai_actions.looks_multi_action(question)

        # 2) Demandes composées : le planificateur IA ne tourne QUE lorsqu'il y a
        # réellement plusieurs actions détectées.
        if multi_action:
            plan = await ai_actions.parse_action_plan(
                question,
                guild_id=message.guild.id if message.guild else None,
                channel_id=getattr(message.channel, "id", None),
                user_id=message.author.id,
            )
        else:
            plan = ()

        if plan:
            # Les plans ordinaires s'exécutent immédiatement : pas de clic artificiel.
            # Confirmation uniquement si une étape l'exige explicitement ou est à haut risque.
            # Meme source de decision que le chemin a action unique. Un plan
            # est sensible des qu'UNE de ses etapes l'est : ne pas decouper un
            # plan mixte est volontaire, on ne veut pas executer la moitie
            # d'une demande puis demander la permission pour le reste.
            sensitive = any(
                ai_actions.exige_confirmation(action.spec) for action in plan
            ) or DEMANDE_VOCALE.get()
            if not sensitive:
                await self._execute_action_plan(message, plan, prefix)
                return True

            lines = [
                f"**{index}.** {ai_actions.describe_action(action)}"
                for index, action in enumerate(plan, 1)
            ]
            view = _NaturalPlanConfirmView(
                self,
                message=message,
                actions=plan,
                prefix=prefix,
                author_id=message.author.id,
            )
            sent = await message.reply(
                "J’ai compris une demande en plusieurs étapes :\n\n"
                + "\n".join(lines)
                + "\n\nUne étape est sensible. Exécuter ce plan ?",
                view=view,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.message = sent
            return True

        # Une conversation naturelle ne doit pas être réinterprétée comme une
        # commande de configuration. Le routeur garde les demandes d'action.
        if not action_like and not multi_action:
            return False

        # 3) Routeur structuré pour les actions explicites uniquement.
        action = await ai_actions.parse_action(
            question,
            guild_id=message.guild.id if message.guild else None,
            channel_id=getattr(message.channel, "id", None),
            user_id=message.author.id,
        )
        if action is not None:
            handled = await self._handle_parsed_action(message, action, prefix)
            if handled:
                return True

        # 4) Compatibilité locale : une demande qui cite clairement une commande existante
        # peut être exécutée sans appel au modèle.
        command_line = self._natural_command_line(
            question,
            prefix,
            has_attachment=bool(message.attachments),
        )
        if command_line and not DEMANDE_VOCALE.get():
            return await self._invoke_command_line(message, command_line)

        # 5) Une conversation ordinaire part DIRECTEMENT vers la réponse IA.
        # Avant, elle pouvait subir 1 à 2 appels Luna de routage avant la vraie réponse.
        if not action_like and not multi_action:
            return False

        # 6) Couverture large : Luna choisit parmi les commandes réellement chargées.
        # Les permissions restent vérifiées par le même backend lors de bot.invoke().
        command_line = command_line or await self._classify_existing_command(message, question, prefix)
        if not command_line:
            return False
        if DEMANDE_VOCALE.get() or self._dynamic_command_needs_confirmation(command_line, prefix):
            view = _NaturalActionConfirmView(
                self,
                message=message,
                command_line=command_line,
                author_id=message.author.id,
            )
            sent = await message.reply(
                "Cette demande correspond à une action sensible ou potentiellement "
                "destructive. Voulez-vous vraiment l’exécuter ?",
                view=view,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.message = sent
            return True
        return await self._invoke_command_line(message, command_line)

    async def _description_image(self, cite) -> str | None:
        """La demande d'origine d'une image générée par SentriX, même après un
        redémarrage : mémoire, sinon le message auquel l'image répondait."""
        if not isinstance(cite, discord.Message):
            return None
        connue = self.__dict__.get("_images_generees", {}).get(int(cite.id))
        if connue:
            return connue
        if not any(str(getattr(a, "filename", "")).startswith("sentrix-image-") for a in cite.attachments):
            return None
        origine = getattr(cite, "reference", None)
        demande = getattr(origine, "resolved", None)
        if not isinstance(demande, discord.Message) and getattr(origine, "message_id", None):
            try:
                demande = await cite.channel.fetch_message(int(origine.message_id))
            except (discord.HTTPException, AttributeError, ValueError):
                demande = None
        texte = re.sub(r"<@!?\d+>", "", str(getattr(demande, "content", "") or "")).strip()
        texte = re.sub(r"^(?:sentrix|ssentrix|sentri|snetri|snentrix)\b[ ,:-]*", "", texte, flags=re.IGNORECASE)
        # Revue Codex (PR #726) : une image créée par « oui vas-y » répondait à
        # ce « oui ». La vraie demande est le prompt que SentriX avait proposé,
        # dans le message auquel ce « oui » répondait.
        from utils.ai_image_intents import est_un_oui, prompt_propose, texte_du_message

        if isinstance(demande, discord.Message) and est_un_oui(texte):
            ref = getattr(demande, "reference", None)
            proposition = getattr(ref, "resolved", None)
            if not isinstance(proposition, discord.Message) and getattr(ref, "message_id", None):
                try:
                    proposition = await cite.channel.fetch_message(int(ref.message_id))
                except (discord.HTTPException, AttributeError, ValueError):
                    proposition = None
            propose = prompt_propose(texte_du_message(proposition)) if proposition is not None else None
            if propose:
                return f"Crée une image : {propose}"[:3000]
        return texte[:3000] or "l'image précédente"

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Permet de parler au bot sans commande : le mentionner, ou commencer son message
        par "sentrix" et ses fautes courantes (ex: "snetri ouvre moi help")."""
        if message.author.bot or not message.guild:
            return
        content = message.content.strip()
        reponse_attendue = Ai._repond_a_la_question(self, message)
        image_attachments = list(message.attachments)
        pending_key = (message.guild.id, message.channel.id, message.author.id)
        pending = _PENDING_IMAGE_FOLLOWUPS.get(pending_key)
        if pending and pending[0] < time.monotonic():
            _PENDING_IMAGE_FOLLOWUPS.pop(pending_key, None)
            pending = None
        if not content and not image_attachments:
            return

        mentioned = self.bot.user is not None and self.bot.user in message.mentions
        if mentioned:
            # « @SentriX + » change le préfixe, même quand l'IA est coupée.
            from utils import mention_prefix

            if await mention_prefix.gerer(self.bot, message):
                return
        name_match = re.match(r"^(?:sentrix|ssentrix|sentri|snetri|snentrix)\b", content, re.IGNORECASE)
        name_trigger = name_match is not None
        reference = getattr(message, "reference", None)
        referenced = getattr(reference, "resolved", None)
        bot_id = getattr(self.bot.user, "id", None)
        reply_to_bot = (
            bot_id is not None
            and getattr(getattr(referenced, "author", None), "id", None) == bot_id
        )
        # 07/11/2026 : « mieux pls » en réponse à une image restait sans réponse quand
        # Discord n'envoyait pas le message cité (cache vide, redémarrage).
        id_cite = int(getattr(reference, "message_id", 0) or 0)
        demande_retouche = (
            not reply_to_bot and id_cite and referenced is None and len(content) <= 200
            and (id_cite in self.__dict__.get("_images_generees", {}) or _RETOUCHE_RE.search(content))
        )
        # Revue Codex (PR #725) : bot_experience_v5 ne traite plus les réponses à
        # SentriX sur un serveur ; c'est donc ici que se récupère le message cité
        # quand Discord ne l'a pas joint, pour une réponse texte ordinaire aussi.
        if bot_id is not None and (demande_retouche or (
            not reply_to_bot
            and referenced is None
            and id_cite
        ) or (
            image_attachments
            and not reply_to_bot
            and getattr(reference, "message_id", None)
        )):
            # Discord n'inclut pas toujours reference.resolved dans l'événement
            # Gateway (après redémarrage, sur mobile, lorsque le cache est vide).
            # Il faut récupérer LA réponse précise, sinon une capture envoyée
            # en réponse à SentriX est silencieusement ignorée.
            try:
                referenced = await message.channel.fetch_message(
                    int(reference.message_id)
                )
                reply_to_bot = (
                    getattr(getattr(referenced, "author", None), "id", None)
                    == bot_id
                )
            except (discord.HTTPException, AttributeError, ValueError):
                logger.debug(
                    "Référence Discord non récupérable pour une capture, message=%s",
                    getattr(message, "id", None),
                )
        # 06/11/2026 : répondre à une réponse de SentriX continue la conversation,
        # même avec le ping de réponse désactivé. Seulement sur ses messages texte
        # (ses réponses IA) : répondre à un panneau ou à un log ne le déclenche pas.
        from utils import reponses_ia

        reponse_a_l_ia = reply_to_bot and isinstance(referenced, discord.Message) and (
            (
                bool((referenced.content or "").strip())
                and not referenced.embeds
                and not getattr(referenced, "components", None)
            )
            # Revue Codex (PR #725) : une longue réponse de l'IA est une carte ;
            # y répondre continue aussi la conversation (utils/reponses_ia).
            or reponses_ia.est_reponse_ia(referenced)
        )
        reponse_attendue = reponse_attendue and bool(content) and not (mentioned or name_trigger or reponse_a_l_ia)
        if not mentioned and not name_trigger and not reponse_a_l_ia and not reponse_attendue and not (
            image_attachments and (pending or reply_to_bot)
        ):
            return

        prefix = self.bot.prefix_cache.get(message.guild.id, config.DEFAULT_PREFIX) if hasattr(self.bot, "prefix_cache") else config.DEFAULT_PREFIX
        if content.startswith(prefix):
            return

        settings = await ai_service.get_settings(self.bot, message.guild.id)
        if not settings["enabled"] or not ai_service.is_channel_allowed(settings, message.channel.id):
            return
        if await self._channel_blocks_ai(message.guild.id, message.channel.id):
            return

        from utils import ai_conversation

        question = content
        if mentioned:
            question = ai_conversation.sans_mention_du_bot(question, bot_id)
        elif name_trigger:
            question = content[name_match.end():].lstrip(" ,:-").strip()
        # Une image postée en réponse à une capture déjà visible est aussi
        # une image volontairement présentée à SentriX. On ne récupère JAMAIS
        # les images des autres messages du salon sans demande explicite.
        attachments = image_attachments
        if not attachments and reference is not None:
            cible = getattr(reference, "resolved", None)
            if isinstance(cible, discord.Message):
                attachments = list(cible.attachments)
        if not question:
            question = pending[1] if attachments and pending else (
                "Décris cette image." if attachments else "Salut, comment tu vas ?"
            )
        if attachments and pending:
            _PENDING_IMAGE_FOLLOWUPS.pop(pending_key, None)
        elif not attachments and any(
            phrase in question.casefold()
            for phrase in ("cette image", "mon image", "la photo", "cette photo",
                           "capture d'écran", "cette capture", "l'image",
                           "examine", "examiner", "analyse", "analyser",
                           "regarde", "décris", "decris", "screenshot")
        ):
            _PENDING_IMAGE_FOLLOWUPS[pending_key] = (time.monotonic() + 300, question)
            if len(_PENDING_IMAGE_FOLLOWUPS) > 4096:
                now = time.monotonic()
                for key, value in list(_PENDING_IMAGE_FOLLOWUPS.items()):
                    if value[0] < now:
                        _PENDING_IMAGE_FOLLOWUPS.pop(key, None)

        try:
            # Une création visuelle avec OU sans pièce jointe doit passer par
            # le moteur d'image, même si sa description contient « salon »,
            # « fermer », « visible », « permissions » et autres mots d'action.
            from utils.ai_image_intents import is_image_creation_request
            image_precedente = await Ai._description_image(self, referenced) if reply_to_bot else None
            if image_precedente and not is_image_creation_request(question):
                # Réponse à une image de SentriX (« mieux », « plus réaliste ») :
                # nouvelle version de la même image, avec la demande en plus.
                await self._send_generated_image_natural(
                    message, f"{image_precedente}\nNouvelle version demandée : {question}",
                )
                return
            if is_image_creation_request(question):
                await self._send_generated_image_natural(message, question)
                return
            # 25/11/2026 : SentriX propose un prompt d'image et on lui répond
            # « oui vas-y fais » : l'image est générée avec CE prompt.
            if reply_to_bot and isinstance(referenced, discord.Message):
                from utils.ai_image_intents import est_un_oui, prompt_propose, texte_du_message

                propose = prompt_propose(texte_du_message(referenced))
                if propose and est_un_oui(question):
                    await self._send_generated_image_natural(message, f"Crée une image : {propose}")
                    return
            # Une image à comprendre n'est PAS une commande naturelle.
            if not attachments and await self._invoke_natural_command(message, question, prefix):
                return
            if reponse_attendue:
                return  # ce n'était pas une réponse : SentriX ne s'invite pas dans la discussion
        except Exception:
            # Une action naturelle ne doit JAMAIS disparaître silencieusement : le détail
            # reste dans les logs, mais l'utilisateur reçoit immédiatement une réponse.
            logger.exception(
                "Action naturelle SentriX en erreur guild=%s user=%s",
                message.guild.id,
                message.author.id,
            )
            try:
                await message.reply(
                    "Je n’ai pas pu exécuter cette action à cause d’une erreur interne. "
                    "L’erreur a été journalisée.",
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                pass
            return

        # Les couches V57, fast-home et fallback changent la signature de
        # send_sentrix_reply : ne JAMAIS leur passer de nouveaux paramètres.
        # L'image validée circule uniquement dans le contexte de cette tâche.
        images = await _images_from_discord_attachments(attachments)
        question = ai_conversation.mentions_en_pseudos(question, message)
        token = _PASSIVE_IMAGE_CONTEXT.set(tuple(images))
        jeton_salon = ai_conversation.CONTEXTE_SALON.set("")
        try:
            async with message.channel.typing():
                ai_conversation.CONTEXTE_SALON.set(
                    await ai_conversation.transcription_recente(message, bot_id)
                )
                await self.send_sentrix_reply(
                    message.channel, message.author, question,
                    reply_to=message,
                )
        finally:
            ai_conversation.CONTEXTE_SALON.reset(jeton_salon)
            _PASSIVE_IMAGE_CONTEXT.reset(token)

    @commands.hybrid_command(name="ask", description="Poser une question à l'IA.")
    @app_commands.describe(question="Votre question pour l'IA")
    async def ask(self, ctx: commands.Context, *, question: str):
        if ctx.interaction:
            await ctx.defer()
        guild_id = ctx.guild.id if ctx.guild else None
        history = self.histories.get(ctx.author.id, [])
        async with ctx.typing():
            answer = await self.ask_ai(question, history, guild_id=guild_id, channel_id=ctx.channel.id,
                                        user_id=ctx.author.id, command="ask")
        if ai_service.is_error_code(answer):
            return await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title=ai_service.error_title(answer), description=ai_service.error_message(answer), kind='danger')))
        history.append({"role": "user", "content": question})
        history.append({"role": "assistant", "content": answer})
        self.histories[ctx.author.id] = history[-10:]
        e = await self._embed(guild_id, title="Réponse de l'IA", description=answer[:4000])
        e.set_footer(text=f"Demandé par {ctx.author}")
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.hybrid_command(name="chat-reset", description="Réinitialiser votre historique de conversation avec l'IA.", with_app_command=False)
    async def chat_reset(self, ctx: commands.Context):
        self.histories.pop(ctx.author.id, None)
        await panels.envoyer(ctx, panels.depuis_embed(await self._embed(ctx.guild.id if ctx.guild else None, title='Historique réinitialisé', description='🧹 Votre historique de conversation a été réinitialisé.', kind='success')))

    @commands.hybrid_command(name="summarize", description="Résumer un texte avec l'IA.")
    @app_commands.describe(texte="Le texte à résumer")
    async def summarize(self, ctx: commands.Context, *, texte: str):
        guild_id = ctx.guild.id if ctx.guild else None
        if ctx.interaction:
            await ctx.defer()
        async with ctx.typing():
            answer = await self.ask_ai(f"Résume ce texte en 3-4 phrases maximum :\n\n{texte}",
                                        guild_id=guild_id, channel_id=ctx.channel.id, user_id=ctx.author.id, command="summarize")
        if ai_service.is_error_code(answer):
            return await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title=ai_service.error_title(answer), description=ai_service.error_message(answer), kind='danger')))
        await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title='Résumé', description=answer[:4000])))

    @commands.hybrid_command(name="image-prompt", description="Générer une idée détaillée de prompt d'image avec l'IA.", with_app_command=False)
    @app_commands.describe(sujet="Le sujet de l'image souhaitée")
    async def image_prompt(self, ctx: commands.Context, *, sujet: str):
        guild_id = ctx.guild.id if ctx.guild else None
        if ctx.interaction:
            await ctx.defer()
        async with ctx.typing():
            answer = await self.ask_ai(f"Génère un prompt détaillé et créatif en anglais pour un générateur d'images IA, sur ce sujet : {sujet}",
                                        guild_id=guild_id, channel_id=ctx.channel.id, user_id=ctx.author.id, command="image-prompt")
        if ai_service.is_error_code(answer):
            return await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title=ai_service.error_title(answer), description=ai_service.error_message(answer), kind='danger')))
        await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title='Prompt généré', description=answer[:4000])))

    @staticmethod
    def _prepare_4k_discord_jpeg(data: bytes, max_bytes: int = 7_500_000) -> bytes:
        """Garantir un JPEG 3840 × 2160 assez léger pour être envoyé sur Discord."""
        from PIL import Image

        with Image.open(io.BytesIO(data)) as source:
            image = source.convert("RGB")
            if image.size != (3840, 2160):
                image = image.resize((3840, 2160), Image.Resampling.LANCZOS)
            for quality in (88, 80, 72, 64, 56, 48):
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=quality, optimize=True)
                encoded = output.getvalue()
                if len(encoded) <= max_bytes:
                    return encoded
        raise ValueError("L'image 4K reste trop lourde pour Discord.")

    @commands.hybrid_command(
        name="image",
        aliases=["img", "imagine"],
        description="Générer une vraie image 4K à partir d'une description.",
        with_app_command=False,
    )
    @commands.cooldown(1, 300, commands.BucketType.user)
    async def generate_image_command(self, ctx: commands.Context, *, description: str):
        guild_id = ctx.guild.id if ctx.guild else None
        channel_id = ctx.channel.id

        if guild_id:
            settings = await ai_service.get_settings(self.bot, guild_id)
            if not settings["enabled"]:
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("L'IA est désactivée sur ce serveur.")))
            if not ai_service.is_channel_allowed(settings, channel_id):
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("L'IA n'est pas autorisée dans ce salon.")))
            problem = ai_service.moderate_input(description, max_length=settings["max_question_length"])
            if problem:
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error(problem)))
            limite = await ai_service.limite_atteinte(self.bot, guild_id, ctx.author.id, settings, image=True)
            if limite:
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error(limite)))

        thinking_message = None
        if ctx.interaction:
            await ctx.defer()
        else:
            thinking_message = await panels.envoyer(ctx, panels.depuis_embed(embeds.info("Génération rapide de l'image 4K en cours…")))

        async with ctx.typing():
            result = await ai_service.generate_image(
                description,
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=ctx.author.id,
            )

        if thinking_message:
            try:
                await thinking_message.delete()
            except discord.HTTPException:
                pass

        if not result.ok:
            return await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title=ai_service.error_title(result.error), description=ai_service.error_message(result.error), kind='danger')))

        try:
            image_bytes = self._prepare_4k_discord_jpeg(result.data)
        except (OSError, ValueError):
            logger.error("Impossible de préparer l'image 4K pour Discord\n%s", traceback.format_exc())
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("L'image a été générée mais son fichier est trop lourd pour Discord.")))

        if guild_id:
            await ai_service.record_usage(self.bot, guild_id, ctx.author.id, tokens_estimate=0)
            await ai_service.record_image_usage(self.bot, guild_id, ctx.author.id)

        filename = "sentrix-image-4k.jpg"
        file = discord.File(io.BytesIO(image_bytes), filename=filename)
        e = await self._embed(
            guild_id,
            title="Image 4K générée",
            description=f"**Demande :** {description[:1000]}",
        )
        e.add_field(name="Résolution", value="3840 × 2160", inline=True)
        e.add_field(name="Modèle", value=result.model or config.OPENAI_IMAGE_MODEL, inline=True)
        e.set_image(url=f"attachment://{filename}")
        await panels.envoyer(ctx, panels.depuis_embed(e), file=file)

    @commands.hybrid_command(name="rewrite", description="Demander à l'IA de reformuler un texte.", with_app_command=False)
    @app_commands.describe(texte="Le texte à reformuler")
    async def rewrite(self, ctx: commands.Context, *, texte: str):
        guild_id = ctx.guild.id if ctx.guild else None
        if ctx.interaction:
            await ctx.defer()
        async with ctx.typing():
            answer = await self.ask_ai(f"Reformule ce texte de façon plus claire, en gardant le sens original :\n\n{texte}",
                                        guild_id=guild_id, channel_id=ctx.channel.id, user_id=ctx.author.id, command="rewrite")
        if ai_service.is_error_code(answer):
            return await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title=ai_service.error_title(answer), description=ai_service.error_message(answer), kind='danger')))
        await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title='Reformulation', description=answer[:4000])))

    @commands.hybrid_command(name="fact-check", description="Demander à l'IA de vérifier une affirmation (à titre indicatif).", with_app_command=False)
    @app_commands.describe(affirmation="L'affirmation à vérifier")
    async def fact_check(self, ctx: commands.Context, *, affirmation: str):
        guild_id = ctx.guild.id if ctx.guild else None
        if ctx.interaction:
            await ctx.defer()
        async with ctx.typing():
            answer = await self.ask_ai(
                f"Évalue la véracité probable de cette affirmation, avec prudence et nuance, en précisant que ce n'est pas une vérification garantie : {affirmation}",
                guild_id=guild_id, channel_id=ctx.channel.id, user_id=ctx.author.id, command="fact-check",
            )
        if ai_service.is_error_code(answer):
            return await panels.envoyer(ctx, panels.depuis_embed(await self._embed(guild_id, title=ai_service.error_title(answer), description=ai_service.error_message(answer), kind='danger')))
        e = await self._embed(guild_id, title="Vérification (indicative)", description=answer[:4000])
        e.set_footer(text="⚠️ Réponse générée par IA, à vérifier par vous-même.")
        await panels.envoyer(ctx, panels.depuis_embed(e))

    # ---------------------------------------------------------------- NOUVEAU MOTEUR : +ai / +chat / outils

    def _check_cooldown(self, guild_id: int, user_id: int, cooldown_seconds: int) -> float | None:
        key = (guild_id, user_id)
        now = time.monotonic()
        last = self._last_used.get(key)
        if last is not None and now - last < cooldown_seconds:
            return cooldown_seconds - (now - last)
        self._last_used[key] = now
        return None

    def _check_minute_limit(self, guild_id: int, user_id: int, per_minute_limit: int) -> bool:
        key = (guild_id, user_id)
        now = time.monotonic()
        bucket = self._minute_bucket.setdefault(key, [])
        bucket[:] = [t for t in bucket if now - t < 60]
        if len(bucket) >= per_minute_limit:
            return True
        bucket.append(now)
        return False

    async def _prepare_and_generate(self, *, guild_id, channel_id, user_id, author_name,
                                     question, forced_advanced: bool = False, suffix: str = "",
                                     command: str = "ai", force_web_search: bool = False,
                                     image_urls: list[str] | None = None,
                                     on_delta=None) -> dict:
        """Pipeline complet partagé par +ai, +chat, +improve, +correct, +ai-translate, +code et
        les boutons de régénération : réglages serveur, modération, cooldown/limites, mémoire,
        sélection du modèle, appel réel, puis mise à jour mémoire + compteurs d'usage.
        Retourne {"ok": bool, "text": str, "model_key": str} ou {"ok": False, "error": str}."""
        settings = await ai_service.get_settings(self.bot, guild_id) if guild_id else dict(ai_service.DEFAULT_AI_SETTINGS)

        if guild_id and not settings["enabled"]:
            return {"ok": False, "error": "🤖 L'IA est désactivée sur ce serveur (voir `+aisetup`)."}

        mod_error = ai_service.moderate_input(question, max_length=settings["max_question_length"])
        if mod_error:
            return {"ok": False, "error": mod_error}

        wait = self._check_cooldown(guild_id or 0, user_id, settings["cooldown_seconds"])
        if wait:
            return {"ok": False, "error": f"⏳ Attends encore {wait:.0f}s avant une nouvelle demande."}

        if self._check_minute_limit(guild_id or 0, user_id, settings["per_minute_limit"]):
            return {"ok": False, "error": "⏳ Trop de demandes en une minute — patiente un peu."}

        previous_response_id = None
        if guild_id:
            # Ces lectures ne dependent pas les unes des autres. Sur PostgreSQL distant,
            # les attendre en serie ajoutait plusieurs allers-retours avant meme que la
            # requete OpenAI commence.
            if settings["memory_enabled"]:
                used_today, memory, instructions = await asyncio.gather(
                    ai_service.get_daily_usage(self.bot, guild_id, user_id),
                    ai_service.get_conversation_history(
                        self.bot, guild_id, channel_id, user_id, settings["memory_minutes"]
                    ),
                    self._build_system_instructions(user_id, author_name, guild_id),
                )
                _, previous_response_id = memory
            else:
                used_today, instructions = await asyncio.gather(
                    ai_service.get_daily_usage(self.bot, guild_id, user_id),
                    self._build_system_instructions(user_id, author_name, guild_id),
                )
            limite = await ai_service.limite_quotidienne(self.bot, guild_id, user_id, settings)
            if used_today >= limite:
                return {"ok": False, "error": (
                    f"📅 Vous avez atteint votre limite d'IA sur ce serveur ({limite} demandes par jour). "
                    f"Réessayez <t:{ai_service.prochaine_remise_a_zero()}:R>."
                )}
            if await ai_service.get_global_usage(self.bot, user_id) >= ai_service.LIMITE_GLOBALE_PAR_JOUR:
                return {"ok": False, "error": (
                    f"📅 Tu as atteint ta limite d'IA du jour ({ai_service.LIMITE_GLOBALE_PAR_JOUR} demandes, "
                    f"tous serveurs). Réessaie <t:{ai_service.prochaine_remise_a_zero()}:R>."
                )}
        else:
            instructions = await self._build_system_instructions(user_id, author_name, guild_id)

        model_key = ai_service.pick_model(question, forced_advanced=forced_advanced)
        if settings["default_model"] == ai_service.MODEL_LUNA and not forced_advanced:
            model_key = ai_service.MODEL_LUNA
        elif settings["default_model"] == ai_service.MODEL_SOL:
            model_key = ai_service.MODEL_SOL
        reasoning_effort = ai_service.pick_reasoning_effort(model_key, settings["reasoning_effort"])

        prompt = question + suffix
        # V5 est le véritable moteur en production pour « SentriX analyse
        # cette image » et les conversations par réponse Discord. La version
        # précédente perdait les images AVANT de contacter OpenAI : ce n'était
        # donc pas un problème de modèle ni de prompt.
        image_urls = list(image_urls or ())[:3]
        if image_urls:
            model_input = [{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    *(
                        {"type": "input_image", "image_url": url, "detail": "high"}
                        for url in image_urls
                    ),
                ],
            }]
            instructions += (
                "\nLes images fournies dans cette demande sont réellement "
                "jointes. Analyse uniquement ce qui est visible ; ne demande "
                "pas de renvoyer une image déjà présente. Si un détail est "
                "illisible, précise simplement qu'il est illisible."
            )
        else:
            model_input = prompt
        result = await ai_service.generate(
            model_input, model_key=model_key, reasoning_effort=reasoning_effort,
            previous_response_id=previous_response_id, instructions=instructions,
            guild_id=guild_id, channel_id=channel_id, user_id=user_id, command=command,
            web_search=force_web_search or ai_service.needs_web_search(question),
            on_delta=on_delta,
        )

        if not result.ok:
            return {"ok": False, "error": ai_service.error_message(result.error)}

        if guild_id:
            tokens = ai_service.estimate_tokens(prompt) + ai_service.estimate_tokens(result.text)
            async def persist_conversation():
                if not settings["memory_enabled"]:
                    return
                await ai_service.append_conversation(self.bot, guild_id, channel_id, user_id, "user", question)
                await ai_service.append_conversation(self.bot, guild_id, channel_id, user_id, "assistant", result.text, response_id=result.response_id)

            # Le compteur et la conversation sont independants. On conserve strictement
            # l'ordre user -> assistant dans la conversation, mais on ne bloque plus ce
            # groupe derriere l'ecriture du compteur.
            await asyncio.gather(
                ai_service.record_usage(
                    self.bot, guild_id, user_id, tokens_estimate=tokens
                ),
                persist_conversation(),
            )

        return {"ok": True, "text": result.text, "model_key": result.model_key or model_key}

    async def _handle_ai_command(self, ctx: commands.Context, question: str, *, forced_advanced: bool = False, force_web_search: bool = False):
        guild_id = ctx.guild.id if ctx.guild else None
        channel_id = ctx.channel.id

        if guild_id:
            settings = await ai_service.get_settings(self.bot, guild_id)
            if not ai_service.is_channel_allowed(settings, channel_id):
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("L'IA n'est pas autorisée dans ce salon sur ce serveur.")))
            if await self._channel_blocks_ai(guild_id, channel_id):
                if ctx.interaction:
                    return await ctx.send(
                        "Ce salon est réservé aux médias ou aux messages bloqués.",
                        ephemeral=True,
                    )
                return
            role_ids = [r.id for r in getattr(ctx.author, "roles", [])]
            if not ai_service.is_role_allowed(settings, role_ids):
                return await panels.envoyer(ctx, panels.depuis_embed(embeds.error("Vous n'avez pas le rôle nécessaire pour utiliser l'IA sur ce serveur.")))

        # Indicateur de chargement immédiat (jamais "L'application ne répond plus") :
        # message "SentriX réfléchit…" + ctx.typing() côté préfixe, defer() côté slash.
        thinking_msg = None
        if ctx.interaction:
            await ctx.defer()
        else:
            # Message d'attente en TEXTE, pas en panneau : la reponse de l'IA
            # est du texte brut et sera livree en editant ce meme message.
            # Discord refuse un content sur un message Components V2, donc un
            # panneau ici rendait la livraison impossible.
            thinking_msg = await ctx.send('🤖 SentriX réfléchit…')

        async def update_progress():
            """Un seul statut, édité avec parcimonie pendant les réponses longues."""
            milestones = (
                (20, "🧠 SentriX analyse la demande…"),
                (55, "⏳ Le raisonnement prend un peu plus de temps, je continue…"),
                (105, "🔄 Je termine la réponse…"),
            )
            elapsed = 0
            for delay, text in milestones:
                await asyncio.sleep(delay - elapsed)
                elapsed = delay
                try:
                    if thinking_msg is not None:
                        await thinking_msg.edit(content=text)
                    elif ctx.interaction:
                        await ctx.interaction.edit_original_response(content=text)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    return

        progress_task = asyncio.create_task(update_progress())

        ctx_command = getattr(ctx, "command", None)
        command_name = ctx_command.qualified_name if ctx_command else "ai"
        try:
            async with ctx.typing():
                result = await self._prepare_and_generate(
                    guild_id=guild_id, channel_id=channel_id, user_id=ctx.author.id,
                    author_name=str(ctx.author), question=question, forced_advanced=forced_advanced,
                    command=command_name, force_web_search=force_web_search,
                )
        finally:
            progress_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await progress_task

        if not result["ok"]:
            await _remplacer_attente(ctx, thinking_msg)
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error(result["error"])))

        await self._deliver_answer(ctx, question, result, thinking_msg)

    async def _deliver_answer(self, ctx, question: str, result: dict, thinking_msg):
        answer = result["text"] or "…"
        model_key = result["model_key"]

        if ai_service.needs_file_fallback(answer):
            buf = io.BytesIO(answer.encode("utf-8"))
            file = discord.File(buf, filename="reponse-sentrix-ai.md")
            note = embeds.brand("🤖 SentriX AI", f"Réponse trop longue pour un message Discord — voir le fichier joint.\n**Modèle :** {ai_service.MODEL_LABELS.get(model_key, model_key)}")
            await _remplacer_attente(ctx, thinking_msg)
            panneau = panels.depuis_embed(note)
            await ctx.send(view=panneau, files=[*panneau.fichiers(), file])
            return

        if len(answer) <= 1000:
            embed = self._build_ai_embed(question, answer, model_key, ctx.author)
            await _remplacer_attente(ctx, thinking_msg)
            await panels.envoyer(ctx, panels.depuis_embed(embed))
            return

        chunks = ai_service.split_for_discord(answer, limit=1900)
        # Réponse en texte libre : pas de bannière sur CES messages. Une notification
        # envoyée après (mission, niveau) garde la sienne.
        with panels.reponse_en_texte_libre():
            if thinking_msg:
                await thinking_msg.edit(content=chunks[0])
                remaining = chunks[1:]
            else:
                await ctx.send(chunks[0])
                remaining = chunks[1:]
            for extra in remaining:
                await ctx.channel.send(extra)

    # ---------- +ai / /ai — groupe avec de vraies sous-commandes ----------
    #
    # Avant : +ai était une commande à plat, et "reset"/"memory"/"model"/"help"
    # n'étaient PAS des sous-commandes Discord mais une comparaison de chaîne sur le
    # texte tapé — "/ai enable" ou "/ai disable" envoyaient donc littéralement le mot
    # "enable"/"disable" comme question à l'IA au lieu d'activer quoi que ce soit
    # (aucune sous-commande de ce nom n'a jamais existé). `fallback="ask"` est le
    # mécanisme officiel discord.py pour un groupe dont le callback reste aussi
    # invocable directement en préfixe (+ai <question> continue de fonctionner tel
    # quel) : côté slash, Discord affiche ce même paramètre sous /ai ask.
    @commands.hybrid_group(
        name="ai",
        description="Poser une question à l'IA de SentriX (avec mémoire de conversation).",
        fallback="ask",
        invoke_without_command=True,
    )
    @app_commands.describe(question="Votre question à l'IA")
    async def ai_command(self, ctx: commands.Context, *, question: str):
        await self._handle_ai_command(ctx, question)

    @ai_command.command(name="search", description="Poser une question à l'IA en forçant une vraie recherche web.")
    @app_commands.describe(question="Votre question (recherche web toujours forcée, pas seulement si détectée)")
    async def ai_search_command(self, ctx: commands.Context, *, question: str):
        await self._handle_ai_command(ctx, question, force_web_search=True)

    @ai_command.command(name="enable", description="Activer l'IA sur ce serveur.")
    @checks.is_owner_or_admin_for("ai")
    async def ai_enable_command(self, ctx: commands.Context):
        await self._ai_toggle(ctx, True)

    @ai_command.command(name="disable", description="Désactiver l'IA sur ce serveur.")
    @checks.is_owner_or_admin_for("ai")
    async def ai_disable_command(self, ctx: commands.Context):
        await self._ai_toggle(ctx, False)

    async def _ai_toggle(self, ctx: commands.Context, enabled: bool):
        if not ctx.guild:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Cette commande doit être utilisée sur un serveur.')))
        await ai_service.update_setting(self.bot, ctx.guild.id, "enabled", int(enabled))
        label = "activée" if enabled else "désactivée"
        # Un seul point de passage : enable et disable y arrivent tous les deux.
        await journaliser(self.bot, ctx, "config_update", "🤖 IA " + label, {
            "⚙️ Nouvel état": "activée" if enabled else "désactivée",
        })
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f"🤖 L'IA est maintenant **{label}** sur ce serveur.")))

    @ai_command.command(name="reset", description="Réinitialiser votre conversation avec l'IA dans ce salon.")
    async def ai_reset_command(self, ctx: commands.Context):
        await self._ai_reset(ctx)

    @ai_command.command(name="memory", description="Voir si une conversation est active dans ce salon.")
    async def ai_memory_command(self, ctx: commands.Context):
        await self._ai_memory(ctx)

    @ai_command.command(name="model", description="Voir le modèle IA utilisé par défaut sur ce serveur.")
    async def ai_model_command(self, ctx: commands.Context):
        await self._ai_model(ctx)

    async def _ai_reset(self, ctx: commands.Context):
        guild_id = ctx.guild.id if ctx.guild else None
        if not guild_id:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Cette commande doit être utilisée sur un serveur.')))
        await ai_service.reset_conversation(self.bot, guild_id, ctx.channel.id, ctx.author.id)
        self.histories.pop(ctx.author.id, None)
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success("🧹 Votre conversation avec l'IA a été réinitialisée dans ce salon.")))

    async def _ai_memory(self, ctx: commands.Context):
        guild_id = ctx.guild.id if ctx.guild else None
        if not guild_id:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Cette commande doit être utilisée sur un serveur.')))
        settings = await ai_service.get_settings(self.bot, guild_id)
        if not settings["memory_enabled"]:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info('🧠 La mémoire de conversation est **désactivée** sur ce serveur.')))
        active = await ai_service.has_active_memory(self.bot, guild_id, ctx.channel.id, ctx.author.id, settings["memory_minutes"])
        if active:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f"🧠 Vous avez une conversation active dans ce salon (elle expire après {settings['memory_minutes']} min d'inactivité). Son contenu reste privé.")))
        await panels.envoyer(ctx, panels.depuis_embed(embeds.info("🧠 Aucune conversation active dans ce salon pour l'instant.")))

    async def _ai_model(self, ctx: commands.Context):
        guild_id = ctx.guild.id if ctx.guild else None
        settings = await ai_service.get_settings(self.bot, guild_id) if guild_id else dict(ai_service.DEFAULT_AI_SETTINGS)
        label = ai_service.MODEL_LABELS.get(settings["default_model"], settings["default_model"])
        await panels.envoyer(ctx, panels.depuis_embed(embeds.info(f'🤖 Modèle par défaut sur ce serveur : **{label}**.\nLes demandes complexes (code, analyse détaillée, longs textes...) basculent automatiquement sur **GPT-5.6 Sol**, sans surcoût sur les questions simples.')))

    async def _ai_help(self, ctx: commands.Context):
        prefix = str(getattr(ctx, "clean_prefix", None) or config.DEFAULT_PREFIX)
        lines: list[str] = []

        def add(command_name: str, usage: str, description: str) -> None:
            if self.bot.get_command(command_name) is not None:
                lines.append(f"**`{prefix}{usage}`** — {description}")

        add("ai", "ai <question>", "poser une question à l'IA")
        add("ai search", "ai search <question>", "faire une recherche web")
        add("ai reset", "ai reset", "réinitialiser la conversation")
        add("ai memory", "ai memory", "voir l'état de la mémoire")
        add("ai model", "ai model", "voir le modèle utilisé")
        add("ai enable", "ai enable", "activer l'IA (admin)")
        add("ai disable", "ai disable", "désactiver l'IA (admin)")
        add("improve", "improve <texte>", "améliorer un texte")
        add("correct", "correct <texte>", "corriger un texte")
        add("ai-translate", "ai-translate <langue> <texte>", "traduire avec l'IA")
        add("code", "code <demande>", "générer du code")
        add("summarize", "summarize <texte>", "résumer")
        add("explain", "explain <texte>", "expliquer")
        add("rewrite", "rewrite <texte>", "réécrire")
        add("fact-check", "fact-check <texte>", "vérifier une affirmation")
        add("image", "image <description>", "générer une image")

        lines.append("**SentriX <demande>** — parler naturellement au bot")
        lines.append(f"Pour le catalogue complet et à jour : **`{prefix}help`**")

        e = embeds.brand(
            "Aide — Intelligence artificielle SentriX",
            "\n".join(lines),
        )
        await panels.envoyer(ctx, panels.depuis_embed(e))

    @commands.hybrid_command(name="chat", description="Discuter avec l'IA de SentriX (avec mémoire de conversation).", with_app_command=False)
    @app_commands.describe(message='Votre message')
    async def chat_command(self, ctx: commands.Context, *, message: str):
        await self._handle_ai_command(ctx, message)

    @commands.hybrid_command(name="improve", description="Demander à l'IA d'améliorer un texte.", with_app_command=False)
    @app_commands.describe(texte="Le texte à améliorer")
    async def improve_command(self, ctx: commands.Context, *, texte: str):
        await self._handle_ai_command(ctx, f"Améliore ce texte, rends-le plus clair et plus percutant, en gardant le sens original — retourne directement la version améliorée :\n\n{texte}")

    @commands.hybrid_command(name="correct", description="Demander à l'IA de corriger un texte.", with_app_command=False)
    @app_commands.describe(texte="Le texte à corriger")
    async def correct_command(self, ctx: commands.Context, *, texte: str):
        await self._handle_ai_command(ctx, f"Corrige l'orthographe et la grammaire de ce texte, retourne directement la version corrigée sans rien ajouter d'autre :\n\n{texte}")

    # NOTE : le nom "translate" est déjà pris par une commande existante dans cogs/utility.py
    # (traduction via deep-translator, présente AVANT cette refonte — jamais supprimée, voir
    # règle "ne jamais supprimer une commande existante"). Utiliser le même nom ici ferait
    # planter le chargement de tout ce module au démarrage (CommandRegistrationError) : c'est
    # exactement ce qui s'est produit en production, d'où le renommage en "ai-translate".
    @commands.hybrid_command(name="ai-translate", description="Demander à l'IA de traduire un texte.", with_app_command=False)
    @app_commands.describe(langue="La langue cible (ex: anglais, espagnol...)", texte="Le texte à traduire")
    async def translate_command(self, ctx: commands.Context, langue: str, *, texte: str):
        await self._handle_ai_command(ctx, f"Traduis ce texte en {langue}, retourne uniquement la traduction, sans rien ajouter d'autre :\n\n{texte}")

    @commands.hybrid_command(name="code", description="Demander à l'IA d'écrire du code.", with_app_command=False)
    @app_commands.describe(demande="Ce que le code doit faire")
    async def code_command(self, ctx: commands.Context, *, demande: str):
        await self._handle_ai_command(ctx, f"Écris du code complet, propre et sécurisé pour cette demande : {demande}", forced_advanced=True)

    # ---------------------------------------------------------------- +aisetup (admin)

    @commands.hybrid_command(name="aisetup", description="Configurer l'intelligence artificielle du bot pour ce serveur.", with_app_command=False)
    @checks.is_owner_or_admin_for("ai")
    async def aisetup(self, ctx: commands.Context):
        if not ctx.guild:
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Cette commande doit être utilisée sur un serveur.')))
        settings = await ai_service.get_settings(self.bot, ctx.guild.id)
        view = AiSetupView(self, ctx.guild.id, ctx.author.id, settings)
        await panels.envoyer(ctx, panels.avec_composants(panels.depuis_embed(view.build_embed()), view))

    async def _ai_connection_diagnostic(
        self, guild_id: int | None, channel_id: int | None,
        role_ids: list[int] | None = None,
    ) -> dict:
        """Diagnostic sans effet de bord : teste le modèle réellement utilisé.

        +aidiag doit rester accessible même si l'IA est coupée afin qu'un
        administrateur puisse identifier la cause. Il ne réactive rien.
        """
        settings = (
            await ai_service.get_settings(self.bot, guild_id)
            if guild_id is not None else dict(ai_service.DEFAULT_AI_SETTINGS)
        )
        configured_model_key = settings.get("default_model") or ai_service.MODEL_TERRA
        if configured_model_key not in ai_service.MODEL_IDS:
            configured_model_key = ai_service.MODEL_TERRA
        # /sentrix et les mentions utilisent pick_model(prompt), pas le champ
        # default_model de +aisetup. Pour une demande simple, ce sera Luna.
        # Tester réellement cette route évite un faux OK sur Terra.
        model_key = ai_service.pick_model("Bonjour")
        effort = ai_service.pick_reasoning_effort(model_key, "medium")
        result = await ai_service.test_connection(
            model_key=model_key, reasoning_effort=effort,
        )
        configured_result = None
        configured_effort = settings.get("reasoning_effort") or "medium"
        if configured_effort not in ai_service.VALID_REASONING_EFFORTS:
            configured_effort = "medium"
        if configured_model_key != model_key:
            configured_result = await ai_service.test_connection(
                model_key=configured_model_key, reasoning_effort=configured_effort,
            )
        channels = settings.get("allowed_channel_ids") or []
        return {
            "enabled": bool(settings.get("enabled", False)),
            "channel_allowed": not channels or channel_id is None or channel_id in channels,
            "role_restrictions": bool(settings.get("allowed_role_ids")),
            "role_allowed": ai_service.is_role_allowed(settings, role_ids or []),
            "model_key": model_key,
            "model_id": ai_service.MODEL_IDS[model_key],
            "reasoning_effort": effort,
            "configured_model_id": ai_service.MODEL_IDS[configured_model_key],
            "configured_test": configured_result,
            "test": result,
        }

    @commands.hybrid_command(
        name="aidiag",
        description="Diagnostic technique de la connexion à l'IA (admin uniquement).",
        with_app_command=False,
    )
    @checks.is_owner_or_admin_for("ai")
    async def aidiag(self, ctx: commands.Context):
        """Fait un vrai appel de test à OpenAI et rapporte le résultat SANS JAMAIS afficher
        la clé — seulement : présence de la clé, latence, et le type d'erreur éventuel
        (ex: AuthenticationError = clé invalide, APIConnectionError = réseau bloqué côté
        hébergeur, RateLimitError/PermissionDeniedError = crédit épuisé, NotFoundError =
        modèle introuvable). Sert à diagnostiquer "l'IA ne répond pas" sans avoir besoin des
        logs Railway."""
        if ctx.interaction:
            await ctx.defer()
        msg = None
        if not ctx.interaction:
            msg = await panels.envoyer(ctx, panels.depuis_embed(embeds.info("🔧 Test de connexion à l'IA en cours…")))
        try:
            async with ctx.typing():
                info = await self._ai_connection_diagnostic(
                    ctx.guild.id if ctx.guild else None,
                    ctx.channel.id if ctx.channel else None,
                    [role.id for role in getattr(ctx.author, "roles", [])],
                )
        except Exception:
            logger.exception("Diagnostic IA : lecture des paramètres du serveur impossible")
            e = embeds.error(
                "Le diagnostic ne peut pas lire la configuration IA du serveur. "
                "Vérifiez les logs et l'état de la base de données ; aucune option n'a été modifiée."
            )
        else:
            result = info["test"]
            state = (
                "**Module IA :** activé"
                if info["enabled"] else "**Module IA :** désactivé — activez-le volontairement dans +aisetup"
            )
            channel_note = (
                "**Salon courant :** autorisé"
                if info["channel_allowed"] else
                "**Salon courant :** non autorisé dans la configuration IA"
            )
            role_note = (
                "**Rôles :** restrictions spécifiques configurées"
                if info["role_restrictions"] else "**Rôles :** aucune restriction IA supplémentaire"
            )
            member_role_note = (
                "**Rôle du membre :** autorisé"
                if info["role_allowed"] else
                "**Rôle du membre :** non autorisé dans la configuration IA"
            )
            details = (
                f"{state}\n{channel_note}\n{role_note}\n{member_role_note}\n"
                f"**Conversation simple :** `{info['model_id']}` "
                f"({ai_service.MODEL_LABELS.get(info['model_key'], 'IA')})\n"
                f"**Raisonnement conversation :** `{info['reasoning_effort']}`\n"
                f"**Modèle du serveur :** `{info['configured_model_id']}`\n"
            )
            other = info["configured_test"]
            if other is not None:
                details += (
                    f"**Test du modèle serveur :** {'OK' if other['ok'] else 'ÉCHEC'}"
                    + (f" (`{other['error_type']}`)" if not other['ok'] else "")
                    + "\n"
                )
            if not result["has_key"]:
                e = embeds.error(details + "Aucune clé OpenAI disponible sur Railway.")
            elif result["ok"]:
                e = embeds.success(
                    details + f"**Connexion OpenAI :** OK ({result['latency_ms']} ms)\n"
                    "**Si l'IA ne répond toujours pas :** vérifiez l'activation, "
                    "le salon autorisé et les rôles ci-dessus."
                )
            else:
                hints = {
                    "AuthenticationError": "Clé OpenAI invalide ou révoquée.",
                    "PermissionDeniedError": "Ce modèle est interdit pour ce compte OpenAI.",
                    "RateLimitError": "Limite de débit ou quota/crédit OpenAI atteint.",
                    "NotFoundError": "Modèle introuvable — vérifiez le modèle choisi dans +aisetup et Railway.",
                    "APIConnectionError": "Impossible de joindre OpenAI depuis Railway.",
                    "APITimeoutError": "Connexion à OpenAI trop lente.",
                    "BadRequestError": "Paramètres du modèle ou raisonnement refusés par l'API.",
                }
                e = embeds.error(
                    details + f"**Connexion OpenAI :** échec ({result['latency_ms']} ms)\n"
                    f"**Erreur :** `{result['error_type']}`\n"
                    f"**Cause probable :** {hints.get(result['error_type'], 'Consultez les logs techniques.')}"
                )

        if msg:
            await panels.editer(msg, panels.depuis_embed(e))
        else:
            await panels.envoyer(ctx, panels.depuis_embed(e))


# La couche de performance V5 réaffecte parfois _prepare_and_generate sur
# l'instance à une fonction fast_prepare qui n'accepte PAS image_urls.
# Cette référence est conservée avant toute installation de runtime ;
# elle conserve les contrôles (quota, modération, historique) et le vrai
# payload multimodal de la Responses API pour les captures Discord.
CANONICAL_PREPARE_FOR_VISION = Ai._prepare_and_generate


async def setup(bot: commands.Bot):
    try:
        await bot.db.execute(ai_service.SCHEMA_QUOTAS_PAR_ROLE)
    except Exception:  # noqa: BLE001 — sans table, la limite du serveur s'applique
        logger.warning("Table des quotas IA par rôle non créée.", exc_info=True)
    await bot.add_cog(Ai(bot))

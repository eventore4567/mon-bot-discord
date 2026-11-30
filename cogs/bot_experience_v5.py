"""Bot Core V5 — améliorations Discord natives, sans dépendance au dashboard.

Cette couche améliore uniquement l'expérience du bot dans Discord :
- /sentrix et les messages naturels utilisent le pipeline IA moderne (mémoire persistante,
  quotas, cooldowns, restrictions de salon/rôle et journal d'usage) ;
- les réponses IA ne peuvent pas déclencher de mentions @everyone/@roles accidentelles ;
- une réponse à un message du bot continue naturellement la conversation sans répéter son nom ;
- les messages privés deviennent de vraies conversations avec le bot ;
- les utilisateurs blacklistés ne peuvent plus contourner la blacklist via le listener IA ;
- un simple appel du nom/une mention du bot répond localement sans consommer l'API ;
- les fautes dans les commandes préfixées reçoivent des suggestions utiles.

Aucune commande slash n'est ajoutée et aucun fichier du dashboard n'est modifié.
"""
from __future__ import annotations

import difflib
import inspect
import logging
import re
import time
import types
from typing import Any

import discord
from discord.ext import commands

import config
from database.db import PRIMARY_CREATOR_ID
from utils import ai_service, embeds
from utils import sentrix_panels as panels
from utils.instance_identity import brand_label, wake_words

logger = logging.getLogger("bot.experience-v5")

# Commandes membres volontairement proposées lors d'une faute de frappe. On n'expose pas
# les commandes sensibles dans les suggestions automatiques ; leurs permissions restent de
# toute façon protégées par les checks centraux du bot.
_PUBLIC_HINT_COMMANDS = {
    "help", "ping", "avatar", "info", "userinfo", "channelinfo", "membercount",
    "emoji-list", "poll", "remind", "reminder-list", "reminder-cancel", "translate",
    "weather", "suggest", "report-bug", "afk", "roll", "choose", "sentrix", "ai",
    "summarize", "image", "explain", "rewrite", "fact-check", "improve", "correct",
    "ai-translate", "balance", "economy", "daily", "weekly", "work", "rob", "pay",
    "economyleaderboard", "shop", "buy", "inventory", "sell", "gamble", "deposit",
    "withdraw", "banque", "stats", "level", "leaderboard-levels", "profile", "set-bio",
    "rep", "reputation", "repleaderboard", "voice-time", "ticket", "giveaway-list",
    "event-join", "event-list", "tournament-join", "tournament-list", "invites",
    "invite-leaderboard", "invited-by", "bot-status", "server-growth", "command-stats",
    "changelog", "feedback", "botinfo", "rps", "guess-number", "trivia", "tictactoe",
    "hangman", "math-quiz", "blackjack", "slots", "coinflip", "dice", "luckyroll",
    "highlow", "memory", "reaction", "scramble", "wordgame", "emojiquiz", "colorquiz",
    "fasttype", "duel", "connect4", "numberduel", "reactionduel", "quizduel",
    "triviastart", "wordrace", "reactionevent", "guessrace", "mathrace", "lastmessage",
    "emoji-race", "adventure", "dungeon", "mining", "fishing", "treasure", "hunt",
    "explore", "bomb", "target", "archery", "ghost", "sequence", "lava", "rocket", "safe", "dragon", "zombie", "ice", "potion", "race", "detective", "crown", "collec", "gamehistory", "gameprofile", "gamestats", "gametop", "dailygames",
    "join", "leave", "play", "pause", "resume", "skip", "stop", "queue",
    "nowplaying", "volume", "loop", "shuffle", "remove-from-queue", "clear-queue",
    "playlist-save", "playlist-load", "drop",
}


def _prefix_for(bot: commands.Bot, message: discord.Message) -> str:
    if message.guild is not None and hasattr(bot, "prefix_cache"):
        return str(bot.prefix_cache.get(message.guild.id, config.DEFAULT_PREFIX))
    return str(config.DEFAULT_PREFIX)


def _explicit_trigger_pattern() -> re.Pattern[str]:
    words = list(wake_words())
    # Le listener historique du cog IA comprend encore ces variantes SentriX. On les garde
    # ici pour détecter qu'un autre listener va déjà prendre le message et éviter un doublon.
    words.extend(("SentriX", "SSentriX", "Sentri", "Snetri", "SnentriX"))
    unique: list[str] = []
    seen: set[str] = set()
    for word in sorted(words, key=len, reverse=True):
        key = word.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(re.escape(word).replace(r"\ ", r"\s+"))
    return re.compile(rf"^(?:{'|'.join(unique)})\b", re.IGNORECASE)


def _is_bare_trigger(bot: commands.Bot, message: discord.Message | None) -> bool:
    """Vrai si le message contient seulement la mention/le nom du bot et rien d'autre."""
    if message is None:
        return False
    content = (message.content or "").strip()
    if not content:
        return False
    user = bot.user
    if user is not None:
        stripped = re.sub(rf"<@!?{user.id}>", "", content).strip(" \t,;:!?.-")
        if stripped == "" and re.search(rf"<@!?{user.id}>", content):
            return True
    match = _explicit_trigger_pattern().match(content)
    if match and not content[match.end():].strip(" \t,;:!?.-"):
        return True
    return False


async def _is_blacklisted(bot: commands.Bot, user_id: int) -> bool:
    if int(user_id) == int(PRIMARY_CREATOR_ID) or int(user_id) in set(getattr(config, "OWNER_IDS", [])):
        return False
    try:
        if await bot.db.is_bot_creator(int(user_id)):
            return False
    except Exception:
        # Le cache reste un filet de sécurité même si SQLite est momentanément occupée.
        pass
    cache = getattr(bot, "blacklist_cache", {})
    return int(user_id) in cache


async def _safe_reply_target(message: discord.Message) -> discord.Message | None:
    reference = message.reference
    if reference is None or not reference.message_id:
        return None
    resolved = reference.resolved
    if isinstance(resolved, discord.Message):
        return resolved
    try:
        return await message.channel.fetch_message(reference.message_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException, AttributeError):
        return None


async def _ai_access_error(ai_cog: Any, author: discord.abc.User, guild_id: int | None, channel_id: int | None) -> str | None:
    if guild_id is None:
        return None
    settings = await ai_service.get_settings(ai_cog.bot, guild_id)
    if not settings["enabled"]:
        return "L'IA est désactivée sur ce serveur."
    if channel_id is not None and not ai_service.is_channel_allowed(settings, channel_id):
        return "L'IA n'est pas autorisée dans ce salon."
    role_ids = [role.id for role in getattr(author, "roles", [])]
    if not ai_service.is_role_allowed(settings, role_ids):
        return "Tu n'as pas le rôle nécessaire pour utiliser l'IA dans ce serveur."
    return None


#: 20/11/2026, demande explicite : on ne discute pas avec SentriX en privé.
#: Le silence serait déroutant (on croit le bot en panne), donc une ligne, puis
#: rien d'autre : aucun appel au modèle, aucun coût, aucune mémoire à tenir.
REFUS_MESSAGE_PRIVE = (
    "Je ne discute qu'en serveur. Retrouve-moi dans un salon où SentriX est présent 👍"
)


def _est_en_prive(destination, reply_to=None) -> bool:
    """Vrai si la conversation n'a aucun serveur derrière elle."""
    for source in (destination, getattr(destination, "channel", None), reply_to):
        if getattr(source, "guild", None) is not None:
            return False
    return True


def _accepte_on_delta(fonction) -> bool:
    """Vrai si cette implémentation de _prepare_and_generate sait streamer.

    Cinq modules remplacent _prepare_and_generate, avec des signatures qui ont
    divergé : community_v34.fast_prepare ne prenait déjà pas `image_urls`, et
    l'appeler avec faisait planter tout le listener sans aucune réponse. On ne
    passe donc `on_delta` qu'à une implémentation qui le déclare — sinon la
    réponse part sans aperçu, ce qui est exactement l'ancien comportement.
    """
    try:
        parametres = inspect.signature(fonction).parameters
    except (TypeError, ValueError):
        return False
    if "on_delta" in parametres:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parametres.values())


def _install_ai_pipeline_upgrade(bot: commands.Bot) -> None:
    ai_cog = bot.get_cog("Ai")
    if ai_cog is None or getattr(ai_cog, "_sentrix_experience_v5_pipeline", False):
        return

    async def upgraded_send_sentrix_reply(
        self,
        destination,
        author,
        question: str,
        *,
        reply_to: discord.Message | None = None,
    ):
        replied_once = False

        async def _send(**kwargs):
            envoye = await _send_brut(**kwargs)
            # Retenu comme réponse de l'IA (utils/reponses_ia) : répondre à une
            # carte de l'IA relance la conversation dans Ai.on_message.
            from utils import reponses_ia

            reponses_ia.noter(envoye)
            return envoye

        async def _send_brut(**kwargs):
            nonlocal replied_once
            # Une seule reponse Discord native liee au message, SANS notification.
            # La reference Discord reste visible, mais aucun utilisateur/role n'est ping.
            if reply_to is not None and not replied_once:
                replied_once = True
                no_ping = discord.AllowedMentions.none()
                try:
                    from .reply_reference_fix import send_native_ai_reply
                    return await send_native_ai_reply(
                        reply_to, **kwargs, mention_author=False, allowed_mentions=no_ping,
                    )
                except discord.HTTPException as exc:
                    # Ne plus supprimer la reference en silence : elle expliquait
                    # les reponses sans citation observes sur Discord.
                    logger.warning(
                        "Reponse native Discord impossible guild=%s channel=%s message=%s code=%s status=%s",
                        getattr(getattr(reply_to, "guild", None), "id", None),
                        getattr(getattr(reply_to, "channel", None), "id", None),
                        getattr(reply_to, "id", None),
                        getattr(exc, "code", None),
                        getattr(exc, "status", None),
                    )
                    # Si Discord refuse la reference, envoyer le texte SANS ping.
                    fallback = dict(kwargs)
                    fallback["allowed_mentions"] = discord.AllowedMentions.none()
                    return await destination.send(**fallback)

            return await destination.send(
                **kwargs, allowed_mentions=discord.AllowedMentions.none(),
            )

        if _est_en_prive(destination, reply_to):
            # Tous les chemins IA passent ici (mention, réponse, /sentrix, secours
            # de ai_api_hotfix). Un seul garde suffit donc à fermer le privé —
            # sauf pour qui a demandé « mp moi » (utils/mp_ouvertes, 24 h).
            from utils import mp_ouvertes

            serveur_prive = await mp_ouvertes.serveur(self.bot, getattr(author, "id", 0))
            if serveur_prive is None:
                return await _send(content=REFUS_MESSAGE_PRIVE)
        else:
            serveur_prive = None

        if await _is_blacklisted(self.bot, author.id):
            return await _send(embed=embeds.error("Vous n'êtes pas autorisé à utiliser ce bot."))

        # V5 est le DERNIER remplacement du moteur conversationnel. Ne pas
        # laisser une demande « recréer une capture Discord » devenir une
        # réponse textuelle gigantesque en SVG ou une action sur #général.
        from utils.ai_image_intents import is_image_creation_request
        if reply_to is not None and is_image_creation_request(question):
            return await self._send_generated_image_natural(reply_to, question)

        guild = getattr(destination, "guild", None)
        if guild is None:
            guild = getattr(getattr(destination, "channel", None), "guild", None)
        guild_id = getattr(guild, "id", None)
        channel = getattr(destination, "channel", destination)
        channel_id = getattr(channel, "id", None)
        acces_auteur, acces_salon = author, channel_id
        if guild_id is None and serveur_prive is not None:
            # Conversation ouverte par « mp moi » : elle compte pour le serveur où
            # elle a été demandée (limite quotidienne, usage, réglages, rôles).
            # Le salon privé n'est soumis à aucune liste de salons du serveur.
            guild_id = serveur_prive
            serveur_obj = self.bot.get_guild(serveur_prive)
            membre = serveur_obj.get_member(author.id) if serveur_obj is not None else None
            acces_auteur, acces_salon = (membre or author), None

        access_error = await _ai_access_error(self, acces_auteur, guild_id, acces_salon)
        if access_error:
            return await _send(embed=embeds.error(access_error))

        # Le bot Core V5 remplace send_sentrix_reply() APRÈS les correctifs
        # du Cog IA. Historiquement ce wrapper abandonnait les pièces jointes,
        # et gpt-5.6-luna recevait une demande texte seule (log: ai-reply).
        from .ai import _PASSIVE_IMAGE_CONTEXT, _images_from_discord_attachments, _textes_from_discord_attachments
        image_urls = list(_PASSIVE_IMAGE_CONTEXT.get())
        attachments = list(getattr(reply_to, "attachments", ()) or ())
        if not image_urls and attachments:
            image_urls = await _images_from_discord_attachments(attachments)
        # 30/11/2026 : « message.txt » (message long de Discord) est lu comme du texte.
        textes = await _textes_from_discord_attachments(attachments) if attachments else ""
        if textes:
            question = f"{question}\n\n{textes}".strip()
        if attachments and not image_urls and not textes:
            return await _send(
                content="Je n'ai pas pu lire ce fichier. Envoie une image (PNG, JPG, WebP, GIF, 12 Mo max) "
                        "ou un fichier texte (.txt, .md, code…, 512 Ko max)."
            )
        if image_urls:
            logger.info(
                "Vision V5 : %s image(s) validée(s) dans la demande %s.",
                len(image_urls), getattr(reply_to, "id", None),
            )

        # Revue Codex #745 : « @SentriX » + message.txt n'est pas une mention nue.
        if _is_bare_trigger(self.bot, reply_to) and not image_urls and not textes:
            # Réponse UNIQUE à une mention nue : ce pipeline est la seule
            # autorité pour ce cas. Elle porte désormais le contenu utile
            # (préfixe, commandes réellement chargées, langue du serveur) qui
            # vivait dans un second listener — lequel produisait un deuxième
            # message par-dessus celui-ci.
            try:
                from . import language_runtime

                titre, texte = await language_runtime.texte_accueil_mention(self.bot, guild)
                return await _send(embed=embeds.neutral(titre, texte))
            except Exception:
                logger.debug("Accueil de mention localisé indisponible.", exc_info=True)
            return await _send(content="Je suis là. Dites-moi simplement ce que vous voulez faire.")

        # 17/11/2026 : « sentrix ia trop lente ». Le streaming livré plus tôt
        # vivait dans Ai.send_sentrix_reply — que CE pipeline remplace, donc il
        # n'a jamais tourné en production (logs : « Reponse OpenAI terminee en
        # 1482ms », jamais « Flux IA »). L'aperçu se branche ici, sur le chemin
        # réellement emprunté par une mention ou une réponse à SentriX.
        from .ai import AffichageProgressif
        apercu = AffichageProgressif(_send)

        command_name = "ai-dm" if guild_id is None else ("ai-reply" if reply_to is not None else "sentrix")
        prepare_kwargs = {
            "guild_id": guild_id,
            "channel_id": channel_id or 0,
            "user_id": author.id,
            "author_name": getattr(author, "display_name", None) or str(author),
            "question": (question or "").strip() or (
                "Décris cette image." if image_urls else "Salut"
            ),
            "command": command_name,
        }
        if image_urls:
            # Certains runtimes remplacent _prepare_and_generate sur l'instance
            # par fast_prepare(...), qui n'accepte pas image_urls et faisait
            # planter tout le listener sans réponse (capture du 01/11 11:48).
            # L'appel multimodal passe par la version complète, capturée au
            # chargement du Cog avant ces optimisations incompatibles.
            from .ai import CANONICAL_PREPARE_FOR_VISION
            result = await CANONICAL_PREPARE_FOR_VISION(
                self, **prepare_kwargs, image_urls=image_urls,
            )
        else:
            if _accepte_on_delta(self._prepare_and_generate):
                prepare_kwargs["on_delta"] = apercu.afficher
            result = await self._prepare_and_generate(**prepare_kwargs)
        if not result["ok"]:
            await apercu.abandonner()
            return await _send(embed=embeds.error(result["error"]))

        content = (result["text"] or "…").strip()
        # 10/11/2026 : une réponse longue ou structurée part dans une belle carte ;
        # une réponse courte reste du texte (c'est une conversation).
        from utils import ai_presentation

        if ai_presentation.doit_etre_en_carte(content):
            # Une carte ne peut pas remplacer un message texte : on retire l'aperçu.
            await apercu.abandonner()
            # Revue Codex du 17/11/2026 : l'aperçu avait consommé l'unique
            # réponse native (replied_once), et le supprimer laissait le drapeau
            # posé — chaque carte partait alors sans citation du message
            # d'origine, un lien que l'ancien chemin conservait. On rend son
            # tour à la première carte.
            replied_once = False
            # Une carte refusée par Discord part en texte, sans renvoyer les cartes
            # déjà envoyées (pas de doublon).
            for partie, vue in ai_presentation.cartes_et_textes(content):
                try:
                    await _send(view=vue)
                except discord.HTTPException:
                    logger.warning("Carte de réponse IA refusée par Discord : envoi en texte.", exc_info=True)
                    for chunk in ai_service.split_for_discord(partie):
                        await _send(content=chunk)
            return
        morceaux = ai_service.split_for_discord(content)
        if morceaux and await apercu.terminer(morceaux[0]):
            # L'aperçu portait déjà le début : il devient le message final.
            morceaux = morceaux[1:]
        for chunk in morceaux:
            await _send(content=chunk)

    ai_cog.send_sentrix_reply = types.MethodType(upgraded_send_sentrix_reply, ai_cog)
    # L'ancien historique author_id-only n'est plus utilisé par /sentrix naturel. On le
    # vide ici pour éviter qu'une conversation précédemment mélangée reste en mémoire RAM.
    try:
        ai_cog.histories.clear()
    except Exception:
        logger.warning("Étape non critique ignorée dans _send", exc_info=True)
    ai_cog._sentrix_experience_v5_pipeline = True
    logger.info("Bot Core V5 : pipeline IA naturel modernisé pour %s.", brand_label())


def _install_reply_and_dm_conversations(bot: commands.Bot) -> None:
    if getattr(bot, "_sentrix_experience_v5_conversations", False):
        return

    explicit_pattern = _explicit_trigger_pattern()

    async def natural_continuation(message: discord.Message):
        if message.author.bot:
            return
        content = (message.content or "").strip()
        if not content:
            return
        if await _is_blacklisted(bot, message.author.id):
            return

        prefix = _prefix_for(bot, message)
        if content.startswith(prefix):
            return

        # En message privé, le bot devient conversationnel par défaut. Une vraie commande
        # préfixée reste gérée par le moteur commands.Bot et n'est jamais doublée ici.
        if message.guild is None:
            # Les vraies commandes préfixées continuent de fonctionner en privé ;
            # seule la CONVERSATION libre est fermée.
            try:
                ctx = await bot.get_context(message)
                if ctx.valid:
                    return
            except Exception:
                logger.warning("Étape non critique ignorée dans natural_continuation", exc_info=True)
            # 22/11/2026 : la personne qui a demandé « mp moi » dans un serveur peut
            # discuter ici pendant 24 h (utils/mp_ouvertes). Le privé reste fermé
            # pour tous les autres.
            from utils import mp_ouvertes

            if await mp_ouvertes.est_ouverte(bot, message.author.id):
                ai_cog = bot.get_cog("Ai")
                if ai_cog is not None:
                    try:
                        async with message.channel.typing():
                            await ai_cog.send_sentrix_reply(
                                message.channel, message.author, content, reply_to=message,
                            )
                    except Exception:
                        logger.exception("Conversation privée ouverte : réponse impossible.")
                    return
            # Revue Codex (PR #728) : un MP pris en charge par le modmail (salon
            # choisi dans /setup) n'est pas refusé — le membre parle au staff.
            support = bot.get_cog("EnterpriseSuite")
            if support is not None:
                try:
                    if await support._mutual_modmail_guilds(message.author.id):
                        return
                except Exception:
                    logger.debug("Modmail : vérification impossible.", exc_info=True)
            try:
                await message.channel.send(REFUS_MESSAGE_PRIVE)
            except discord.HTTPException:
                logger.debug("Refus de conversation privée non remis.", exc_info=True)
            return

        # 25/11/2026 : sur un serveur, cogs/ai.py (Ai.on_message) traite déjà les
        # réponses à SentriX (reply_to_bot), avec ses garde-fous (salon bloqué,
        # IA coupée). Ce second traitement relançait la même analyse ; quand elle
        # ne redonnait rien, il demandait au modèle une réponse libre : le « ok »
        # qui suivait chaque sanction lancée par l'IA. Il s'arrête ici.
        return

        # Les mentions et mots de réveil sont déjà pris en charge par les listeners
        # historiques SentriX/Odboug. Ici on ne traite QUE la continuation par réponse.
        if bot.user is not None and bot.user in message.mentions:
            return
        if explicit_pattern.match(content):
            return
        if message.reference is None:
            return

        referenced = await _safe_reply_target(message)
        if referenced is None or bot.user is None or referenced.author.id != bot.user.id:
            return

        ai_cog = bot.get_cog("Ai")
        if ai_cog is None:
            return

        # Une phrase naturelle de type « ouvre help » continue de profiter du moteur
        # d'actions existant au lieu d'être envoyée inutilement au modèle.
        invoke_natural = getattr(ai_cog, "_invoke_natural_command", None)
        if callable(invoke_natural):
            try:
                if await invoke_natural(message, content, prefix):
                    return
            except Exception:
                logger.exception("Bot Core V5 : invocation naturelle depuis une réponse impossible.")

        try:
            async with message.channel.typing():
                await ai_cog.send_sentrix_reply(message.channel, message.author, content, reply_to=message)
        except Exception:
            logger.exception("Bot Core V5 : continuation de conversation impossible.")

    bot.add_listener(natural_continuation, "on_message")
    bot._sentrix_experience_v5_conversations = True
    logger.info("Bot Core V5 : réponses conversationnelles et DM activés.")


def _install_unknown_command_hints(bot: commands.Bot) -> None:
    if getattr(bot, "_sentrix_experience_v5_command_hints", False):
        return

    cooldowns: dict[tuple[int, int], float] = {}

    async def command_hint(ctx: commands.Context, error: commands.CommandError):
        original = getattr(error, "original", error)
        if not isinstance(original, commands.CommandNotFound):
            return

        requested = (getattr(ctx, "invoked_with", None) or "").strip().casefold()
        if not requested:
            return

        guild_id = ctx.guild.id if ctx.guild else 0
        key = (guild_id, ctx.author.id)
        current = time.monotonic()
        if current - cooldowns.get(key, 0.0) < 2.5:
            return
        cooldowns[key] = current

        prefix = getattr(ctx, "clean_prefix", None) or config.DEFAULT_PREFIX
        custom_names: list[str] = []
        if ctx.guild is not None:
            try:
                # Si la commande existe dans Platform V4, son propre listener va répondre :
                # on ne doit surtout pas afficher simultanément « commande inconnue ».
                exact = await bot.db.fetchone(
                    "SELECT 1 FROM platform_custom_commands WHERE guild_id=? AND name=? AND enabled=1",
                    (ctx.guild.id, requested),
                )
                if exact:
                    return
                rows = await bot.db.fetchall(
                    "SELECT name FROM platform_custom_commands WHERE guild_id=? AND enabled=1 ORDER BY name LIMIT 100",
                    (ctx.guild.id,),
                )
                custom_names = [str(row["name"]).casefold() for row in rows]
            except Exception:
                custom_names = []

        candidates = {
            name for name in _PUBLIC_HINT_COMMANDS
            if bot.get_command(name) is not None
        }
        candidates.update(custom_names)
        matches = difflib.get_close_matches(requested, sorted(candidates), n=3, cutoff=0.48)

        if matches:
            suggestions = " • ".join(f"`{prefix}{name}`" for name in matches)
            text = (
                f"Commande `{prefix}{requested}` inconnue.\n"
                f"Tu voulais peut-être : {suggestions}\n"
                f"Sinon, ouvre `{prefix}help`."
            )
        else:
            text = f"Commande `{prefix}{requested}` inconnue. Utilise `{prefix}help` pour voir les commandes disponibles."
        try:
            await panels.envoyer(
                ctx,
                panels.depuis_embed(embeds.warning(text)),
                delete_after=5,
            )
        except discord.HTTPException:
            pass

    bot.add_listener(command_hint, "on_command_error")
    bot._sentrix_experience_v5_command_hints = True
    logger.info("Bot Core V5 : suggestions de commandes inconnues activées.")


def install(bot: commands.Bot) -> None:
    """Installation idempotente ; appelée après chaque extension chargée.

    Le patch IA est retenté tant que le cog Ai n'est pas encore chargé, tandis que les
    listeners globaux ne sont enregistrés qu'une fois.
    """
    _install_unknown_command_hints(bot)
    _install_reply_and_dm_conversations(bot)
    _install_ai_pipeline_upgrade(bot)

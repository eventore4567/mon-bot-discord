"""Transport Discord officiel et unique de SentriX.

Règles finales :
- toutes les réponses de commandes + et / utilisent le design SentriX officiel ;
- les anciennes réponses texte sont converties en cartes ;
- les réponses longues sont paginées sur plusieurs messages sans troncature ;
- les embeds historiques sont normalisés au dernier moment ;
- les pings explicitement autorisés restent intacts ;
- seule la conversation directe ``sentrix`` reste en texte Discord normal.
"""
from __future__ import annotations

import contextvars
import logging
import re
import time
from typing import Any

import discord
from discord.ext import commands

from . import permission_guard, language_runtime
from utils import embeds as sentrix_embeds
from utils import sentrix_panels as panels

logger = logging.getLogger("bot.final-interaction-policy")

_COMMAND_ROOT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "sentrix_command_root", default=""
)
_COMMAND_CONTEXT: contextvars.ContextVar[commands.Context | None] = contextvars.ContextVar(
    "sentrix_command_context", default=None
)
_PLAIN_WEBHOOK_TOKENS: dict[str, float] = {}
_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_IMAGE_URL_RE = re.compile(
    r"^https?://\S+\.(?:png|jpe?g|gif|webp)(?:\?\S*)?$", re.IGNORECASE
)
_MENTION_RE = re.compile(r"<@!?\d{15,22}>|<@&\d{15,22}>|@everyone|@here", re.IGNORECASE)
_CARD_TEXT_LIMIT = 3400
_SECONDARY_DROP_KEYS = {
    "view", "file", "files", "stickers", "poll", "nonce", "reference",
    "mention_author", "delete_after",
}


def _unwrap(callable_obj):
    seen: set[int] = set()
    current = callable_obj
    while hasattr(current, "_sentrix_original") and id(current) not in seen:
        seen.add(id(current))
        current = getattr(current, "_sentrix_original")
    return current


def _root_name(command: Any) -> str:
    if command is None:
        return ""
    root = getattr(command, "root_parent", None) or command
    value = (
        getattr(root, "name", "")
        or getattr(command, "qualified_name", "")
        or getattr(command, "name", "")
        or ""
    )
    return str(value).split()[0].casefold()


def _root_from_interaction(interaction: discord.Interaction | None) -> str:
    if interaction is None:
        return ""
    command = getattr(interaction, "command", None)
    if command is not None:
        return _root_name(command)
    data = getattr(interaction, "data", None)
    if isinstance(data, dict):
        return str(data.get("name") or "").casefold()
    return ""


# Racines dont les réponses restent en texte Discord normal. Historique : « sentrix »
# l'était, puis production_embed_log_repair forçait TOUT en carte, puis la vérification
# V96 se ré-exemptait — trois couches pour une seule règle, désormais écrite ici.
PLAIN_ROOTS = frozenset({"verification", "clear"})


def _plain_root(root: str) -> bool:
    # panels.texte_court signale un envoi volontairement en texte brut (confirmations
    # courtes de modération, petites erreurs) : il ne doit pas être promu en carte.
    if panels.TEXTE_BRUT.get():
        return True
    return str(root or "").casefold() in PLAIN_ROOTS


def _remember_plain_interaction(interaction: discord.Interaction | None) -> None:
    if interaction is None or not _plain_root(_root_from_interaction(interaction)):
        return
    token = str(getattr(interaction, "token", "") or "")
    if not token:
        return
    now = time.monotonic()
    _PLAIN_WEBHOOK_TOKENS[token] = now
    if len(_PLAIN_WEBHOOK_TOKENS) > 512:
        cutoff = now - 1800
        for key, stamp in list(_PLAIN_WEBHOOK_TOKENS.items()):
            if stamp < cutoff:
                _PLAIN_WEBHOOK_TOKENS.pop(key, None)


_DRAWN_DIVIDER_RE = re.compile(
    r"(?m)^[ \t]*(?:[-━─═—–_=•·┄┈┉┅┇]{6,})[ \t]*(?:\n|$)"
)


def _strip_drawn_dividers(value: Any) -> str:
    """Dernier filet de sécurité : aucune vieille barre décorative dans une commande."""
    text = str(value or "").replace("\r", "")
    text = _DRAWN_DIVIDER_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _clean_embed(
    embed: discord.Embed | None,
    *,
    root: str = "",
    bot: Any = None,
) -> discord.Embed | None:
    # 10/11/2026 : une bannière seule (image sans texte) reste une bannière : sans
    # titre « Information » ni footer, elle formait une carte vide au-dessus du panneau.
    from utils.command_style_v2 import est_bandeau_image

    if est_bandeau_image(embed):
        return embed
    result = sentrix_embeds.style_existing(embed, root=root, bot=bot)
    if not isinstance(result, discord.Embed):
        return result

    if result.description is not None:
        result.description = _strip_drawn_dividers(result.description) or None

    for index, field in enumerate(list(result.fields)):
        value = _strip_drawn_dividers(field.value)
        result.set_field_at(
            index,
            name=field.name,
            value=value or "Aucune information.",
            inline=field.inline,
        )

    # Garantie transport : quelle que soit la source de l'embed (ancien cog,
    # logs, notification, erreur, plugin), aucune couleur ne part vers Discord.
    # Discord affiche cette couleur comme un trait vertical sur le côté.
    result.colour = None
    return result


_SIMPLE_ERROR_RE = re.compile(
    r"(?:erreur|invalide|introuvable|permission|cooldown|manque|manquant|"
    r"requis|impossible|interdit|refus|indisponible|échou|echou|"
    r"doit être|doit etre|maximum|minim(?:um|ale)|déjà|deja)",
    re.IGNORECASE,
)


def _command_is_active() -> bool:
    return bool(_COMMAND_ROOT.get() or _COMMAND_CONTEXT.get() is not None)


def _text_is_simple_error(value: Any) -> bool:
    if not _command_is_active():
        return False
    text = str(value or "").strip()
    if not text or len(text) > 1900:
        return False
    lowered = text.casefold()

    # Un nom d'objet peut contenir un mot négatif sans que la réponse soit une
    # erreur : « Rôles interdits mis à jour. » est une confirmation, pas un refus.
    # Les verbes d'accomplissement explicites ont donc priorité sur les noms
    # « interdit / permission / requis » présents dans la donnée manipulée.
    if any(phrase in lowered for phrase in (
        "mis à jour", "mise à jour", "mises à jour",
        "enregistré", "enregistree", "enregistrée",
        "sauvegardé", "sauvegardee", "sauvegardée",
        "configuré", "configuree", "configurée",
    )):
        return False
    return bool(_SIMPLE_ERROR_RE.search(text))


def _embed_is_simple_error(embed: discord.Embed | None) -> bool:
    if not _command_is_active() or not isinstance(embed, discord.Embed):
        return False
    kind = panels.intention_de(embed)
    if kind not in {"danger", "warning"}:
        return False
    title = str(getattr(embed, "title", "") or "")
    description = str(getattr(embed, "description", "") or "")
    fields = " ".join(
        f"{field.name} {field.value}"
        for field in list(getattr(embed, "fields", ()) or ())[:4]
    )
    return bool(_SIMPLE_ERROR_RE.search(" ".join((title, description, fields))))


def _plain_text_from_error_embed(embed: discord.Embed) -> str:
    description = _strip_drawn_dividers(getattr(embed, "description", ""))
    title = _strip_drawn_dividers(getattr(embed, "title", ""))
    if description:
        return description[:1900]
    for field in list(getattr(embed, "fields", ()) or ()):
        value = _strip_drawn_dividers(getattr(field, "value", ""))
        if value:
            return value[:1900]
    return title[:1900] or "Une erreur est survenue. Merci de réessayer."


def _title_for_text(text: str) -> str:
    lowered = text.casefold()

    # Confirmation explicite avant les mots métier ambigus. Exemple réel :
    # « Rôles interdits mis à jour. » ne doit jamais produire une carte « Erreur ».
    if any(phrase in lowered for phrase in (
        "mis à jour", "mise à jour", "mises à jour",
        "réussi", "reussi", "effectué", "effectue", "créé", "cree",
        "ajouté", "ajoute", "retiré", "retire", "enregistré", "enregistre",
        "activé", "active", "terminé", "termine", "sauvegardé", "configuré",
    )):
        return "Action effectuée"
    if any(word in lowered for word in (
        "erreur", "introuvable", "impossible", "refus", "interdit",
        "permission", "échoué", "echoue",
    )):
        return "Erreur"
    if any(word in lowered for word in (
        "attention", "attendre", "cooldown", "recharge", "déjà", "deja",
    )):
        return "Vérification nécessaire"
    return "Information"


def _split_text(value: Any, limit: int = _CARD_TEXT_LIMIT) -> list[str]:
    """Découpe sans perte en privilégiant les sauts de ligne puis les espaces."""
    text = str(value or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit + 1)
        if cut < max(400, limit // 4):
            cut = remaining.rfind(" ", 0, limit + 1)
        if cut < max(400, limit // 4):
            cut = limit
        chunk = remaining[:cut].rstrip()
        if not chunk:
            chunk = remaining[:limit]
            cut = len(chunk)
        chunks.append(chunk)
        remaining = remaining[cut:].lstrip()
    return chunks


def _cards_from_text(value: Any) -> list[discord.Embed]:
    text = str(value or "").strip()
    if not text:
        return [sentrix_embeds.standard("Information", "Aucune information à afficher.")]

    if _IMAGE_URL_RE.match(text):
        card = sentrix_embeds.standard("Résultat", "Image générée.")
        card.set_image(url=text)
        return [card]
    if _URL_RE.match(text):
        return [sentrix_embeds.standard("Lien", f"[Ouvrir le lien]({text})")]

    chunks = _split_text(text)
    total = len(chunks)
    cards: list[discord.Embed] = []
    for index, chunk in enumerate(chunks, start=1):
        title = _title_for_text(chunk) if total == 1 else f"Réponse {index}/{total}"
        cards.append(sentrix_embeds.standard(title, chunk))
    return cards


#: Commandes dont la réponse DOIT notifier les personnes citées.
PING_ROOTS = frozenset({
    "say", "announce", "annonce", "embed", "giveaway", "gstart", "gend", "greroll",
    "remind", "reminder", "rappel", "ticket", "poll", "sondage", "sticky", "echo",
    "dm", "mention", "pingrole", "ping-role", "staff-ping", "welcome-test",
})


def _explicit_ping_requested(kwargs: dict) -> bool:
    allowed = kwargs.get("allowed_mentions")
    if allowed is None:
        return False
    for name in ("everyone", "users", "roles"):
        value = getattr(allowed, name, False)
        if value is True or isinstance(value, (list, tuple, set)) and len(value) > 0:
            return True
    return False


def _ping_stub(value: Any) -> str | None:
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _MENTION_RE.findall(str(value or "")):
        key = match.casefold()
        if key in seen:
            continue
        seen.add(key)
        tokens.append(match)
    text = " ".join(tokens).strip()
    return text[:1900] or None


def _readable_without_mentions(value: Any) -> str:
    return _MENTION_RE.sub("", str(value or "")).strip(" \n\t,;:|•-—–")


def _content_from(args: tuple, kwargs: dict) -> tuple[Any, bool]:
    if kwargs.get("content") is not None:
        return kwargs.get("content"), False
    if args:
        return args[0], True
    return None, False


def _set_content(
    args: tuple,
    kwargs: dict,
    *,
    positional: bool,
    value: Any,
) -> tuple[tuple, dict]:
    mutable = list(args)
    if positional and mutable:
        mutable[0] = value
        kwargs.pop("content", None)
    else:
        kwargs["content"] = value
    return tuple(mutable), kwargs


async def _localize_outgoing(
    args: tuple,
    kwargs: dict,
    *,
    bot: Any = None,
    guild_id: int | None = None,
    root: str = "",
) -> tuple[tuple, dict]:
    """Apply the server language to the final Discord payload.

    This is deliberately placed in the last transport layer: old cogs may still build
    French strings, but once a guild selects English their SentriX-owned UI is translated
    before Discord receives it. Free-form AI/translation bodies are preserved.
    """
    ctx = _COMMAND_CONTEXT.get()
    if bot is None and ctx is not None:
        bot = getattr(ctx, "bot", None)
    if guild_id is None and ctx is not None:
        guild_id = getattr(getattr(ctx, "guild", None), "id", None)
    if bot is None or guild_id is None:
        return tuple(args), dict(kwargs)

    try:
        language = await language_runtime.get_language(bot, int(guild_id))
    except Exception:
        logger.debug("Lecture langue impossible pour guild=%s", guild_id, exc_info=True)
        return tuple(args), dict(kwargs)
    if language != language_runtime.LANG_EN:
        return tuple(args), dict(kwargs)

    # Le nom du serveur et celui du bot appartiennent à l'utilisateur : la
    # traduction est une substitution de sous-chaînes, et « Serveur de Jayden »
    # devenait « Server de Jayden ». On les protège nommément.
    proteges: list[str] = []
    try:
        guilde = bot.get_guild(int(guild_id)) if hasattr(bot, "get_guild") else None
        if guilde is not None and getattr(guilde, "name", None):
            proteges.append(str(guilde.name))
            moi = getattr(guilde, "me", None)
            if moi is not None and getattr(moi, "display_name", None):
                proteges.append(str(moi.display_name))
        # L'auteur aussi : son surnom peut être n'importe quoi, y compris un mot
        # que le dictionnaire traduit. Sans ça, un membre surnommé « Membre » ou
        # « Niveau » se faisait renommer dans la réponse qu'il venait de demander.
        auteur = getattr(ctx, "author", None) or getattr(ctx, "user", None)
        for champ in ("display_name", "name"):
            valeur = getattr(auteur, champ, None)
            if valeur:
                proteges.append(str(valeur))
    except Exception:
        logger.debug("Nom de serveur non protégeable pour guild=%s", guild_id, exc_info=True)
    protection = tuple(proteges)

    setup_surface = str(root or "").casefold() in {"setup", "configurer"}
    preserve_body = str(root or "").casefold() in panels.COMMANDES_TEXTE_LIBRE

    new_args = tuple(args)
    new_kwargs = dict(kwargs)
    content, positional = _content_from(new_args, new_kwargs)
    if content is not None and not preserve_body:
        translated = language_runtime.english_ui_text(content, setup=setup_surface, protect=protection)
        new_args, new_kwargs = _set_content(
            new_args,
            new_kwargs,
            positional=positional,
            value=translated,
        )

    embed = new_kwargs.get("embed")
    if isinstance(embed, discord.Embed):
        new_kwargs["embed"] = language_runtime.translate_embed_in_place(
            embed,
            setup=setup_surface,
            preserve_body=preserve_body,
            protect=protection,
        )
    if new_kwargs.get("embeds"):
        new_kwargs["embeds"] = [
            language_runtime.translate_embed_in_place(
                item,
                setup=setup_surface,
                preserve_body=preserve_body,
                protect=protection,
            ) if isinstance(item, discord.Embed) else item
            for item in list(new_kwargs["embeds"])
        ]
    view = new_kwargs.get("view")
    if view is not None:
        language_runtime.translate_view_in_place(view, setup=setup_surface, protect=protection)

    # Ce que le dictionnaire ne connaît pas partait en français : seconde passe
    # par traduction automatique (cache, budget borné, jamais bloquante).
    if not preserve_body:
        try:
            from utils import english_fallback

            embeds = [e for e in ([new_kwargs.get("embed")] + list(new_kwargs.get("embeds") or ()))
                      if isinstance(e, discord.Embed)]
            content, positional = _content_from(new_args, new_kwargs)
            translated = await english_fallback.traduire_charge(content, embeds, view)
            if translated != content:
                new_args, new_kwargs = _set_content(new_args, new_kwargs, positional=positional, value=translated)
        except Exception:
            logger.debug("Seconde passe anglaise impossible guild=%s", guild_id, exc_info=True)

    return new_args, new_kwargs


def _client_from_messageable(value: Any):
    state = getattr(value, "_state", None)
    getter = getattr(state, "_get_client", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            return None
    return None


def _normalize_existing(
    args: tuple,
    kwargs: dict,
    *,
    editing: bool,
    root: str,
    bot: Any,
) -> tuple[tuple, dict]:
    new_kwargs = dict(kwargs)

    # Toute erreur simple émise directement sous forme d'embed par une vieille
    # commande est ramenée au même contrat texte que les handlers centraux.
    # Hors commande (logs, notifications automatiques), les embeds restent intacts.
    if new_kwargs.get("view") is None:
        single_error = new_kwargs.get("embed")
        if _embed_is_simple_error(single_error):
            text = _plain_text_from_error_embed(single_error)
            new_kwargs.pop("embed", None)
            new_kwargs.pop("embeds", None)
            new_kwargs["content"] = text
        else:
            embedded = [
                item for item in list(new_kwargs.get("embeds") or [])
                if isinstance(item, discord.Embed)
            ]
            if len(embedded) == 1 and _embed_is_simple_error(embedded[0]):
                text = _plain_text_from_error_embed(embedded[0])
                new_kwargs.pop("embed", None)
                new_kwargs.pop("embeds", None)
                new_kwargs["content"] = text
    if isinstance(new_kwargs.get("embed"), discord.Embed):
        new_kwargs["embed"] = _clean_embed(new_kwargs["embed"], root=root, bot=bot)
    if new_kwargs.get("embeds"):
        new_kwargs["embeds"] = [
            _clean_embed(item, root=root, bot=bot) if isinstance(item, discord.Embed) else item
            for item in list(new_kwargs["embeds"])
        ][:10]
    if new_kwargs.get("view") is not None:
        new_kwargs["view"] = sentrix_embeds.clean_view(new_kwargs["view"])
    if editing and (new_kwargs.get("embed") is not None or new_kwargs.get("embeds")):
        new_kwargs["content"] = None
    return tuple(args), new_kwargs


def _secondary_kwargs(kwargs: dict) -> dict:
    result = dict(kwargs)
    for key in _SECONDARY_DROP_KEYS:
        result.pop(key, None)
    result.pop("content", None)
    result.pop("embed", None)
    result.pop("embeds", None)
    return result


def _embed_chars(embed: discord.Embed) -> int:
    try:
        return int(len(embed))
    except Exception:
        return len(str(embed.title or "")) + len(str(embed.description or ""))


def _payload_pages(
    args: tuple,
    kwargs: dict,
    *,
    editing: bool = False,
    force_embed: bool = True,
    root: str = "",
    bot: Any = None,
) -> list[tuple[tuple, dict]]:
    """Construit des payloads Discord valides sans jamais perdre le texte utilisateur."""
    base_args, base_kwargs = _normalize_existing(
        args, kwargs, editing=editing, root=root, bot=bot
    )
    content, positional = _content_from(base_args, base_kwargs)
    if _text_is_simple_error(content):
        force_embed = False
    if not force_embed or content is None or not str(content).strip():
        return [(base_args, base_kwargs)]

    ping_requested = _explicit_ping_requested(base_kwargs)
    ping_content = _ping_stub(content) if ping_requested else None
    readable = _readable_without_mentions(content) if ping_requested else str(content).strip()

    existing: list[discord.Embed] = []
    single = base_kwargs.get("embed")
    if isinstance(single, discord.Embed):
        existing.append(single)
    existing.extend(
        item for item in list(base_kwargs.get("embeds") or [])
        if isinstance(item, discord.Embed)
    )

    if not readable:
        normalized_args, normalized_kwargs = _set_content(
            base_args, base_kwargs, positional=positional, value=ping_content
        )
        return [(normalized_args, normalized_kwargs)]

    cards = [
        _clean_embed(card, root=root, bot=bot)
        for card in _cards_from_text(readable)
    ]
    cards = [card for card in cards if isinstance(card, discord.Embed)]
    if len(cards) == 1 and cards[0].title == "Information" and cards[0].description:
        # 24/12/2026 : « c'est moche ». Une phrase simple se suffit : ni titre
        # générique, ni signature qui n'apprennent rien.
        cards[0].title = None
        cards[0].remove_footer()
    if not cards:
        return [(base_args, base_kwargs)]

    if existing:
        total_chars = sum(_embed_chars(item) for item in [*cards, *existing])
        if len(cards) + len(existing) <= 10 and total_chars <= 5800:
            merged = dict(base_kwargs)
            merged.pop("embed", None)
            merged["embeds"] = [*cards, *existing]
            normalized_args, merged = _set_content(
                base_args, merged, positional=positional, value=ping_content
            )
            return [(normalized_args, merged)]

        first_kwargs = dict(base_kwargs)
        first_args, first_kwargs = _set_content(
            base_args, first_kwargs, positional=positional, value=ping_content
        )
        pages: list[tuple[tuple, dict]] = [(first_args, first_kwargs)]
        secondary = _secondary_kwargs(base_kwargs)
        for card in cards:
            page_kwargs = dict(secondary)
            page_kwargs["embed"] = card
            pages.append(((), page_kwargs))
        return pages

    first_base = dict(base_kwargs)
    first_base.pop("embed", None)
    first_base.pop("embeds", None)
    pages = []
    for index, card in enumerate(cards):
        page_kwargs = dict(first_base if index == 0 else _secondary_kwargs(first_base))
        page_kwargs["embed"] = card
        page_args = base_args if index == 0 else ()
        page_args, page_kwargs = _set_content(
            page_args,
            page_kwargs,
            positional=(positional and index == 0),
            value=(ping_content if index == 0 else None),
        )
        pages.append((page_args, page_kwargs))
    return pages


def _normalize_payload(
    args: tuple,
    kwargs: dict,
    *,
    editing: bool = False,
    force_embed: bool = True,
    root: str = "",
    bot: Any = None,
):
    """Compatibilité : retourne le premier payload d'un envoi."""
    return _payload_pages(
        args,
        kwargs,
        editing=editing,
        force_embed=force_embed,
        root=root,
        bot=bot,
    )[0]


def _mark_context_response(ctx: commands.Context | None, result: Any) -> None:
    if ctx is None:
        return
    ctx._sentrix_response_sent = True
    if result is not None:
        ctx._sentrix_last_response = result


async def _send_pages_with_callable(sender, target, pages):
    first = None
    for page_args, page_kwargs in pages:
        result = await sender(target, *page_args, **page_kwargs)
        if first is None:
            first = result
    return first


def _install_bot_invoke_context() -> None:
    current = commands.Bot.invoke
    if getattr(current, "_sentrix_embed_context", False):
        return
    base = _unwrap(current)

    async def invoke_with_root(self: commands.Bot, ctx: commands.Context):
        root = _root_name(getattr(ctx, "command", None))
        root_token = _COMMAND_ROOT.set(root)
        context_token = _COMMAND_CONTEXT.set(ctx)
        try:
            return await base(self, ctx)
        finally:
            _COMMAND_CONTEXT.reset(context_token)
            _COMMAND_ROOT.reset(root_token)

    invoke_with_root._sentrix_embed_context = True
    invoke_with_root._sentrix_original = base
    commands.Bot.invoke = invoke_with_root


def _install_context_send() -> None:
    current = commands.Context.send
    if getattr(current, "_sentrix_official_embed", False):
        return
    base = _unwrap(current)

    async def context_send(self: commands.Context, *args, **kwargs):
        root = _root_name(getattr(self, "command", None)) or _COMMAND_ROOT.get()
        interaction = getattr(self, "interaction", None)
        if kwargs.get("allowed_mentions") is None and root not in PING_ROOTS:
            # 03/11/2026 (« enlève les pings inutiles ») : une réponse de commande
            # affiche les membres cités sans les notifier (classements, profils,
            # cible d'une commande). Les commandes faites pour prévenir quelqu'un
            # (PING_ROOTS) et tout appel qui fixe allowed_mentions gardent leurs pings.
            kwargs["allowed_mentions"] = discord.AllowedMentions.none()
        args, kwargs = await _localize_outgoing(
            args,
            kwargs,
            bot=getattr(self, "bot", None),
            guild_id=getattr(getattr(self, "guild", None), "id", None),
            root=root,
        )

        if _plain_root(root):
            if interaction is not None and panels.reponse_differee_a_finaliser(interaction):
                charge = dict(kwargs)
                if args and charge.get("content") is None:
                    charge["content"] = args[0]
                try:
                    result = await interaction.edit_original_response(
                        **panels.kwargs_edition_reponse_differee(charge)
                    )
                    panels.marquer_reponse_differee_finalisee(interaction)
                    _mark_context_response(self, result)
                    return result
                except (discord.NotFound, discord.HTTPException):
                    logger.debug("Réponse différée texte non éditable, repli Context.send.", exc_info=True)
            result = await base(self, *args, **kwargs)
            _mark_context_response(self, result)
            return result

        pages = _payload_pages(
            args, kwargs, root=root, bot=getattr(self, "bot", None)
        )
        first = None
        for index, (page_args, page_kwargs) in enumerate(pages):
            if (
                index == 0
                and interaction is not None
                and panels.reponse_differee_a_finaliser(interaction)
            ):
                charge = dict(page_kwargs)
                if page_args and charge.get("content") is None:
                    charge["content"] = page_args[0]
                try:
                    result = await interaction.edit_original_response(
                        **panels.kwargs_edition_reponse_differee(charge)
                    )
                    panels.marquer_reponse_differee_finalisee(interaction)
                except (discord.NotFound, discord.HTTPException):
                    logger.debug("Réponse différée commande non éditable, repli Context.send.", exc_info=True)
                    result = await base(self, *page_args, **page_kwargs)
            else:
                result = await base(self, *page_args, **page_kwargs)
            if first is None:
                first = result
        _mark_context_response(self, first)
        return first

    context_send._sentrix_official_embed = True
    context_send._sentrix_original = base
    commands.Context.send = context_send


def _install_messageable_send() -> None:
    current = discord.abc.Messageable.send
    if getattr(current, "_sentrix_official_command_embed", False):
        return
    base = _unwrap(current)

    async def messageable_send(self, *args, **kwargs):
        # Les commandes personnalisées et le petit launcher de setup ont
        # déjà leur rendu Discord natif. Ne pas les transformer en carte
        # « Information », et surtout ne jamais transmettre ce marqueur
        # interne à discord.py qui ne connaît pas ce paramètre.
        if kwargs.pop("_sentrix_native_message", False):
            return await base(self, *args, **kwargs)
        root = _COMMAND_ROOT.get()
        ctx = _COMMAND_CONTEXT.get()
        bot = getattr(ctx, "bot", None) if ctx is not None else _client_from_messageable(self)
        guild_id = getattr(getattr(self, "guild", None), "id", None)
        if guild_id is None and ctx is not None:
            guild_id = getattr(getattr(ctx, "guild", None), "id", None)
        args, kwargs = await _localize_outgoing(
            args, kwargs, bot=bot, guild_id=guild_id, root=root,
        )
        if root and not _plain_root(root):
            pages = _payload_pages(args, kwargs, root=root)
            first = await _send_pages_with_callable(base, self, pages)
            _mark_context_response(ctx, first)
            return first
        if isinstance(kwargs.get("embed"), discord.Embed):
            kwargs["embed"] = _clean_embed(kwargs["embed"])
        if kwargs.get("embeds"):
            kwargs["embeds"] = [
                _clean_embed(item) if isinstance(item, discord.Embed) else item
                for item in list(kwargs["embeds"])
            ][:10]
        if kwargs.get("view") is not None:
            kwargs["view"] = sentrix_embeds.clean_view(kwargs["view"])
        result = await base(self, *args, **kwargs)
        if root:
            _mark_context_response(ctx, result)
        return result

    messageable_send._sentrix_official_command_embed = True
    messageable_send._sentrix_original = base
    discord.abc.Messageable.send = messageable_send


def _install_message_edit() -> None:
    current = discord.Message.edit
    if getattr(current, "_sentrix_official_command_embed", False):
        return
    base = _unwrap(current)

    async def message_edit(self: discord.Message, *args, **kwargs):
        root = _COMMAND_ROOT.get()
        ctx = _COMMAND_CONTEXT.get()
        bot = getattr(ctx, "bot", None) if ctx is not None else _client_from_messageable(self.channel)
        args, kwargs = await _localize_outgoing(
            args,
            kwargs,
            bot=bot,
            guild_id=getattr(getattr(self, "guild", None), "id", None),
            root=root,
        )
        if not root or _plain_root(root):
            # Les éditions hors commande (logs, notifications, panneaux persistants)
            # doivent respecter exactement le même contrat visuel.
            if isinstance(kwargs.get("embed"), discord.Embed):
                kwargs["embed"] = _clean_embed(kwargs["embed"])
            if kwargs.get("embeds"):
                kwargs["embeds"] = [
                    _clean_embed(item) if isinstance(item, discord.Embed) else item
                    for item in list(kwargs["embeds"])
                ][:10]
            if kwargs.get("view") is not None:
                kwargs["view"] = sentrix_embeds.clean_view(kwargs["view"])
            return await base(self, *args, **kwargs)
        pages = _payload_pages(args, kwargs, editing=True, root=root)
        first_args, first_kwargs = pages[0]
        result = await base(self, *first_args, **first_kwargs)
        if len(pages) > 1:
            raw_send = _unwrap(discord.abc.Messageable.send)
            for page_args, page_kwargs in pages[1:]:
                await raw_send(self.channel, *page_args, **page_kwargs)
        return result

    message_edit._sentrix_official_command_embed = True
    message_edit._sentrix_original = base
    discord.Message.edit = message_edit


async def _send_interaction_pages(
    interaction: discord.Interaction | None,
    base_send,
    response,
    pages: list[tuple[tuple, dict]],
):
    first_args, first_kwargs = pages[0]
    result = await base_send(response, *first_args, **first_kwargs)
    if interaction is not None:
        for page_args, page_kwargs in pages[1:]:
            await interaction.followup.send(*page_args, **page_kwargs)
    return result


def _install_interactions() -> None:
    current_send = discord.InteractionResponse.send_message
    if not getattr(current_send, "_sentrix_official_embed", False):
        base_send = _unwrap(current_send)

        async def response_send(self, *args, **kwargs):
            interaction = getattr(self, "_parent", None)
            root = _root_from_interaction(interaction) or _COMMAND_ROOT.get()
            args, kwargs = await _localize_outgoing(
                args,
                kwargs,
                bot=getattr(interaction, "client", None),
                guild_id=getattr(getattr(interaction, "guild", None), "id", None),
                root=root,
            )
            if _plain_root(root):
                _remember_plain_interaction(interaction)
                return await base_send(self, *args, **kwargs)
            pages = _payload_pages(
                args,
                kwargs,
                root=root,
                bot=getattr(interaction, "client", None),
            )
            return await _send_interaction_pages(
                interaction, base_send, self, pages
            )

        response_send._sentrix_official_embed = True
        response_send._sentrix_original = base_send
        discord.InteractionResponse.send_message = response_send

    current_defer = discord.InteractionResponse.defer
    if not getattr(current_defer, "_sentrix_official_embed", False):
        base_defer = _unwrap(current_defer)

        async def response_defer(self, *args, **kwargs):
            interaction = getattr(self, "_parent", None)
            if _plain_root(_root_from_interaction(interaction)):
                _remember_plain_interaction(interaction)
            return await base_defer(self, *args, **kwargs)

        response_defer._sentrix_official_embed = True
        response_defer._sentrix_original = base_defer
        discord.InteractionResponse.defer = response_defer

    current_edit = discord.InteractionResponse.edit_message
    if not getattr(current_edit, "_sentrix_official_embed", False):
        base_edit = _unwrap(current_edit)

        async def response_edit(self, *args, **kwargs):
            interaction = getattr(self, "_parent", None)
            root = _root_from_interaction(interaction) or _COMMAND_ROOT.get()
            args, kwargs = await _localize_outgoing(
                args,
                kwargs,
                bot=getattr(interaction, "client", None),
                guild_id=getattr(getattr(interaction, "guild", None), "id", None),
                root=root,
            )
            if _plain_root(root):
                _remember_plain_interaction(interaction)
                return await base_edit(self, *args, **kwargs)
            pages = _payload_pages(
                args,
                kwargs,
                editing=True,
                root=root,
                bot=getattr(interaction, "client", None),
            )
            first_args, first_kwargs = pages[0]
            result = await base_edit(self, *first_args, **first_kwargs)
            if interaction is not None:
                for page_args, page_kwargs in pages[1:]:
                    await interaction.followup.send(*page_args, **page_kwargs)
            return result

        response_edit._sentrix_official_embed = True
        response_edit._sentrix_original = base_edit
        discord.InteractionResponse.edit_message = response_edit

    current_original = discord.Interaction.edit_original_response
    if not getattr(current_original, "_sentrix_official_embed", False):
        base_original = _unwrap(current_original)

        async def edit_original(self: discord.Interaction, *args, **kwargs):
            root = _root_from_interaction(self) or _COMMAND_ROOT.get()
            args, kwargs = await _localize_outgoing(
                args,
                kwargs,
                bot=getattr(self, "client", None),
                guild_id=getattr(getattr(self, "guild", None), "id", None),
                root=root,
            )
            if _plain_root(root):
                _remember_plain_interaction(self)
                return await base_original(self, *args, **kwargs)
            pages = _payload_pages(
                args,
                kwargs,
                editing=True,
                root=root,
                bot=getattr(self, "client", None),
            )
            first_args, first_kwargs = pages[0]
            result = await base_original(self, *first_args, **first_kwargs)
            for page_args, page_kwargs in pages[1:]:
                await self.followup.send(*page_args, **page_kwargs)
            return result

        edit_original._sentrix_official_embed = True
        edit_original._sentrix_original = base_original
        discord.Interaction.edit_original_response = edit_original


def _install_followups() -> None:
    current = discord.Webhook.send
    if getattr(current, "_sentrix_official_embed", False):
        return
    base = _unwrap(current)

    async def webhook_send(self: discord.Webhook, *args, **kwargs):
        if getattr(self, "type", None) != discord.WebhookType.application:
            return await base(self, *args, **kwargs)
        root = _COMMAND_ROOT.get()
        ctx = _COMMAND_CONTEXT.get()
        state = getattr(self, "_state", None)
        interaction = getattr(state, "_interaction", None)
        bot = getattr(interaction, "client", None) or (getattr(ctx, "bot", None) if ctx is not None else None)
        guild_id = getattr(getattr(interaction, "guild", None), "id", None)
        if guild_id is None and ctx is not None:
            guild_id = getattr(getattr(ctx, "guild", None), "id", None)
        args, kwargs = await _localize_outgoing(
            args, kwargs, bot=bot, guild_id=guild_id, root=root,
        )
        token = str(getattr(self, "token", "") or "")
        if token and token in _PLAIN_WEBHOOK_TOKENS:
            return await base(self, *args, **kwargs)
        if _plain_root(root):
            # texte_court() (confirmation/erreur courte) : le followup reste du texte.
            return await base(self, *args, **kwargs)
        pages = _payload_pages(args, kwargs, root=root)
        return await _send_pages_with_callable(base, self, pages)

    webhook_send._sentrix_official_embed = True
    webhook_send._sentrix_original = base
    discord.Webhook.send = webhook_send


async def _send_plain_interaction_error(
    interaction: discord.Interaction,
    text: str,
) -> None:
    """Envoie une erreur slash en vrai texte Discord, jamais en embed/panneau."""
    token = panels.TEXTE_BRUT.set(True)
    try:
        if not interaction.response.is_done():
            await interaction.response.send_message(
                str(text)[:1900],
                ephemeral=True,
            )
            return

        response_type = getattr(interaction.response, "type", None)
        if response_type in {
            discord.InteractionResponseType.deferred_channel_message,
            discord.InteractionResponseType.deferred_message_update,
        }:
            try:
                await interaction.edit_original_response(
                    content=str(text)[:1900],
                    embed=None,
                    embeds=[],
                    view=None,
                )
                return
            except (discord.NotFound, discord.HTTPException):
                logger.debug(
                    "Édition de l'erreur slash différée impossible, repli follow-up.",
                    exc_info=True,
                )

        await interaction.followup.send(
            str(text)[:1900],
            ephemeral=True,
        )
    finally:
        panels.TEXTE_BRUT.reset(token)


async def _permission_denial(interaction: discord.Interaction, decision) -> None:
    text = str(
        getattr(decision, "message", None)
        or getattr(decision, "reason", None)
        or "Tu n'as pas la permission d'utiliser cette commande."
    )
    # 05/11/2026 : refus en carte rouge « Accès refusé » (comme les commandes +),
    # jamais en texte brut ; le texte reste le secours si la carte échoue.
    try:
        from utils import sentrix_panels as panels

        await panels.envoyer(interaction, panels.carte_refus(text), ephemere=True)
        return
    except (discord.Forbidden, discord.InteractionResponded):
        logger.debug("Impossible d'envoyer un refus slash.", exc_info=True)
        return
    except Exception:
        logger.debug("Carte de refus impossible, texte de secours.", exc_info=True)
    try:
        await _send_plain_interaction_error(interaction, text)
    except (discord.Forbidden, discord.HTTPException, discord.InteractionResponded):
        logger.debug("Impossible d'envoyer un refus slash.", exc_info=True)


def _slash_error_text(error: BaseException) -> str:
    original = getattr(error, "original", error)

    if isinstance(error, discord.app_commands.CommandOnCooldown):
        return f"Réessaie dans `{max(1, round(error.retry_after))}s`."

    if isinstance(error, discord.app_commands.MissingPermissions):
        required = ", ".join(
            str(item).replace("_", " ")
            for item in error.missing_permissions
        )
        return f"Permission(s) manquante(s) : `{required}`."

    if isinstance(error, discord.app_commands.BotMissingPermissions):
        required = ", ".join(
            str(item).replace("_", " ")
            for item in error.missing_permissions
        )
        return f"SentriX n'a pas la permission : `{required}`."

    if isinstance(original, discord.Forbidden):
        return "SentriX n'a pas la permission nécessaire pour faire ça."

    if isinstance(error, discord.app_commands.CheckFailure) or isinstance(
        original,
        commands.CheckFailure,
    ):
        from utils.error_texts import CHECK_FALLBACK, check_failure_message

        return (
            check_failure_message(error)
            or check_failure_message(original)
            or CHECK_FALLBACK
        )

    return "Une erreur est survenue. Merci de réessayer."


def _install_errors(bot: commands.Bot) -> None:
    permission_guard._send_interaction_denial = _permission_denial

    async def tree_error(
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ):
        try:
            await _send_plain_interaction_error(
                interaction,
                _slash_error_text(error),
            )
        except (
            discord.NotFound,
            discord.Forbidden,
            discord.HTTPException,
            discord.InteractionResponded,
        ):
            logger.warning("Impossible d'envoyer l'erreur slash finale.")

    tree_error._sentrix_official_error_owner = True
    bot.tree.on_error = tree_error


def install(bot: commands.Bot) -> None:
    if getattr(bot, "_sentrix_official_embed_transport", False):
        return
    _install_bot_invoke_context()
    _install_context_send()
    _install_messageable_send()
    _install_message_edit()
    _install_interactions()
    _install_followups()
    _install_errors(bot)
    bot._sentrix_official_embed_transport = True
    logger.info(
        "Transport officiel actif : cartes SentriX sans troncature, pagination longue et réponse unique."
    )


__all__ = [
    "install",
    "_normalize_payload",
    "_payload_pages",
    "_cards_from_text",
    "_clean_embed",
    "PING_ROOTS",
    "_explicit_ping_requested",
    "_root_from_interaction",
    "_root_name",
    "_plain_root",
    "_COMMAND_ROOT",
    "_COMMAND_CONTEXT",
    "_unwrap",
]

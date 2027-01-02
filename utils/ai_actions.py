"""Routeur d'actions naturelles de SentriX.

Cette couche NE réimplémente aucune commande métier. Elle transforme une demande
naturelle en une action strictement autorisée, résout les paramètres ambigus et rend
une ligne de commande existante. L'exécution finale reste assurée par commands.Bot :
matrice d'accès, checks d'action, hiérarchie Discord, services métier, logs et
persistance restent donc exactement ceux des commandes classiques.

Le modèle IA est uniquement un classifieur/extracteur de paramètres. Il ne décide
jamais des permissions et ne peut pas choisir une action absente du registre.
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import json
import random
import re
import unicodedata
from typing import Any

import discord

from utils import ai_service


@dataclass(frozen=True, slots=True)
class ActionSpec:
    intent: str
    command: str | None
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    target_kind: str | None = None
    risk: str = "low"
    confirm: bool = False
    description: str = ""


@dataclass(slots=True)
class ParsedAction:
    intent: str
    slots: dict[str, Any]
    confidence: int = 100
    source: str = "local"

    @property
    def spec(self) -> ActionSpec | None:
        return ACTIONS.get(self.intent)


@dataclass(slots=True)
class MemberResolution:
    member: discord.Member | None = None
    ambiguous: tuple[discord.Member, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class LogProposal:
    category: str
    label: str
    channel_id: int
    channel_name: str
    score: int
    evidence: str = ""


@dataclass(slots=True)
class ChannelResolution:
    channel: Any | None = None
    ambiguous: tuple[Any, ...] = ()
    error: str | None = None


# =============================================================================
# NIVEAUX DE RISQUE
# =============================================================================
#
# Trois niveaux, tels que Jayden les a définis :
#
#   low      LECTURE. Ne change rien sur le serveur. Part directement.
#            balance, warnings, modhistory, queue, serverinfo, help.
#
#   medium   MODÉRATION. Change quelque chose et les permissions décident
#            seules — pas de clic supplémentaire, le staff modère à la
#            journée et une confirmation à chaque mute serait un obstacle,
#            pas une sécurité.
#
#   high     DESTRUCTIF. Confirmation supplémentaire OBLIGATOIRE, en plus des
#            permissions. Ce qui ne se défait pas, ou ne se défait pas
#            proprement : bannir, supprimer des messages en masse, toucher à
#            l'anti-nuke, changer les accès du serveur.
#
# Ce que la mesure a montré avant ce lot :
#
#   * mute, unmute et warn étaient classés `low`, au même niveau que
#     `economy.balance` et `music.play`. Un mute n'est pas une lecture.
#   * ban, tempban et kick étaient `medium` sans confirmation. Un
#     bannissement demandé en langage naturel partait donc sur un seul
#     message, sans que personne ne relise la cible.
#   * et surtout, le chemin à action unique de cogs/ai.py n'utilisait NI
#     `risk` NI `confirm` : il décidait sur un ensemble de deux noms
#     d'intentions écrits en dur. `moderation.purge`, pourtant déjà `high`,
#     passait sans confirmation. Seul le chemin multi-actions lisait les
#     champs. Deux chemins, deux règles différentes.
#
# D'où ``exige_confirmation()`` plus bas : une seule fonction, lue par les
# deux chemins. Ajouter une action à haut risque suffit désormais à lui
# donner sa confirmation, sans toucher à cogs/ai.py.

#: Les trois niveaux, pour qu'un test puisse refuser une valeur inventée.
NIVEAUX_DE_RISQUE: frozenset[str] = frozenset({"low", "medium", "high"})


def exige_confirmation(spec: "ActionSpec | None") -> bool:
    """Cette action réclame-t-elle une confirmation en plus des permissions ?

    Source UNIQUE de la décision, pour les deux chemins d'exécution de l'IA.
    Un ``spec`` absent exige la confirmation : une action que l'on ne sait pas
    classer ne doit jamais partir toute seule (fail-closed, comme la matrice
    d'accès).
    """
    if spec is None:
        return True
    return bool(spec.confirm or spec.risk == "high")


ACTIONS: dict[str, ActionSpec] = {
    # Destructif : bannir ne se défait pas proprement — le membre a perdu ses
    # rôles, ses messages restent orphelins, et un débannissement ne le
    # ramène pas. Confirmation obligatoire.
    "moderation.ban": ActionSpec(
        "moderation.ban", "ban", ("target",), ("reason",), "member", "high",
        description="bannir définitivement un membre",
    ),
    "moderation.tempban": ActionSpec(
        "moderation.tempban", "tempban", ("target", "duration"), ("reason",), "member", "high",
        description="bannir temporairement un membre pendant une durée",
    ),
    # Débannir RESTAURE un accès : c'est l'inverse d'un acte destructif, et
    # une confirmation n'y protégerait de rien.
    "moderation.unban": ActionSpec(
        "moderation.unban", "unban", ("user_id",), ("reason",), None, "medium",
        description="débannir un utilisateur via son identifiant Discord",
    ),
    # Expulser est réversible : le membre peut revenir avec une invitation.
    "moderation.kick": ActionSpec(
        "moderation.kick", "kick", ("target",), ("reason",), "member", "medium",
        description="expulser un membre",
    ),
    # Modération, pas lecture. Ces trois-là étaient `low`.
    "moderation.warn": ActionSpec(
        "moderation.warn", "warn", ("target",), ("reason",), "member", "medium",
        description="avertir un membre",
    ),
    "moderation.mute": ActionSpec(
        "moderation.mute", "mute", ("target", "duration"), ("reason",), "member", "medium",
        description="mettre un membre en mute/timeout pendant une durée",
    ),
    "moderation.unmute": ActionSpec(
        "moderation.unmute", "unmute", ("target",), ("reason",), "member", "medium",
        description="retirer le mute/timeout d'un membre",
    ),
    # Destructif et irréversible : les messages supprimés ne reviennent pas.
    "moderation.purge": ActionSpec(
        "moderation.purge", "clear", ("count",), (), None, "high",
        description="supprimer les derniers messages du salon",
    ),
    # 27/11/2026 : « supprime les liens qui sont dans ce serveur » — les MESSAGES
    # déjà envoyés qui contiennent un lien (+clear <n> liens [serveur]).
    "moderation.purge_links": ActionSpec(
        "moderation.purge_links", "clear", (), ("scope",), None, "high",
        description="supprimer les messages déjà envoyés qui contiennent un lien (salon ou tout le serveur)",
    ),
    "moderation.warnings": ActionSpec(
        "moderation.warnings", "warnings", ("target",), (), "member", "low",
        description="afficher les avertissements d'un membre",
    ),
    "moderation.history": ActionSpec(
        "moderation.history", "modhistory", ("target",), (), "member", "low",
        description="afficher l'historique complet des sanctions d'un membre",
    ),
    "navigation.help": ActionSpec(
        "navigation.help", "help", (), ("query",), None, "low",
        description="ouvrir le centre d'aide ou rechercher une commande",
    ),
    "navigation.setup": ActionSpec(
        "navigation.setup", "setup", (), ("section",), None, "low",
        description="ouvrir le centre de configuration SentriX, éventuellement sur une section précise",
    ),
    "navigation.dashboard": ActionSpec(
        "navigation.dashboard", None, (), (), None, "low",
        description="donner le lien du dashboard SentriX",
    ),
    "config.logs.auto": ActionSpec(
        "config.logs.auto", None, (), (), None, "medium", True,
        "analyser les salons et proposer un routage automatique des logs",
    ),
    "config.logs.route": ActionSpec(
        "config.logs.route", None, ("log_category", "channel"), (), None, "medium", True,
        "placer une catégorie précise de logs dans un salon précis",
    ),
    "desktop.open_app": ActionSpec(
        "desktop.open_app", None, ("app",), (), None, "medium", True,
        "demander l'ouverture d'une application locale via SentriX Desktop",
    ),
    "security.immunity": ActionSpec("security.immunity", "immunity", ("state",), (), None, "medium", description="activer ou désactiver sa propre immunité SentriX"),
    "security.antispam": ActionSpec("security.antispam", "antispam", ("state",), (), None, "medium", description="activer ou désactiver l'anti-spam"),
    "security.antilink": ActionSpec("security.antilink", "antilink", ("state",), (), None, "medium", description="activer ou désactiver le blocage normal des liens"),
    "security.antilink_strict": ActionSpec("security.antilink_strict", "antilink-strict", ("state",), (), None, "medium", description="bloquer absolument tous les liens partout, même whitelistés ou dans les salons ignorés"),
    "security.antiinvite": ActionSpec("security.antiinvite", "antiinvite", ("state",), (), None, "medium", description="activer ou désactiver le blocage des invitations"),
    "security.antiraid": ActionSpec("security.antiraid", "antiraid", ("state",), (), None, "medium", description="activer ou désactiver l'anti-raid"),
    "security.antinuke": ActionSpec("security.antinuke", "antinuke", ("state",), (), None, "high", description="activer ou désactiver l'anti-nuke"),
    "security.block_link": ActionSpec(
        "security.block_link", None, ("link",), (), None, "medium",
        description="bloquer directement un lien ou domaine précis via AutoMod strict",
    ),
    "economy.balance": ActionSpec(
        "economy.balance", "balance", (), ("target",), "member", "low",
        description="afficher le solde d'un membre",
    ),
    "economy.shop": ActionSpec(
        "economy.shop", "shop", (), (), None, "low",
        description="ouvrir la boutique du serveur",
    ),
    "levels.leaderboard": ActionSpec(
        "levels.leaderboard", "classement", (), (), None, "low",
        description="afficher le classement des niveaux",
    ),
    "server.info": ActionSpec(
        "server.info", "serverinfo", (), (), None, "low",
        description="afficher les informations du serveur",
    ),
    "tickets.open": ActionSpec(
        "tickets.open", "ticket", (), (), None, "low",
        description="ouvrir/créer un ticket",
    ),
    "tickets.grant_access": ActionSpec(
        "tickets.grant_access", None, ("role",), (), None, "high", True,
        description="donner à un rôle l'accès aux tickets existants et futurs du serveur",
    ),
    # Actions Discord natives : elles ne passent pas par une commande +, mais restent
    # strictement bornées à ce registre et seront exécutées avec vérifications de
    # permissions + hiérarchie dans cogs.ai.
    "voice.join": ActionSpec(
        "voice.join", None, (), (), None, "low",
        description="rejoindre le salon vocal actuel de l'utilisateur",
    ),
    "voice.leave": ActionSpec(
        "voice.leave", None, (), (), None, "low",
        description="quitter le salon vocal actuel du bot",
    ),
    "music.play": ActionSpec(
        "music.play", "play", ("query",), (), None, "low",
        description="jouer immédiatement un titre, artiste, playlist ou lien demandé",
    ),
    "music.pause": ActionSpec(
        "music.pause", "music pause", (), (), None, "low",
        description="mettre la musique en pause",
    ),
    "music.resume": ActionSpec(
        "music.resume", "music resume", (), (), None, "low",
        description="reprendre la musique",
    ),
    "music.skip": ActionSpec(
        "music.skip", "music skip", (), (), None, "low",
        description="passer au titre suivant",
    ),
    "music.previous": ActionSpec(
        "music.previous", "music previous", (), (), None, "low",
        description="revenir au titre précédent",
    ),
    "music.stop": ActionSpec(
        "music.stop", "music stop", (), (), None, "low",
        description="arrêter la musique et vider la file",
    ),
    "music.queue": ActionSpec(
        "music.queue", "music queue", (), (), None, "low",
        description="afficher la file d'attente musicale",
    ),
    "music.nowplaying": ActionSpec(
        "music.nowplaying", "music nowplaying", (), (), None, "low",
        description="afficher le titre actuellement joué",
    ),
    "music.shuffle": ActionSpec(
        "music.shuffle", "music shuffle", (), (), None, "low",
        description="mélanger la file d'attente",
    ),
    "music.volume": ActionSpec(
        "music.volume", "music volume", ("count",), (), None, "low",
        description="régler le volume de la musique entre 0 et 100",
    ),
    "channel.create_voice": ActionSpec(
        "channel.create_voice", None, ("name",), ("category",), None, "medium",
        description="créer un salon vocal",
    ),
    "channel.create_text": ActionSpec(
        "channel.create_text", None, ("name",), ("category",), None, "medium",
        description="créer un salon textuel",
    ),
    "server.rename": ActionSpec(
        "server.rename", None, ("name",), (), None, "medium",
        description="renommer le serveur Discord",
    ),
    "channel.rename": ActionSpec(
        "channel.rename", None, ("channel", "name"), (), None, "medium",
        description="renommer un salon existant",
    ),
    "category.create": ActionSpec(
        "category.create", None, ("name",), (), None, "medium",
        description="créer une catégorie Discord",
    ),
    "category.restrict_role": ActionSpec(
        "category.restrict_role", None, ("category", "role"), (), None, "high", True,
        description="rendre une catégorie privée et l'autoriser uniquement à un rôle",
    ),
    "role.create": ActionSpec(
        "role.create", None, ("name",), ("color",), None, "medium",
        description="créer un rôle",
    ),
    "role.rename": ActionSpec(
        "role.rename", None, ("role", "name"), (), None, "medium",
        description="renommer un rôle",
    ),
    "role.color": ActionSpec(
        "role.color", None, ("role", "color"), (), None, "medium",
        description="modifier la couleur d'un rôle",
    ),
    "role.give": ActionSpec(
        "role.give", None, ("target", "role"), (), "member", "medium",
        description="donner un rôle à un membre",
    ),
    "role.remove": ActionSpec(
        "role.remove", None, ("target", "role"), (), "member", "medium",
        description="retirer un rôle à un membre",
    ),
    "message.send": ActionSpec(
        "message.send", None, ("channel", "text"), (), None, "medium",
        description="envoyer un message dans un salon textuel",
    ),
    "embed.send": ActionSpec(
        "embed.send", None, ("text",), (
            "channel", "title", "count", "mention_everyone", "color", "image",
            "thumbnail", "footer", "fields", "button_label", "button_url",
        ), None, "medium",
        description="envoyer un embed riche (titre, texte, couleur, image, miniature, footer, champs, bouton, salon et mention)",
    ),
    # 22/11/2026 : « mp moi ». Vers soi-même : tout le monde. Vers un autre
    # membre : le staff seulement (Modérer les membres), voir cogs/ai.py.
    "member.dm": ActionSpec(
        "member.dm", None, (), ("target", "text"), "member", "medium",
        description="envoyer un message privé à l'auteur (« mp moi ») ou, pour le staff, à un membre",
    ),
    # 23/11/2026 : « @ un mec au hasard », « vzi @ vortex ». Ouvert à tous mais
    # limité (voir cogs/ai.py) : un seul membre, une demande par minute.
    "member.ping": ActionSpec(
        "member.ping", None, (), ("target",), "member", "medium",
        description="mentionner (ping) un membre précis, ou un membre au hasard",
    ),
    "member.nickname": ActionSpec(
        "member.nickname", None, ("target", "nickname"), (), "member", "medium",
        description="modifier le pseudo serveur d'un membre",
    ),
    "member.move_voice": ActionSpec(
        "member.move_voice", None, ("target", "channel"), (), "member", "medium",
        description="déplacer un membre vers un salon vocal",
    ),
    # 03/11/2026 — gestes courants passés par les VRAIES commandes (mêmes
    # permissions, mêmes logs) : « verrouille le salon », « mode lent 10s »…
    "channel.lock": ActionSpec(
        "channel.lock", "lock", (), ("reason",), None, "medium",
        description="verrouiller le salon actuel",
    ),
    "channel.unlock": ActionSpec(
        "channel.unlock", "unlock", (), (), None, "medium",
        description="déverrouiller le salon actuel",
    ),
    "channel.slowmode": ActionSpec(
        "channel.slowmode", "slowmode", ("duration",), (), None, "medium",
        description="régler le mode lent du salon actuel (0 pour le couper)",
    ),
    "config.prefix": ActionSpec(
        "config.prefix", "setprefix", ("prefix",), (), None, "medium",
        description="changer le préfixe des commandes du serveur",
    ),
    # Touche tout le serveur : confirmation obligatoire.
    "role.mass": ActionSpec(
        "role.mass", "massrole", ("mode", "role"), (), None, "high", True,
        description="donner ou retirer un rôle à tous les membres humains",
    ),
}

# Synonymes déterministes : le modèle reste le repli, pas le seul moyen de comprendre.
_INTENT_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("config.logs.auto", ("configure les logs", "configure mes logs", "configurer les logs", "setup des logs", "setup logs")),
    ("desktop.open_app", ("ouvre roblox", "lance roblox", "ouvre minecraft", "lance minecraft", "ouvre discord", "lance discord")),
    ("moderation.unban", ("unban", "deban", "déban", "debannis", "débannis", "debannir", "débannir")),
    ("moderation.tempban", ("tempban", "ban temporaire", "bannissement temporaire", "bannis temporairement")),
    ("moderation.unmute", ("unmute", "demute", "démute", "enleve le mute", "retire le mute", "enlève le mute")),
    ("moderation.mute", ("mute", "mut ", "mets en mute", "mettre en mute", "timeout")),
    ("moderation.warn", ("warn", "avertis", "avertir", "avertissement")),
    ("moderation.kick", ("kick", "expulse", "expulser")),
    ("moderation.ban", ("ban ", "bannis", "bannir", "vire ", "virer ")),
    ("moderation.purge", ("purge", "clear", "supprime les", "efface les")),
    ("moderation.history", ("sanctions de", "historique de sanctions", "dossier de sanctions")),
    ("moderation.warnings", ("avertissements de", "warnings de")),
    ("navigation.dashboard", ("dashboard", "dashbord", "dash board", "tableau de bord")),
    ("navigation.help", ("ouvre help", "affiche help", "montre help", "aide", "commandes")),
    ("navigation.setup", ("ouvre setup", "affiche setup", "montre setup", "configuration", "parametres", "paramètres")),
    ("economy.balance", ("balance", "solde", "argent de")),
    ("economy.shop", ("boutique", "shop")),
    ("levels.leaderboard", ("classement des niveaux", "leaderboard niveaux", "top niveaux")),
    ("server.info", ("infos du serveur", "information du serveur", "server info", "serverinfo")),
    ("tickets.open", ("cree un ticket", "crée un ticket", "ouvre un ticket", "ticket support")),
)

_NUMBER_WORDS = {
    "zero": 0, "zéro": 0, "un": 1, "une": 1, "deux": 2, "trois": 3,
    "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9,
    "dix": 10, "onze": 11, "douze": 12, "treize": 13, "quatorze": 14,
    "quinze": 15, "seize": 16, "vingt": 20, "trente": 30,
}

_DURATION_UNITS = {
    "s": "s", "sec": "s", "seconde": "s", "secondes": "s",
    "m": "m", "min": "m", "minute": "m", "minutes": "m",
    "h": "h", "heure": "h", "heures": "h",
    "j": "j", "jour": "j", "jours": "j",
    "d": "j", "day": "j", "days": "j",
    "semaine": "j", "semaines": "j", "week": "j", "weeks": "j",
}


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _number(value: str) -> int | None:
    raw = normalize_text(value)
    if raw.isdigit():
        return int(raw)
    return _NUMBER_WORDS.get(raw)


def normalize_duration(value: str | None) -> str | None:
    """Convertit les formes naturelles vers le format déjà compris par helpers.parse_duration."""
    if not value:
        return None
    raw = normalize_text(value).strip(" .,;:")
    if raw in {"une semaine", "1 semaine", "un week", "1 week"}:
        return "7j"
    compact = re.search(r"\b(\d{1,4})\s*([smhjd])\b", raw)
    if compact:
        return f"{int(compact.group(1))}{_DURATION_UNITS[compact.group(2)]}"
    match = re.search(
        r"\b(\d{1,4}|zero|un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|"
        r"onze|douze|treize|quatorze|quinze|seize|vingt|trente)\s*"
        r"(secondes?|secs?|minutes?|mins?|heures?|jours?|semaines?|weeks?|days?)\b",
        raw,
    )
    if not match:
        return None
    amount = _number(match.group(1))
    unit = _DURATION_UNITS.get(normalize_text(match.group(2)).rstrip())
    if amount is None or unit is None:
        # formes plurielles non listées après normalisation
        u = normalize_text(match.group(2))
        if u.startswith("semaine") or u.startswith("week"):
            unit = "j"
        elif u.startswith("heure"):
            unit = "h"
        elif u.startswith("minute") or u.startswith("min"):
            unit = "m"
        elif u.startswith("seconde") or u.startswith("sec"):
            unit = "s"
        elif u.startswith("jour") or u.startswith("day"):
            unit = "j"
    if amount is None or unit is None:
        return None
    if normalize_text(match.group(2)).startswith(("semaine", "week")):
        amount *= 7
    return f"{amount}{unit}"


def _extract_reason(question: str) -> str | None:
    match = re.search(r"\b(?:pour|parce\s+qu['’]?(?:il|elle)?|raison\s*[:=-]?)\s+(.+)$", question, re.IGNORECASE)
    if not match:
        return None
    reason = match.group(1).strip(" .,:;-")
    return reason[:500] or None


def _extract_count(question: str) -> int | None:
    match = re.search(r"\b(\d{1,3})\s+(?:derniers?\s+)?messages?\b", normalize_text(question))
    if not match:
        return None
    return max(1, min(int(match.group(1)), 100))


def _extract_link_or_domain(question: str) -> str | None:
    match = re.search(
        r"\b(?:https?|hxxps?)://[^\s<]+|\bwww\.[^\s<]+|(?<![\w@])(?:[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?\.)+[a-z]{2,24}\b",
        str(question or ""),
        re.IGNORECASE,
    )
    if not match:
        return None
    return match.group(0).strip(" .,;!?)(")[:300]


def _extract_embed_request(question: str) -> ParsedAction | None:
    normalized = normalize_text(question)
    if "embed" not in normalized and "embeds" not in normalized:
        return None
    if not re.search(r"\b(?:mets?|met|envoie|envoye|send|publie|poste|cree|crée)\b", normalized):
        return None

    slots: dict[str, Any] = {}

    channel_match = re.search(r"(?:dans|sur|vers)\s+(<#\d{15,22}>|#[A-Za-z0-9_-]{1,100})", question, re.IGNORECASE)
    if channel_match:
        slots["channel"] = channel_match.group(1)

    count = _extract_count(question)
    if count is None:
        number_match = re.search(r"\b(\d{1,3})\b", question)
        if number_match:
            count = max(1, min(int(number_match.group(1)), 100))
    if count is not None:
        slots["count"] = count

    title_match = re.search(
        r"\btitre\s*[:=-]\s*(.+?)(?=\s+\b(?:description|texte|message|couleur|image|miniature|thumbnail|footer|pied|champ|bouton|dans|sur)\b|$)",
        question,
        re.IGNORECASE,
    )
    if title_match:
        slots["title"] = title_match.group(1).strip(" .,:;!-")[:256]

    color_match = re.search(
        r"\bcouleur\s*[:=-]?\s*(#[0-9a-fA-F]{6}|[A-Za-zÀ-ÿ]{3,30})\b",
        question,
        re.IGNORECASE,
    )
    if color_match:
        slots["color"] = color_match.group(1)[:40]

    thumb_match = re.search(
        r"\b(?:miniature|thumbnail)\s*[:=-]?\s*(https?://[^\s<]+)",
        question,
        re.IGNORECASE,
    )
    if thumb_match:
        slots["thumbnail"] = thumb_match.group(1).strip(" .,:;!?)(>")[:500]

    image_match = re.search(
        r"\bimage\s*[:=-]?\s*(https?://[^\s<]+)",
        question,
        re.IGNORECASE,
    )
    if image_match:
        slots["image"] = image_match.group(1).strip(" .,:;!?)(>")[:500]

    footer_match = re.search(
        r"\b(?:footer|pied\s+de\s+page)\s*[:=-]\s*(.+?)(?=\s+\b(?:champ|bouton|dans|sur|couleur|image|miniature|thumbnail)\b|$)",
        question,
        re.IGNORECASE,
    )
    if footer_match:
        slots["footer"] = footer_match.group(1).strip(" .,:;!-")[:2048]

    fields: list[dict[str, Any]] = []
    for match in re.finditer(
        r"\bchamp\s+([^:;]{1,100})\s*:\s*([^;]{1,1000})(?=\s*;|$)",
        question,
        re.IGNORECASE,
    ):
        fields.append({
            "name": match.group(1).strip()[:256],
            "value": match.group(2).strip()[:1024],
            "inline": False,
        })
        if len(fields) >= 10:
            break
    if fields:
        slots["fields"] = fields

    button_match = re.search(
        r"\bbouton\s+(.+?)\s*[:=-]?\s*(https?://[^\s<]+)",
        question,
        re.IGNORECASE,
    )
    if button_match:
        slots["button_label"] = button_match.group(1).strip(" .,:;!-")[:80] or "Ouvrir"
        slots["button_url"] = button_match.group(2).strip(" .,:;!?)(>")[:500]

    description_match = re.search(
        r"\b(?:description|texte|message)\s*[:=-]\s*(.+?)(?=\s+\b(?:titre|couleur|image|miniature|thumbnail|footer|pied|champ|bouton|dans|sur)\b|$)",
        question,
        re.IGNORECASE,
    )
    text = description_match.group(1).strip(" .,:;!-")[:4000] if description_match else None

    if text is None:
        content_match = re.search(
            r"\b(?:embed|embeds?)\s+(?:avec|qui dit|contenant|texte|message)?\s*(.+?)(?:\s+(?:dans|sur)\s+(?:<#\d{15,22}>|#[A-Za-z0-9_-]{1,100})\s*)?$",
            question,
            re.IGNORECASE,
        )
        if content_match:
            candidate = content_match.group(1).strip(" .,:;!-")
            candidate = re.sub(r"\b(?:avec|et)\s*@(?:everyone|here)\b", "", candidate, flags=re.IGNORECASE).strip(" .,:;!-")
            if candidate and normalize_text(candidate) not in {"un", "une", "avec"}:
                text = candidate[:4000]

    if text is None and count is not None:
        text = str(count)
    if text is None:
        text = "Message"
    slots["text"] = text

    if "@everyone" in question or "@here" in question:
        slots["mention_everyone"] = "true"
    return ParsedAction("embed.send", slots, 99, "local")


def _extract_target(question: str) -> str | None:
    mention = re.search(r"<@!?(\d{15,22})>", question)
    if mention:
        return mention.group(0)
    # Formulations fréquentes où la cible se place après le verbe.
    patterns = (
        # Les formes composées passent AVANT le verbe générique : dans
        # « mets Tomioka en mute pendant 10h », le mot suivant « mute » est
        # « pendant », pas la cible.
        r"\bmets\s+@?([^\s,;]+)\s+en\s+(?:mute|timeout)",
        r"\b(?:enl[eè]ve|retire)\s+le\s+(?:mute|timeout)\s+(?:de|du|d['’])\s*@?([^\s,;]+)",
        r"\b(?:tempban|ban\s+temporaire|bannis\s+temporairement|bannir\s+temporairement)\s+@?([^\s,;]+)",
        r"\b(?:unmute|demute|démute)\s+@?([^\s,;]+)",
        r"\b(?:ban|bannis|bannir|warn|avertis|avertir|mute|mut|kick|expulse|vire)\s+@?([^\s,;]+)",
        r"\b(?:sanctions|avertissements|warnings)\s+(?:de|du|d['’])\s*@?([^\s,;]+)",
        r"\b(?:solde|balance|argent)\s+(?:de|du|d['’])\s*@?([^\s,;]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, question, re.IGNORECASE)
        if match:
            value = match.group(1).strip(" .,:;!?")
            if value and normalize_text(value) not in {"moi", "me", "mon"}:
                return value
    return None


def _toggle_state(normalized: str) -> str | None:
    if re.search(r"\b(desactive|desactiver|désactive|désactiver|coupe|eteins|éteins|off)\b", normalized):
        return "off"
    if re.search(r"\b(active|activer|allume|on)\b", normalized):
        return "on"
    return None


def _security_toggle_intent(normalized: str) -> tuple[str, str] | None:
    """Comprend aussi l'objectif demandé, pas seulement les mots « on/off ».

    Exemple réel : « censure tous les liens du serv » signifie clairement activer
    l'anti-liens. Avant, le routeur ne voyait aucun mot "active/on" et laissait l'IA
    répondre avec une commande à taper au lieu d'exécuter l'action.
    """
    families = (
        ("security.immunity", ("immunite", "immunity")),
        ("security.antispam", ("anti spam", "antispam", "spam")),
        ("security.antilink", ("anti lien", "antilink", "liens", "lien", "links", "link")),
        ("security.antiinvite", ("anti invite", "antiinvite", "invitations discord", "invites discord")),
        ("security.antiraid", ("anti raid", "antiraid", "raid")),
        ("security.antinuke", ("anti nuke", "antinuke", "nuke")),
    )
    intent = next(
        (candidate for candidate, tokens in families if any(token in normalized for token in tokens)),
        None,
    )
    if intent is None:
        return None

    state = _toggle_state(normalized)
    if state is None:
        # Verbes qui expriment directement l'effet souhaité.
        if re.search(
            r"\b(?:bloque|bloquer|bloc|censure|censurer|interdit|interdire|filtre|filtrer|"
            r"empeche|empêche|empecher|empêcher|protege|protège|proteger|protéger|"
            r"supprime|supprimer|retire|retirer)\b",
            normalized,
        ):
            state = "on"
        elif re.search(
            r"\b(?:autorise|autoriser|permet|permettre|debloque|débloque|debloquer|débloquer|"
            r"laisse passer|laisser passer|accepte|accepter)\b",
            normalized,
        ):
            state = "off"

    if intent == "security.antilink" and state == "on":
        if re.search(
            r"\b(?:tout|tous|toute|toutes|absolument|partout|strict|aucun|meme|même)\b",
            normalized,
        ):
            intent = "security.antilink_strict"

    return (intent, state) if state is not None else None


def _extract_log_route(question: str, normalized: str) -> ParsedAction | None:
    if "log" not in normalized and "journal" not in normalized:
        return None
    categories = (
        ("moderation", ("moderation", "mod", "sanction")),
        ("messages", ("messages", "message")),
        ("members", ("membres", "member", "arrivees", "departs", "join", "leave")),
        ("voice", ("vocal", "voice", "voc", "vc")),
        ("tickets", ("tickets", "ticket", "support")),
        ("channels", ("salons", "channels", "channel")),
        ("roles", ("roles", "rôles", "role")),
        ("automod", ("automod", "auto mod")),
        ("spam", ("spam", "anti spam", "antispam")),
        ("raid", ("raid", "anti raid", "antiraid")),
        ("server", ("serveur", "server", "guild")),
        ("resources", ("ressources", "resources", "invites", "emoji")),
        ("files", ("fichiers", "files", "uploads")),
        ("soundboard", ("soundboard", "sons")),
    )
    category = None
    for key, words in categories:
        if any(normalize_text(word) in normalized for word in words):
            category = key
            break
    if category is None:
        return None

    channel = None
    mention = re.search(r"<#(\d{15,22})>", question)
    if mention:
        channel = mention.group(0)
    else:
        named = re.search(r"(?:dans|sur|vers)\s+#([A-Za-z0-9_-]{1,100})", question, re.IGNORECASE)
        if named:
            channel = "#" + named.group(1)
    if channel is None:
        return None
    return ParsedAction(
        intent="config.logs.route",
        slots={"log_category": category, "channel": channel},
        confidence=99,
        source="local",
    )


def is_bare_action_candidate(text: str) -> bool:
    """Vrai uniquement pour une instruction autonome, pas pour une discussion ordinaire.

    Permet les formes demandées comme « ban Tomioka » sans transformer chaque phrase
    contenant le mot "ban" en commande. Le classifieur IA large reste réservé aux
    messages explicitement adressés à SentriX.
    """
    normalized = normalize_text(text).strip()
    if not normalized or len(normalized) > 500:
        return False
    gate = re.sub(r"[-_’']+", " ", normalized)
    gate = re.sub(r"\s+", " ", gate).strip()
    strong_starts = (
        "ban ", "bannis ", "bannir ", "vire ", "tempban ", "ban temporaire ",
        "warn ", "avertis ", "mute ", "mut ", "mets ", "unmute ", "demute ",
        "kick ", "expulse ", "purge ", "clear ", "supprime les ", "efface les ",
        "ouvre setup", "ouvre moi setup", "ouvre help", "ouvre moi help",
        "montre help", "affiche help",
        "donne moi le dashboard", "donne le dashboard", "dashboard",
        "active l anti", "active anti", "desactive l anti", "desactive anti",
        "bloque ", "censure ", "interdit ", "interdis ", "filtre ", "empeche ", "empêche ",
        "protege ", "protège ", "autorise ", "permet ", "debloque ", "débloque ",
        "censure ce lien", "censure le lien", "bloque ce lien", "bloque le lien",
        "configure les logs", "configure mes logs", "mets les logs",
        "rejoins le vocal", "rejoint le vocal", "rejoin le vocal", "regoin une voc", "reg une voc",
        "quitte le vocal", "joue ", "jouer ", "play ", "mets la musique", "met la musique",
        "mets le son", "met le son", "lance la musique", "pause la musique", "reprends la musique",
        "passe la musique", "skip ", "arrete la musique", "arrête la musique", "volume ",
        "cree une voc", "crée une voc", "cree un salon vocal", "crée un salon vocal",
        "cree un salon textuel", "crée un salon textuel", "cree un role", "crée un role",
        "cree une categorie", "crée une catégorie", "crée une categorie",
        "donne acces aux tickets", "donne l acces aux tickets", "ajoute acces aux tickets",
        "mets un embed", "met un embed", "envoie un embed", "cree un embed", "crée un embed",
    )
    return any(gate.startswith(prefix) for prefix in strong_starts)


def looks_action_request(text: str) -> bool:
    """Détecte une vraie demande d'action sans envoyer chaque conversation au routeur IA.

    Les questions explicatives ("comment créer un rôle ?", "c'est quoi un ban ?") restent
    des conversations normales. Les formulations impératives/polies ("tu peux bannir X",
    "stp configure les logs", "je veux que tu crées...") passent au moteur d'actions.
    """
    normalized = normalize_text(text).strip()
    if not normalized or len(normalized) > 1800:
        return False
    if is_bare_action_candidate(normalized):
        return True
    # 22/11/2026 (revue Codex, PR #712) : « mp moi » et « non je veux que tu crées
    # le rôle Ping live » étaient reconnus par le parseur, mais cette porte, en
    # amont, les renvoyait à la conversation : ils n'atteignaient jamais le
    # parseur. Ces deux reconnaissances sont locales, déterministes et gardées
    # contre les questions : si elles reconnaissent la phrase, c'est une demande.
    if _message_prive(text) is not None or _creation(text) is not None or _ping(text) is not None \
            or _role_pour_moi(text) is not None:
        return True

    # Une question de connaissance ne doit jamais devenir une action par accident.
    if re.match(
        r"^(?:comment|pourquoi|c[' ]?est quoi|qu[' ]?est ce que|que veut dire|"
        r"explique|tu sais|sais tu|est ce que tu sais)\b",
        normalized,
    ):
        return False

    polite = bool(re.match(
        r"^(?:stp\s+|svp\s+|s il te plait\s+|tu peux\s+|peux tu\s+|"
        r"est ce que tu peux\s+|je veux que tu\s+|j aimerais que tu\s+|"
        r"vas y\s+|go\s+)",
        normalized,
    ))
    action_verb = re.search(
        r"\b(?:fais|fait|execute|exécute|utilise|ban|bannis|bannir|tempban|warn|"
        r"avertis|mute|unmute|kick|expulse|clear|purge|supprime|efface|cree|creer|"
        r"crée|créer|ajoute|retire|enleve|renomme|renommer|rename|configure|active|desactive|bloque|"
        r"censure|interdit|autorise|rejoint|quitte|connecte|deconnecte|joue|play|"
        r"pause|skip|stop|mets|met|envoie|publie|donne|deplace|change|ouvre|lance|"
        r"ferme|lock|unlock|cache|affiche|montre|verrouille|deverrouille|rouvre|slowmode|mode lent)\b",
        normalized,
    )
    if not action_verb:
        return False

    direct = bool(re.match(
        r"^(?:fais|fait|execute|exécute|utilise|cree|creer|crée|créer|ajoute|"
        r"retire|enleve|renomme|renommer|rename|configure|mets|met|envoie|publie|donne|change|ouvre|"
        r"lance|ferme|active|desactive|bloque|censure|autorise|verrouille|deverrouille|rouvre|"
        r"lock|unlock|slowmode|mode lent)\b",
        normalized,
    ))
    # Une instruction directe ou une formulation polie explicite passe au routeur.
    return direct or (polite and action_verb.start() <= 80)


# 22/11/2026 : « je veux que tu crées le rôle Ping live » — SentriX répondait
# qu'il ne pouvait pas, alors que l'action role.create existe. Les trois motifs
# de création exigeaient la phrase exacte « crée un rôle X » : « crée LE rôle »,
# « crée LA catégorie », « crée-MOI un salon », « ajoute un salon » ou une phrase
# qui ne commence pas par le verbe ne déclenchaient rien. Et le nom était pris
# dans le texte normalisé : « Ping live » devenait « ping live ».
_VERBE_CREATION = r"(?:cr[ée]{1,2}[ée]?r?|creer|cree|ajoute[rz]?|fais|fait|faire|fabrique|make|create)"
_TEMPS_PASSE = re.compile(
    r"(?:\b(?:as|a|avez|ai|t'?as|j'?ai|deja|déjà|tu\s+avais|il\s+a)\s+)$", re.IGNORECASE,
)
_CREATION_RE = re.compile(
    rf"\b{_VERBE_CREATION}(?:[\s-]+(?:moi|nous|-moi))?\s+"
    r"(?:(?:un|une|le|la|les|l['’]|des|du|mon|ma|nouveau|nouvelle)\s*)*"
    r"(?P<genre>r[oô]le|cat[ée]gorie|category|salon|channel|vocal|vocale|voc|voice|textuel|texte|text)\b"
    r"(?:\s+(?P<sous>vocal|vocale|voc|voice|textuel|texte|text|écrit|ecrit))?"
    r"(?P<reste>.*)$",
    re.IGNORECASE,
)
_COULEURS_ROLE = (
    "rouge", "red", "bleu", "blue", "vert", "green", "jaune", "yellow", "orange", "violet", "purple",
    "rose", "pink", "turquoise", "teal", "gris", "grey", "gray", "noir", "black", "blanc", "white",
    "marron", "brown", "blurple", "or", "gold", "cyan",
)


def _nom_cree(reste: str) -> str:
    reste = re.sub(r"^\s*(?:appel[ée]e?|nomm[ée]e?|qui\s+s['’]appelle|intitul[ée]e?|:|=)\s*", "", reste, flags=re.IGNORECASE)
    # « … Ping live pas give », « … mais pas le donner » : la négation n'est pas le nom.
    reste = re.split(r"\s+(?:et\s+|mais\s+)?(?:pas|ne\s+le|ne\s+la)\b", reste, maxsplit=1, flags=re.IGNORECASE)[0]
    reste = re.sub(r"\s+(?:stp|svp|s'?il\s+te\s+pla[iî]t|merci|please|pls)\b.*$", "", reste, flags=re.IGNORECASE)
    return reste.strip().strip("«»\"'“”‘’`").strip(" .,:;!?-")


def _creation(question: str) -> "ParsedAction | None":
    match = _CREATION_RE.search(question)
    if match is None or _TEMPS_PASSE.search(question[: match.start()]):
        return None
    avant = normalize_text(question[: match.start()])
    # Une question n'est pas une demande : « comment créer un rôle ? », « c'est
    # quoi une catégorie », « est-ce que JE peux créer un salon ? ». Une demande
    # polite (« est-ce que TU peux créer… ») reste une demande.
    if re.search(
        r"\b(?:comment|pourquoi|c est quoi|qu est ce|a quoi sert|je peux|on peut|peut on|"
        r"je pourrais|on pourrait|doit on|faut il|il faut)\b",
        avant,
    ):
        return None
    verbe = normalize_text(match.group(0).split()[0])
    verbe_creation = verbe
    # « fais/fait » est trop courant (« ça fait un salon de trop », « il fait un
    # role play ») : il ne vaut création qu'en tête de phrase, ou après une
    # formule de politesse.
    if verbe.startswith(("fai", "make")) and re.sub(
        r"\b(?:stp|svp|s il te plait|tu peux|peux tu|je veux que tu|vas y|go|oui|non|et|alors)\b", "", avant,
    ).strip():
        return None
    genre = normalize_text(match.group("genre"))
    sous = normalize_text(match.group("sous") or "")
    reste = match.group("reste") or ""
    slots: dict[str, Any] = {}

    if genre in {"role"}:
        # « ajoute le rôle VIP à @bob » / « … à tout le monde » : c'est DONNER un
        # rôle existant (role.give, role.mass), pas en créer un.
        if re.search(r"\s(?:a|à|au|aux)\s+(?:@|<@|tout|tous|toutes|chaque|everyone)", reste, re.IGNORECASE):
            return None
        # Revue Codex (PR #712) : « ajoute le rôle VIP à Bob » ou « … à 1234… »,
        # sans mention, est aussi un don ; le résolveur de role.give comprend les
        # noms et les identifiants.
        if verbe_creation.startswith("ajout") and re.search(r"\s(?:a|à|au|aux)\s+\S", reste, re.IGNORECASE):
            return None
        nom = _nom_cree(reste)
        mots = nom.split()
        if len(mots) >= 2 and normalize_text(mots[-1]) in _COULEURS_ROLE:
            slots["color"] = mots[-1]
            nom = " ".join(mots[:-1])
        elif re.search(r"\s#?[0-9a-fA-F]{6}$", nom):
            nom, couleur = nom.rsplit(maxsplit=1)
            slots["color"] = couleur
        if nom:
            slots["name"] = nom[:100]
        return ParsedAction("role.create", slots, 99, "local")

    if genre in {"categorie", "category"}:
        nom = _nom_cree(reste)
        if nom:
            slots["name"] = nom[:100]
        return ParsedAction("category.create", slots, 99, "local")

    vocal = genre in {"vocal", "vocale", "voc", "voice"} or sous in {"vocal", "vocale", "voc", "voice"}
    dans = re.search(
        r"\s+(?:dans|sous|en)\s+(?:la\s+)?(?:cat[ée]gorie|category)\s+(?P<cat>.+)$", reste, re.IGNORECASE,
    )
    if dans:
        slots["category"] = _nom_cree(dans.group("cat"))[:100]
        reste = reste[: dans.start()]
    nom = _nom_cree(reste)
    if nom:
        slots["name"] = nom[:100]
    return ParsedAction("channel.create_voice" if vocal else "channel.create_text", slots, 99, "local")



# « mp moi », « dm moi », « écris-moi en privé », « viens en mp »…
_MP_MOI = re.compile(
    r"^(?:(?:stp|svp|vas[- ]y|allez|oui|ok|go)\s+)*(?:"
    r"(?:mp|dm|pv)[- ]?moi"
    r"|(?:envoie|ecris|écris|parle)[- ]?moi\s+(?:un\s+|en\s+)?(?:mp|dm|pv|message\s+priv[ée]|priv[ée])"
    r"|viens\s+(?:en\s+)?(?:mp|dm|pv|priv[ée])"
    r"|(?:tu\s+peux|peux[- ]tu|tu\s+pourrais)\s+m(?:e\s+|['’]\s*|\s+)(?:mp|dm|pv|[ée]crire\s+en\s+(?:mp|dm|priv[ée]))"
    r")\b(?P<reste>.*)$",
    re.IGNORECASE,
)
# « mp @bob : la réunion est à 20 h », « envoie un mp à @bob pour lui dire … »
_MP_AUTRUI = re.compile(
    r"^(?:(?:stp|svp)\s+)*(?:mp|dm|(?:envoie|ecris|écris)\s+(?:un\s+)?(?:mp|dm|message\s+priv[ée]|en\s+priv[ée])\s+[àa])\s+"
    r"(?P<cible><@!?\d{15,22}>|@[^\s:,]+)\s*(?:[:,-]|pour\s+(?:lui\s+)?dire|dis[- ]lui|et\s+dis[- ]lui)?\s*(?P<texte>.*)$",
    re.IGNORECASE,
)


_PING = re.compile(
    r"^(?:(?:vas[- ]?y|vzi|vzy|go|stp|svp|pls|allez|oui|ok)\s+)*"
    r"(?:(?:ping|pingue|mentionne|tag|tague|appelle)\b|@)\s*(?P<cible>.+?)\s*(?:stp|svp|pls|please|merci)?\s*[.!?]*$",
    re.IGNORECASE,
)
_PING_HASARD = re.compile(r"\b(?:au\s+hasard|random|n'?importe\s+qui|au\s+pif)\b", re.IGNORECASE)


def _ping(question: str) -> "ParsedAction | None":
    """« ping vortex », « @ un mec au hasard », « vzi @ vortex » (23/11/2026)."""
    match = _PING.match(question.strip())
    if match is None:
        return None
    cible = match.group("cible").strip()
    if _PING_HASARD.search(cible):
        return ParsedAction("member.ping", {"target": "__random__"}, 99, "local")
    cible = cible.lstrip("@").strip(" .,:;!?")
    if re.match(r"^(?:moi|me|m')\b", cible, re.IGNORECASE):
        return None  # « appelle-moi demain » n'est pas une demande de ping
    # « @everyone », « @here » ou un rôle ne sont jamais des cibles de ping.
    if not cible or normalize_text(cible) in {"everyone", "here", "tout le monde", "tous"} or cible.startswith("<@&"):
        return None
    return ParsedAction("member.ping", {"target": cible[:100]}, 99, "local")



# 01/01/2027 : « Et donne le moi », « Donne le à @Bob », « Oui donne le rôle » en réponse à
# SentriX qui venait de nommer le rôle : il redemandait « donner quoi exactement ? ».
_SUITE_ROLE = re.compile(
    r"^(?:(?:oui|ouais|ok|et|alors|vas[\s-]?y|go|bah|stp|svp|maintenant)[\s,]+)*"
    r"(?:donne|ajoute|attribue|file)[rsz]?[\s-]+"
    r"(?:(?:le|la|ce)(?:\s+r[oô]le)?[\s-]*)?(?:moi(?:[\s-]+(?:le|ce)(?:\s+r[oô]le)?)?|(?:a|à)\s+(?P<cible>\S.*?))?"
    r"(?:\s+(?:stp|svp|pls|please|merci))*[\s.!?]*$",
    re.IGNORECASE,
)


def suite_role(question: str, cite: str) -> str | None:
    """Qui reçoit le rôle que SentriX vient de nommer (``cite``) : « __self__ », un membre, « » si
    ce n'est pas dit. ``None`` si la phrase ne demande pas de donner ce rôle."""
    from .ai_image_intents import est_un_oui

    texte = str(question or "").strip()[:200]
    propose_a_lui = re.search(r"\bte\s+(?:le\s+)?donne", normalize_text(cite)) is not None
    if est_un_oui(texte) or re.fullmatch(r"(?:oui[\s,]+)?(?:je\s+)?confirm\w*[\s.!]*", texte, re.IGNORECASE):
        return "__self__" if propose_a_lui else None
    trouve = _SUITE_ROLE.match(texte)
    if trouve is None:
        return None
    if trouve["cible"]:
        return trouve["cible"].strip(" .,:;!?")[:120]
    return "__self__" if propose_a_lui or re.search(r"\bmoi\b", texte, re.IGNORECASE) else ""


#: Droit exigé, vérifié avant de poser la moindre question. 01/01/2027, demande du propriétaire :
#: tout ce qui touche aux rôles est réservé aux administrateurs.
_ADMIN = ("administrator", "Administrateur")
DROIT_REQUIS = {
    "role.create": _ADMIN, "role.rename": _ADMIN, "role.color": _ADMIN,
    "role.give": _ADMIN, "role.remove": _ADMIN, "role.mass": _ADMIN,
    "channel.create_voice": ("manage_channels", "Gérer les salons"),
    "channel.create_text": ("manage_channels", "Gérer les salons"),
    "category.create": ("manage_channels", "Gérer les salons"),
}

_REFUS = (
    "Bien tenté 😏 Il te faut la permission **{droit}** pour ça.",
    "Mdr non 😅 C'est réservé à ceux qui ont la permission **{droit}**.",
    "Demande rangée direct à la corbeille 🗑️ Reviens avec la permission **{droit}**.",
    "Même le bouton rigole 😂 Sans la permission **{droit}**, c'est mort.",
)


def refus(libelle: str) -> str:
    """Un refus net et drôle : il ne pose aucune question, sinon la personne insiste en boucle."""
    return random.choice(_REFUS).format(droit=libelle)


# « tu peux m'ajouter un rôle ? » : donner un rôle à la personne qui écrit, pas en créer un.
_ROLE_POUR_MOI = re.compile(
    r"\b(?:(?:donne|ajoute|mets?)[rsz]?\s*-?\s*moi|(?:m\s*['’e]\s*|me\s+)(?:donne|ajoute|mett?)(?:r|re|s|z)?)\s+"
    r"(?:le\s+|un\s+|une\s+)?r[oô]le\b\s*(.*)$",
    re.IGNORECASE,
)


def _role_pour_moi(question: str) -> "ParsedAction | None":
    trouve = _ROLE_POUR_MOI.search(question)
    if trouve is None or re.search(r"\b(?:comment|pourquoi|qui|quand)\b", normalize_text(question[: trouve.start()])):
        return None
    role = trouve.group(1).strip(" .,:;!?")
    if normalize_text(role) in {"", "stp", "svp", "s il te plait", "s'il te plait", "s il vous plait"}:
        role = ""
    slots = {"target": "__self__"}
    if role:
        slots["role"] = role.lstrip("@") if not role.startswith("<@&") else role
    return ParsedAction("role.give", slots, 97, "local")


def _message_prive(question: str) -> "ParsedAction | None":
    texte = question.strip()
    moi = _MP_MOI.match(texte)
    if moi:
        reste = moi.group("reste").strip(" .,:;!?-")
        # Cible explicite : sans elle, la résolution prendrait une mention ou le
        # message auquel on répond, et écrirait à quelqu'un d'autre.
        slots: dict[str, Any] = {"target": "__self__"}
        if reste and not re.fullmatch(r"(?:stp|svp|s'?il\s+te\s+pla[iî]t|please|pls|stp\s+merci)", reste, re.IGNORECASE):
            slots["text"] = reste[:1500]
        return ParsedAction("member.dm", slots, 99, "local")
    autrui = _MP_AUTRUI.match(texte)
    if autrui:
        slots = {"target": autrui.group("cible").strip()}
        message = autrui.group("texte").strip()
        if message:
            slots["text"] = message[:1500]
        return ParsedAction("member.dm", slots, 99, "local")
    return None



def _gestes_courants(question: str, normalized: str) -> ParsedAction | None:
    """Salon (verrouiller, mode lent), préfixe et rôle pour tous (03/11/2026)."""
    if re.search(r"\b(?:deverrouille|unlock|rouvre)\b(?:\s+(?:le|ce|du))?\s+(?:salon|channel)\b", normalized):
        return ParsedAction("channel.unlock", {}, 98, "local")
    if re.search(r"\b(?:verrouille|lock|ferme)\b(?:\s+(?:le|ce|du))?\s+(?:salon|channel)\b", normalized):
        slots: dict[str, Any] = {}
        reason = _extract_reason(question)
        # « lock le salon » : « le » n'est pas une raison ; seule une raison
        # introduite (« pour … », « raison : … ») est gardée.
        if reason and re.search(r"\b(?:pour|raison|car|parce)\b", normalized):
            slots["reason"] = reason
        return ParsedAction("channel.lock", slots, 98, "local")
    if re.search(r"\b(?:slowmode|slow mode|mode lent)\b", normalized):
        if re.search(r"\b(?:enleve|retire|coupe|desactive|off|stop)\b", normalized):
            return ParsedAction("channel.slowmode", {"duration": "0"}, 98, "local")
        duree = normalize_duration(question)
        return ParsedAction("channel.slowmode", {"duration": duree} if duree else {}, 97, "local")
    prefixe = re.search(
        r"\b(?:change|mets?|modifie|passe|definis?|set)\b.*?\bpr[eé]fix(?:e)?\b\s*(?:en|a|à|par|sur|to|:|=)?\s*([^\s\w]{1,2}|\S{1,5})\s*$",
        question, re.IGNORECASE,
    )
    if prefixe and not prefixe.group(1).casefold() in {"le", "la", "du", "de"}:
        return ParsedAction("config.prefix", {"prefix": prefixe.group(1).strip("«»\"'")}, 97, "local")
    masse = re.search(
        r"\b(donne|ajoute|mets?|retire|enleve|enlève)\s+(?:le\s+)?r[oô]le\s+(.+?)\s+(?:a|à)\s+(?:tout le monde|tous les membres|tout le serveur)\b",
        question, re.IGNORECASE,
    )
    if masse:
        mode = "add" if normalize_text(masse.group(1)) in {"donne", "ajoute", "mets", "met"} else "del"
        role = masse.group(2).strip(" .,:;!")
        if not role.startswith("<@&"):
            role = role.lstrip("@")  # « @Membre » tapé sans mention réelle
        return ParsedAction("role.mass", {"mode": mode, "role": role}, 97, "local")
    return None


#: Fautes et abréviations courantes de « supprime » (« sup les lien », « suprime tout »).
_SUPPRIME_ABREGE = re.compile(r"\b(?:sup|supp|suppr|suprime|suprimer|supprimme|suprimme|suprimes|suprimez)\b")
#: « les liens qui sont dans le serveur », « les messages avec des liens » : des
#: messages EXISTANTS, pas un réglage pour l'avenir.
_LIENS_VERBE = re.compile(r"\b(?:supprime|supprimer|efface|effacer|enleve|enlever|nettoie|nettoyer|vire|virer)\b")
_LIENS_MOT = re.compile(r"\b(?:lien|liens|link|links)\b")
_LIENS_EXISTANTS_CONTEXTE = re.compile(
    r"\b(?:qui sont|qui son|qu il y a|presents?|existants?|messages?|deja|partout|"
    r"(?:dans|de|du) (?:le |ce |se |du )?(?:serv|serveur|salon))\b"
)


class _LiensExistants:
    """Verbe de suppression + mot « lien » + indice de messages EXISTANTS."""

    @staticmethod
    def search(texte: str) -> bool:
        return bool(_LIENS_VERBE.search(texte) and _LIENS_MOT.search(texte)
                    and _LIENS_EXISTANTS_CONTEXTE.search(texte))


_LIENS_EXISTANTS = _LiensExistants()


def local_parse(question: str) -> ParsedAction | None:
    normalized = normalize_text(question)
    if not normalized:
        return None
    # -------- actions Discord natives fréquentes --------
    # Les fautes usuelles sont volontairement tolérées ici : le modèle reste le repli.
    # Revue Codex (PR #735) : l'embed passe AVANT la purge des liens (son TEXTE
    # peut parler de supprimer des liens), et sur la question d'origine.
    embed_action = _extract_embed_request(question)
    if embed_action is not None:
        return embed_action

    # « sup / suprime » ne servent qu'à DÉTECTER l'intention : la question et
    # ses contenus (textes, noms, adresses) ne sont jamais réécrits.
    intention = _SUPPRIME_ABREGE.sub("supprime", normalized)
    if _LIENS_EXISTANTS.search(intention) and not _extract_link_or_domain(question):
        portee = "serveur" if re.search(r"\b(?:serv|serveur|partout|tous les salons)\b", intention) else "salon"
        emplacement = {"scope": portee}
        # Revue Codex (PR #735) : « parmi les 20 derniers messages » limite la purge.
        nombre = re.search(r"\b(\d{1,3})\b", intention)
        if nombre:
            emplacement["count"] = max(2, min(int(nombre.group(1)), 100))
        return ParsedAction("moderation.purge_links", emplacement, 99, "local")

    link = _extract_link_or_domain(question)
    if link and re.search(
        r"\b(?:censure|censurer|bloque|bloquer|interdit|interdire|filtre|filtrer|supprime|retire)\b",
        normalized,
    ) and ("lien" in normalized or "link" in normalized or link.casefold() in question.casefold()):
        return ParsedAction("security.block_link", {"link": link}, 99, "local")

    voice_words = ("vocal", "vocale", "voc", "voice", "vc")
    has_voice_word = any(re.search(rf"\b{re.escape(word)}\b", normalized) for word in voice_words)
    if has_voice_word:
        if re.search(r"\b(?:quitte|quit|leave|deco|deconnecte|déconnecte|sors?)\b", normalized):
            return ParsedAction("voice.leave", {}, confidence=99, source="local")
        if re.search(r"\b(?:rejoint|rejoins|rejoin|regoin|reg|join|viens|connecte(?:[- ]?toi)?)\b", normalized):
            return ParsedAction("voice.join", {}, confidence=99, source="local")

    prive = _message_prive(question)
    if prive is not None:
        return prive

    ping = _ping(question)
    if ping is not None:
        return ping

    pour_moi = _role_pour_moi(question)
    if pour_moi is not None:
        return pour_moi

    creation = _creation(question)
    if creation is not None:
        return creation

    renomme = re.search(
        r"\b(?:renomme[rsz]?|rename|(?:change|modifie)[rsz]?(?:\s+le\s+nom\s+du)?)\s+(?:le\s+|la\s+)?r[oô]le\s+"
        r"(.+?)\s+(?:en|to|vers|par|->|=)\s+(.+)$",
        question, re.IGNORECASE,
    )
    if renomme:
        nouveau = renomme.group(2).strip().strip("«»\"'“”‘’ ").strip(" .,;!")
        couleur = normalize_text(nouveau) in _COULEURS_ROLE or re.fullmatch(r"#?[0-9a-fA-F]{6}", nouveau)
        if nouveau and not (couleur and re.match(r"(?:change|modifie)", renomme.group(0), re.IGNORECASE)):
            return ParsedAction(
                "role.rename", {"role": renomme.group(1).strip(" .,:;!-")[:100], "name": nouveau[:100]}, 99, "local",
            )

    role_color = re.search(
        r"\b(?:mets|met|change|modifie)\s+(?:le\s+)?r[oô]le\s+(.+?)\s+(?:en|couleur)\s+(#[0-9a-fA-F]{6}|[A-Za-zÀ-ÿ]+)\b",
        question,
        re.IGNORECASE,
    )
    if role_color:
        return ParsedAction(
            "role.color",
            {"role": role_color.group(1).strip(" .,:;!-")[:100], "color": role_color.group(2)[:40]},
            99,
            "local",
        )

    role_change = re.search(
        r"\b(donne|ajoute|retire|enleve|enlève)\s+(?:(?:le|un|ce)\s+)?r[oô]le\s+(.+?)\s+(?:a|à|de)\s+(?!tou[ts]\b)@?([^\s,;]+)",
        question,
        re.IGNORECASE,
    )
    if role_change:
        verb = normalize_text(role_change.group(1))
        return ParsedAction(
            "role.remove" if verb in {"retire", "enleve"} else "role.give",
            {"role": role_change.group(2).strip(" .,:;!-")[:100], "target": role_change.group(3).strip(" .,:;!?")[:120]},
            99,
            "local",
        )

    # 06/11/2026 : « @SentriX rename le serveur en « Meta le meilleur » » donnait un
    # tutoriel au lieu de le faire.
    rename_server = re.search(
        r"\b(?:renomme[rsz]?|rename|change[rsz]?\s+(?:le\s+)?nom\s+du)\s+(?:le\s+|the\s+|mon\s+|ce\s+)?"
        r"(?:serveur|server|serv)\b\s*(?:en|vers|par|pour|to|:|=)?\s*(.+)$",
        question,
        re.IGNORECASE,
    )
    if rename_server:
        nom = rename_server.group(1).strip().strip("«»\"'“”‘’ ").strip(" .,;!")
        if nom:
            return ParsedAction("server.rename", {"name": nom[:100]}, 99, "local")

    rename_channel = re.search(
        r"\b(?:renomme|rename)\s+(<#\d{15,22}>|#[A-Za-z0-9_-]{1,100})\s+(?:en|vers)\s+(.+)$",
        question,
        re.IGNORECASE,
    )
    if rename_channel:
        return ParsedAction(
            "channel.rename",
            {"channel": rename_channel.group(1), "name": rename_channel.group(2).strip(" .,:;!-")[:100]},
            99,
            "local",
        )

    send_message = re.search(
        r"\b(?:envoie|envoye|send|ecris|écris)\s+(.+?)\s+(?:dans|sur)\s+(<#\d{15,22}>|#[A-Za-z0-9_-]{1,100})\s*$",
        question,
        re.IGNORECASE,
    )
    if send_message:
        return ParsedAction(
            "message.send",
            {"text": send_message.group(1).strip(), "channel": send_message.group(2)},
            99,
            "local",
        )

    nick = re.search(
        r"\b(?:change|mets|modifie)\s+(?:le\s+)?(?:pseudo|surnom)\s+(?:de|a|à)\s+@?([^\s,;]+)\s+(?:en|a|à)\s+(.+)$",
        question,
        re.IGNORECASE,
    )
    if nick:
        return ParsedAction(
            "member.nickname",
            {"target": nick.group(1).strip(" .,:;!?"), "nickname": nick.group(2).strip(" .,:;!-")[:32]},
            99,
            "local",
        )

    ticket_access = re.search(
        r"\b(?:donne|ajoute|accorde)\s+(?:l['’]?acc[eè]s|acc[eè]s)\s+(?:aux?|pour\s+les?)\s+tickets?\s+(?:au|a|à)\s+(?:r[oô]le\s+)?@?([^\s,;]+)",
        question,
        re.IGNORECASE,
    )
    if not ticket_access:
        ticket_access = re.search(
            r"\b(?:donne|ajoute|accorde)\s+(?:au\s+)?r[oô]le\s+(.+?)\s+(?:l['’]?acc[eè]s|acc[eè]s)\s+(?:aux?|pour\s+les?)\s+tickets?",
            question,
            re.IGNORECASE,
        )
    if ticket_access:
        return ParsedAction(
            "tickets.grant_access",
            {"role": ticket_access.group(1).strip(" .,:;!?")[:100]},
            99,
            "local",
        )

    log_route = _extract_log_route(question, normalized)
    if log_route is not None:
        return log_route

    toggle = _security_toggle_intent(normalized)
    if toggle is not None:
        intent, state = toggle
        return ParsedAction(intent=intent, slots={"state": state}, confidence=98, source="local")

    # -------- lecteur musique : fast-path déterministe --------
    # Les actions structurelles (rôles, salons, logs, pseudo...) ont déjà été testées
    # au-dessus, donc « mets le rôle X en rouge » ne peut pas être confondu avec play.
    music_context = bool(re.search(
        r"\b(?:musique|music|son|chanson|titre|morceau|track|playlist|lecture)\b",
        normalized,
    ))

    if music_context and re.search(r"\b(?:pause|mets?\s+en\s+pause)\b", normalized):
        return ParsedAction("music.pause", {}, 99, "local")
    if music_context and re.search(r"\b(?:reprend|reprends|reprendre|continue|relance)\b", normalized):
        return ParsedAction("music.resume", {}, 99, "local")
    if music_context and re.search(r"\b(?:suivant|skip|passe|zappe)\b", normalized):
        return ParsedAction("music.skip", {}, 99, "local")
    if music_context and re.search(r"\b(?:precedent|précédent|previous|retourne)\b", normalized):
        return ParsedAction("music.previous", {}, 99, "local")
    if music_context and re.search(r"\b(?:arrete|arrête|stop|coupe)\b", normalized):
        return ParsedAction("music.stop", {}, 99, "local")
    if music_context and re.search(r"\b(?:melange|mélange|shuffle)\b", normalized):
        return ParsedAction("music.shuffle", {}, 99, "local")
    volume = re.search(
        r"\b(?:volume|son)\b(?:\s+(?:de|du|la|le|musique|music|son))*\s*(?:a|à|sur)?\s*(\d{1,3})(?:\s*%)?\b",
        normalized,
    )
    if volume and music_context:
        return ParsedAction(
            "music.volume",
            {"count": max(0, min(int(volume.group(1)), 100))},
            99,
            "local",
        )

    if music_context and re.search(r"\b(?:file|queue|attente)\b", normalized):
        return ParsedAction("music.queue", {}, 98, "local")
    if music_context and re.search(r"\b(?:encours|en cours|nowplaying|quel(?:le)? .*joue)\b", normalized):
        return ParsedAction("music.nowplaying", {}, 98, "local")

    play_match = re.search(
        r"\b(joue|jouer|play|lance|mets|met)\s+(?:(?:moi\s+)?(?:la\s+)?"
        r"(?:musique|music|chanson|titre|morceau|son|track)\s+)?(.+)$",
        question,
        re.IGNORECASE,
    )
    if play_match:
        verb = normalize_text(play_match.group(1))
        if verb in {"joue", "jouer", "play"} or music_context:
            query = play_match.group(2).strip(" .,:;!-")
            query = re.sub(
                r"^(?:de\s+)?(?:la\s+)?(?:musique|music|chanson|titre|morceau|son|track)\s+",
                "",
                query,
                flags=re.IGNORECASE,
            ).strip(" .,:;!-")
            # Mots purement génériques => SentriX demande le titre au lieu d'inventer.
            if normalize_text(query) in {
                "musique", "music", "un son", "une chanson", "un titre", "un morceau",
                "comme tu veux", "ce que tu veux", "n importe quoi", "n'importe quoi",
                "quelque chose", "un truc bien",
            }:
                query = "playlist chill populaire"
            return ParsedAction(
                "music.play",
                {"query": query[:500]} if query else {},
                99,
                "local",
            )

    gestes = _gestes_courants(question, normalized)
    if gestes is not None:
        return gestes

    intent = None
    for candidate, words in _INTENT_PATTERNS:
        if any(normalize_text(word) in normalized for word in words):
            intent = candidate
            break
    if intent is None:
        return None

    slots: dict[str, Any] = {}
    if intent == "moderation.unban":
        uid_match = re.search(r"\b(\d{15,22})\b", question)
        if uid_match:
            slots["user_id"] = uid_match.group(1)
    if intent == "desktop.open_app":
        match = re.search(r"\b(?:ouvre|lance)\s+([A-Za-z0-9 ._+-]{2,80})", question, re.IGNORECASE)
        if match:
            slots["app"] = match.group(1).strip(" .,:;!?")
    target = _extract_target(question)
    if target:
        slots["target"] = target
    elif intent.startswith("moderation.") and re.search(
        r"(?:\b(?:le|la|lui)\b|-(?:le|la)\b)", normalized
    ):
        # Le runtime ne résoudra ce marqueur que vers une cible récente du MÊME
        # utilisateur et du MÊME serveur, avec un TTL court. Aucun membre n'est deviné.
        slots["target"] = "__recent__"
    duration = normalize_duration(question)
    if duration:
        slots["duration"] = duration
    reason = _extract_reason(question)
    if reason:
        slots["reason"] = reason
    count = _extract_count(question)
    if count is not None:
        slots["count"] = count

    if intent == "navigation.help":
        # "help ban" / "aide tickets" -> recherche interne, sans forcer un faux argument.
        match = re.search(r"\b(?:help|aide)\s+(.+)$", question, re.IGNORECASE)
        if match:
            slots["query"] = match.group(1).strip()[:80]

    if intent == "navigation.setup":
        sections = (
            ("tickets", ("ticket", "support")),
            ("logs", ("logs", "journal")),
            ("levels", ("niveau", "niveaux", "xp")),
            ("economy", ("economie", "économie", "economy", "boutique")),
            ("roles", ("role", "rôle", "roles", "rôles")),
            ("security", ("securite", "sécurité", "automod", "anti spam", "antispam")),
            ("notifications", ("notification", "notifications")),
            ("ai", (" ia", "intelligence artificielle")),
            ("moderation", ("moderation", "modération", "sanction")),
            ("welcome", ("bienvenue", "accueil", "welcome")),
        )
        for key, words in sections:
            if any(ai_actions_word in normalized for ai_actions_word in (normalize_text(w) for w in words)):
                slots["section"] = key
                break

    return ParsedAction(intent=intent, slots=slots, confidence=95, source="local")


def _json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^\s*```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```\s*$", "", raw)
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            return None
        try:
            value = json.loads(match.group(0))
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            return None


def _validate_ai_payload(payload: dict[str, Any] | None) -> ParsedAction | None:
    if not payload:
        return None
    intent = str(payload.get("intent") or "").strip()
    if intent not in ACTIONS:
        return None
    try:
        confidence = int(payload.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0
    if confidence < 70:
        return None
    slots: dict[str, Any] = {}
    for key in (
        "target", "reason", "duration", "query", "app", "state", "section",
        "log_category", "channel", "user_id", "name", "category", "role",
        "text", "nickname", "color", "link", "title", "mention_everyone",
        "image", "thumbnail", "footer", "button_label", "button_url", "scope",
    ):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            slots[key] = value.strip()[:500]
    # Revue Codex (PR #735) : portée d'une suppression de liens, « salon » ou « serveur ».
    if "scope" in slots:
        slots["scope"] = "serveur" if slots["scope"].casefold() in {"serveur", "server", "guild", "partout"} else "salon"
    if "duration" in slots:
        normalized = normalize_duration(slots["duration"])
        if normalized:
            slots["duration"] = normalized
        else:
            slots.pop("duration", None)
    raw_fields = payload.get("fields")
    if isinstance(raw_fields, list):
        clean_fields: list[dict[str, Any]] = []
        for field in raw_fields[:10]:
            if not isinstance(field, dict):
                continue
            name = str(field.get("name") or "").strip()[:256]
            value = str(field.get("value") or "").strip()[:1024]
            if not name or not value:
                continue
            clean_fields.append({
                "name": name,
                "value": value,
                "inline": bool(field.get("inline", False)),
            })
        if clean_fields:
            slots["fields"] = clean_fields
    count = payload.get("count")
    if count is not None:
        try:
            minimum = 0 if intent == "music.volume" else 1
            slots["count"] = max(minimum, min(int(count), 100))
        except (TypeError, ValueError):
            pass
    return ParsedAction(intent=intent, slots=slots, confidence=min(100, confidence), source="ai")


async def classify_with_ai(
    question: str,
    *,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
) -> ParsedAction | None:
    """Classifie une demande explicite. Le résultat est ensuite validé localement."""
    catalog = "\n".join(
        f"- {spec.intent}: {spec.description}; required={','.join(spec.required) or 'none'}"
        for spec in ACTIONS.values()
    )
    instructions = (
        "Tu es le classifieur d'actions de SentriX. Tu n'exécutes rien. "
        "Retourne UNIQUEMENT un objet JSON valide, sans markdown. "
        "Choisis uniquement un intent de la liste. Si la demande n'est pas une action "
        "SentriX claire, retourne {\"intent\": null, \"confidence\": 0}. "
        "N'invente jamais un utilisateur, un ID, une durée, une raison ou un nombre. "
        "Préserve le texte de la cible tel que l'utilisateur l'a écrit. "
        "Champs autorisés: intent, target, user_id, duration, reason, count, scope (salon|serveur), query, app, state, section, log_category, channel, name, category, role, text, nickname, color, link, title, mention_everyone, color, image, thumbnail, footer, fields, button_label, button_url, confidence.\n"
        "Actions autorisées:\n" + catalog
    )
    result = await ai_service.generate(
        question,
        model_key=ai_service.MODEL_LUNA,
        reasoning_effort="none",
        instructions=instructions,
        guild_id=guild_id,
        channel_id=channel_id,
        user_id=user_id,
        command="sentrix-action-router",
        web_search=False,
        max_output_tokens=160,
    )
    if not result.ok:
        return None
    return _validate_ai_payload(_json_object(result.text))


def looks_multi_action(question: str) -> bool:
    """Détecte une demande qui contient vraisemblablement plusieurs actions."""
    text = normalize_text(question)
    if not text or len(text) > 1800:
        return False
    # Les séparateurs d'un raisonnement ("et", ";", "puis") ne sont pas des
    # actions Discord. Ne planifier que si la demande EST d'abord une action
    # explicite. Sinon une question mathématique peut être prise pour une
    # commande de modération, avec ses variables interprétées comme membres.
    if not looks_action_request(question):
        return False
    separators = sum(text.count(token) for token in (" puis ", " ensuite ", ";", " et apres ", " et après "))
    action_words = re.findall(
        r"\b(?:cree|creer|ajoute|donne|retire|renomme|configure|mets|change|deplace|"
        r"envoie|ban|bannis|warn|mute|kick|active|desactive|bloque|censure|interdit|autorise|"
        r"rejoint|quitte|lance|joue|play|pause|skip|stop|reprends)\b",
        text,
    )
    # Une simple phrase « ban X et raison Y » ne devient pas artificiellement un plan.
    return separators >= 1 or len(action_words) >= 2


async def parse_action_plan(
    question: str,
    *,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
) -> tuple[ParsedAction, ...]:
    """Transforme une instruction composée en 2..8 actions autorisées et ordonnées.

    Le modèle ne reçoit aucun pouvoir : chaque élément repasse par le même validateur
    fermé que parse_action(), puis l'exécution vérifie localement permissions, hiérarchie
    et existence réelle des ressources Discord.
    """
    if not looks_multi_action(question):
        return ()
    catalog = "\n".join(
        f"- {spec.intent}: {spec.description}; required={','.join(spec.required) or 'none'}; optional={','.join(spec.optional) or 'none'}"
        for spec in ACTIONS.values()
        if spec.intent != "desktop.open_app"
    )
    instructions = (
        "Tu es le planificateur d'actions de SentriX. Tu n'exécutes RIEN. "
        "Découpe uniquement une demande explicite en plusieurs actions Discord, dans l'ordre exact. "
        "Retourne UNIQUEMENT un JSON {\"actions\":[...]} sans markdown. "
        "Chaque action doit utiliser un intent EXACT de la liste et seulement les champs autorisés. "
        "Maximum 8 actions. N'invente jamais un membre, rôle, salon, catégorie, ID, nom, couleur, durée ou raison. "
        "Les noms créés dans une étape peuvent être réutilisés mot pour mot dans les étapes suivantes. "
        "Si la demande ne contient pas au moins deux actions claires, retourne {\"actions\":[]}. "
        "Champs autorisés par action: intent,target,user_id,duration,reason,count,scope,query,state,section,"
        "log_category,channel,name,category,role,text,nickname,color,link,title,mention_everyone,color,image,thumbnail,footer,fields,button_label,button_url,confidence.\n"
        "ACTIONS AUTORISÉES:\n" + catalog
    )
    result = await ai_service.generate(
        question,
        model_key=ai_service.MODEL_LUNA,
        reasoning_effort="none",
        instructions=instructions,
        guild_id=guild_id,
        channel_id=channel_id,
        user_id=user_id,
        command="sentrix-action-plan",
        web_search=False,
        max_output_tokens=650,
    )
    if not result.ok:
        return ()
    payload = _json_object(result.text)
    if not payload or not isinstance(payload.get("actions"), list):
        return ()
    actions: list[ParsedAction] = []
    for raw in payload["actions"][:8]:
        if not isinstance(raw, dict):
            return ()
        raw = dict(raw)
        raw.setdefault("confidence", 90)
        parsed = _validate_ai_payload(raw)
        if parsed is None:
            return ()
        parsed.source = "plan"
        if missing_slots(parsed):
            return ()
        actions.append(parsed)
    return tuple(actions) if len(actions) >= 2 else ()


def describe_action(action: ParsedAction) -> str:
    """Résumé utilisateur court pour la confirmation d'un plan."""
    label = action.spec.description if action.spec else action.intent
    # 25/11/2026 : « target=pp » en clair dans la carte. Les réglages
    # s'affichent avec des mots, et le membre visé par sa mention.
    noms = {
        "name": "nom", "target": "membre", "role": "rôle", "category": "catégorie",
        "channel": "salon", "log_category": "logs", "color": "couleur",
        "duration": "durée", "count": "nombre",
    }
    details = []
    for key, nom in noms.items():
        value = action.slots.get(key)
        if value not in (None, ""):
            details.append(f"{nom} : {value}")
    return label + (f" ({' · '.join(details[:4])})" if details else "")


async def parse_action(
    question: str,
    *,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
) -> ParsedAction | None:
    # Fast-path local : la majorité des actions fréquentes ne consomment AUCUN appel IA.
    parsed = local_parse(question)
    if parsed is not None:
        return parsed

    # Important pour la latence : une discussion normale ne passe plus d'abord par un
    # classifieur d'actions. Elle va directement au moteur conversationnel.
    if not looks_action_request(question):
        return None

    return await classify_with_ai(
        question, guild_id=guild_id, channel_id=channel_id, user_id=user_id
    )


def missing_slots(action: ParsedAction) -> tuple[str, ...]:
    spec = action.spec
    if spec is None:
        return ()
    return tuple(name for name in spec.required if action.slots.get(name) in (None, ""))


def missing_prompt(intent: str, slot: str, *, target: discord.Member | None = None) -> str:
    if slot == "target":
        return "Quel membre voulez-vous viser ?"
    if slot == "user_id":
        return "Quel est l’identifiant Discord de l’utilisateur à débannir ?"
    if slot == "duration":
        who = target.mention if target is not None else "ce membre"
        return f"Pendant combien de temps voulez-vous mute {who} ?"
    if slot == "count":
        if intent == "music.volume":
            return "Quel volume voulez-vous utiliser, entre 0 et 100 ?"
        return "Combien de messages voulez-vous supprimer ?"
    if slot == "query":
        if intent == "music.play":
            return "Quelle musique voulez-vous que je mette ? Donnez un titre, un artiste, une playlist ou un lien."
        return "Que voulez-vous rechercher ?"
    if slot == "channel":
        return "Dans quel salon voulez-vous envoyer ces logs ?"
    if slot == "log_category":
        return "Quelle catégorie de logs voulez-vous configurer ?"
    if slot == "name":
        if intent == "channel.create_voice":
            return "Quel nom voulez-vous donner au salon vocal ?"
        if intent == "channel.create_text":
            return "Quel nom voulez-vous donner au salon textuel ?"
        if intent == "role.create":
            return "Quel nom voulez-vous donner au rôle ?"
        if intent == "role.rename":
            return "Quel nouveau nom voulez-vous donner au rôle ?"
        if intent == "category.create":
            return "Quel nom voulez-vous donner à la catégorie ?"
        if intent == "server.rename":
            return "Quel nouveau nom voulez-vous donner au serveur ?"
    if slot == "category":
        return "Quelle catégorie voulez-vous utiliser ?"
    if slot == "role":
        return "Quel rôle voulez-vous utiliser ?"
    if slot == "text":
        if intent == "embed.send":
            return "Quel contenu voulez-vous mettre dans l’embed ?"
        return "Quel message voulez-vous envoyer ?"
    if slot == "link":
        return "Quel lien ou domaine voulez-vous bloquer ?"
    if slot == "nickname":
        return "Quel nouveau pseudo voulez-vous donner à ce membre ?"
    if slot == "color":
        return "Quelle couleur voulez-vous utiliser (ex. rouge ou #ff0000) ?"
    return f"Quelle valeur voulez-vous utiliser pour « {slot} » ?"


def abandonne(answer: str) -> bool:
    """« non laisse tomber » arrête la question en cours, au lieu de créer un rôle de ce nom."""
    return re.fullmatch(
        r"(?:(?:non|nan|nn|ok|en fait|finalement)\W+)*(?:non|nan|nn|rien|stop|annule[rsz]?|oublie|"
        r"laisse(?: tomber)?|c est bon|c'est bon|tant pis)(?:\W+(?:stp|merci|ca|rien))*\W*",
        normalize_text(answer),
    ) is not None


def merge_followup(action: ParsedAction, answer: str) -> ParsedAction:
    """Complète UNE action en attente avec une réponse courte."""
    slots = dict(action.slots)
    missing = missing_slots(action)
    if not missing:
        return ParsedAction(action.intent, slots, action.confidence, action.source)
    slot = missing[0]
    value = str(answer or "").strip()
    # « le rôle VIP » nomme le rôle, jamais un membre, même si SentriX attendait le membre.
    nomme = re.match(r"(?:(?:le|un|du|au)\s+)?r[oô]le\s+(\S.*)$", value, re.IGNORECASE)
    if nomme and "role" in action.spec.required and not slots.get("role"):
        slot, value = "role", nomme[1]
    if slot == "duration":
        duration = normalize_duration(value)
        if duration:
            slots["duration"] = duration
    elif slot == "count":
        match = re.search(r"\d{1,3}", value)
        if match:
            minimum = 0 if action.intent == "music.volume" else 1
            slots["count"] = max(minimum, min(int(match.group(0)), 100))
    elif slot == "query" and value:
        slots["query"] = value[:500]
    elif slot == "target" and value:
        slots["target"] = value[:120]
    elif slot == "app" and value:
        slots["app"] = value[:80]
    elif slot == "state":
        state = _toggle_state(normalize_text(value))
        if state:
            slots["state"] = state
    elif slot == "user_id":
        match = re.search(r"\b\d{15,22}\b", value)
        if match:
            slots["user_id"] = match.group(0)
    elif slot == "channel" and value:
        slots["channel"] = value[:120]
    elif slot == "log_category" and value:
        candidate = _log_category_alias(value)
        if candidate:
            slots["log_category"] = candidate
    elif slot in {"name", "category", "role", "text", "nickname", "color"} and value:
        limits = {"name": 100, "category": 100, "role": 100, "text": 1900, "nickname": 32, "color": 40}
        slots[slot] = value[: limits[slot]]
    return ParsedAction(action.intent, slots, action.confidence, "followup")


def _member_names(member: discord.Member) -> tuple[str, ...]:
    values = {
        str(getattr(member, "name", "") or ""),
        str(getattr(member, "display_name", "") or ""),
        str(getattr(member, "global_name", "") or ""),
    }
    return tuple(v for v in values if v)


def resolve_member(
    guild: discord.Guild,
    target_text: str | None,
    *,
    message: discord.Message | None = None,
    bot_user_id: int | None = None,
) -> MemberResolution:
    """Résout une cible sans jamais deviner quand plusieurs membres sont plausibles."""
    if message is not None:
        mentions = [
            member for member in getattr(message, "mentions", ())
            if isinstance(member, discord.Member) and int(member.id) != int(bot_user_id or 0)
        ]
        if len(mentions) == 1:
            return MemberResolution(member=mentions[0])
        if len(mentions) > 1:
            return MemberResolution(ambiguous=tuple(mentions[:5]))

    raw = str(target_text or "").strip()
    if not raw:
        return MemberResolution(error="missing")

    id_match = re.fullmatch(r"<@!?(\d{15,22})>", raw) or re.fullmatch(r"(\d{15,22})", raw)
    if id_match:
        member = guild.get_member(int(id_match.group(1)))
        if member is not None:
            return MemberResolution(member=member)
        return MemberResolution(error="not_found")

    wanted = normalize_text(raw.lstrip("@"))
    exact: list[discord.Member] = []
    for member in guild.members:
        if any(normalize_text(name) == wanted for name in _member_names(member)):
            exact.append(member)
    if len(exact) == 1:
        return MemberResolution(member=exact[0])
    if len(exact) > 1:
        return MemberResolution(ambiguous=tuple(exact[:5]))

    # 25/11/2026 : « ban pp » ne trouvait pas « pp fortnite » (ressemblance de
    # 31 %, sous le seuil de 78 %). Un nom donné en MOTS ENTIERS au début du
    # nom, ou égal à l'un de ses mots, désigne ce membre s'il est le seul.
    mots_voulus = wanted.split()
    if mots_voulus and len(wanted) >= 2:
        par_mots: list[discord.Member] = []
        for member in guild.members:
            for name in _member_names(member):
                mots = normalize_text(name).split()
                if mots[:len(mots_voulus)] == mots_voulus or (len(mots_voulus) == 1 and wanted in mots):
                    par_mots.append(member)
                    break
        if len(par_mots) == 1:
            return MemberResolution(member=par_mots[0])
        if len(par_mots) > 1:
            return MemberResolution(ambiguous=tuple(par_mots[:5]))

    scored: list[tuple[float, discord.Member]] = []
    for member in guild.members:
        best = max(
            (difflib.SequenceMatcher(a=wanted, b=normalize_text(name)).ratio() for name in _member_names(member)),
            default=0.0,
        )
        if best >= 0.78:
            scored.append((best, member))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored:
        return MemberResolution(error="not_found")
    if len(scored) == 1 or (scored[0][0] >= 0.90 and scored[0][0] - scored[1][0] >= 0.12):
        return MemberResolution(member=scored[0][1])
    return MemberResolution(ambiguous=tuple(member for _, member in scored[:5]))


def build_command_line(
    action: ParsedAction,
    *,
    prefix: str,
    member: discord.Member | None = None,
) -> str | None:
    spec = action.spec
    if spec is None or not spec.command:
        return None
    command = f"{prefix}{spec.command}"
    slots = action.slots

    if action.intent in {"moderation.ban", "moderation.kick", "moderation.warn", "moderation.unmute"}:
        if member is None:
            return None
        command += f" {member.mention}"
        reason = str(slots.get("reason") or "").strip()
        if reason:
            command += f" {reason}"
        return command

    if action.intent in {"moderation.mute", "moderation.tempban"}:
        if member is None or not slots.get("duration"):
            return None
        command += f" {member.mention} {slots['duration']}"
        reason = str(slots.get("reason") or "").strip()
        if reason:
            command += f" {reason}"
        return command

    if action.intent == "moderation.unban":
        uid = str(slots.get("user_id") or "").strip()
        if not re.fullmatch(r"\d{15,22}", uid):
            return None
        command += f" {uid}"
        reason = str(slots.get("reason") or "").strip()
        if reason:
            command += f" {reason}"
        return command

    if action.intent == "moderation.purge":
        return f"{command} {int(slots['count'])}" if slots.get("count") else None

    if action.intent == "moderation.purge_links":
        nombre = max(2, min(int(slots.get("count") or 100), 100))
        return f"{command} {nombre} liens" + (" serveur" if slots.get("scope") == "serveur" else "")

    if action.intent == "music.play":
        query = str(slots.get("query") or "").strip()
        return f"{command} {query}" if query else None

    if action.intent == "music.volume":
        if slots.get("count") is None:
            return None
        return f"{command} {max(0, min(int(slots['count']), 100))}"

    if action.intent in {"moderation.warnings", "moderation.history", "economy.balance"}:
        if member is not None:
            command += f" {member.mention}"
        elif action.intent in {"moderation.warnings", "moderation.history"}:
            return None
        return command

    if action.intent == "channel.lock":
        reason = str(slots.get("reason") or "").strip()
        return f"{command} {reason}".rstrip()

    if action.intent == "channel.slowmode":
        duree = str(slots.get("duration") or "").strip()
        return f"{command} {duree}" if duree else None

    if action.intent == "config.prefix":
        prefixe = str(slots.get("prefix") or "").strip()
        return f"{command} {prefixe}" if 1 <= len(prefixe) <= 5 and " " not in prefixe else None

    if action.intent == "role.mass":
        role = str(slots.get("role") or "").strip()
        mode = "add" if slots.get("mode") == "add" else "del"
        return f"{command} {mode} {role}" if role else None

    # +help est volontairement root-only dans le runtime actuel : la recherche
    # se fait depuis le menu interactif. Ne jamais lui ajouter un argument historique.
    if action.intent.startswith("security.") and slots.get("state"):
        command += f" {slots['state']}"
    return command


def _log_category_alias(value: str | None) -> str | None:
    normalized = normalize_text(value or "")
    if not normalized:
        return None
    aliases = {
        "moderation": ("moderation", "mod", "sanction"),
        "messages": ("messages", "message"),
        "members": ("membres", "members", "join", "leave", "arrivees", "departs"),
        "voice": ("vocal", "voice", "voc", "vc"),
        "tickets": ("tickets", "ticket", "support"),
        "channels": ("salons", "channels", "channel"),
        "roles": ("roles", "role", "rôles"),
        "automod": ("automod", "auto mod"),
        "spam": ("spam", "antispam", "anti spam"),
        "raid": ("raid", "antiraid", "anti raid"),
        "server": ("server", "serveur", "guild"),
        "resources": ("resources", "ressources", "invite", "emoji"),
        "files": ("files", "fichiers", "upload"),
        "soundboard": ("soundboard", "sons"),
    }
    for key, words in aliases.items():
        if normalized == key or any(normalize_text(word) in normalized for word in words):
            return key
    return None


def resolve_text_channel(guild: Any, target_text: str | None) -> ChannelResolution:
    raw = str(target_text or "").strip()
    if not raw:
        return ChannelResolution(error="missing")
    channels = list(getattr(guild, "text_channels", ()) or ())

    match = re.fullmatch(r"<#(\d{15,22})>", raw) or re.fullmatch(r"(\d{15,22})", raw)
    if match:
        cid = int(match.group(1))
        channel = next((ch for ch in channels if int(getattr(ch, "id", 0) or 0) == cid), None)
        return ChannelResolution(channel=channel, error=None if channel else "not_found")

    wanted = normalize_text(raw.lstrip("#"))
    exact = [ch for ch in channels if normalize_text(getattr(ch, "name", "")) == wanted]
    if len(exact) == 1:
        return ChannelResolution(channel=exact[0])
    if len(exact) > 1:
        return ChannelResolution(ambiguous=tuple(exact[:5]))

    ranked: list[tuple[float, Any]] = []
    for ch in channels:
        name = normalize_text(getattr(ch, "name", ""))
        if not name:
            continue
        score = difflib.SequenceMatcher(a=wanted, b=name).ratio()
        if score >= 0.82:
            ranked.append((score, ch))
    ranked.sort(key=lambda row: row[0], reverse=True)
    if not ranked:
        return ChannelResolution(error="not_found")
    if len(ranked) == 1 or (ranked[0][0] >= .92 and ranked[0][0] - ranked[1][0] >= .10):
        return ChannelResolution(channel=ranked[0][1])
    return ChannelResolution(ambiguous=tuple(ch for _, ch in ranked[:5]))


_LOG_MATCH_RULES: dict[str, tuple[str, tuple[str, ...]]] = {
    "moderation": ("Modération", ("moderation", "mod logs", "logs mod", "sanctions", "warn", "ban", "mute")),
    "messages": ("Messages", ("messages", "message logs", "logs messages", "edits", "deletes", "suppression")),
    "members": ("Membres / arrivées-départs", ("members", "membres", "join leave", "arrivees departs", "arrivee depart", "joins", "leaves")),
    "voice": ("Vocal", ("voice", "vocal", "voc logs", "logs voc", "voice logs", "vc logs")),
    "tickets": ("Tickets", ("tickets", "ticket logs", "logs tickets", "support logs")),
    "channels": ("Salons", ("channels", "salons", "channel logs", "logs salons")),
    "roles": ("Rôles", ("roles", "rôles", "role logs", "logs roles")),
    "automod": ("AutoMod", ("automod", "auto mod", "moderation auto")),
    "spam": ("Anti-Spam", ("spam logs", "antispam logs", "anti spam")),
    "raid": ("Anti-Raid", ("raid logs", "antiraid logs", "anti raid")),
    "server": ("Serveur", ("server logs", "serveur", "guild logs")),
    "resources": ("Ressources", ("resources", "ressources", "emoji logs", "invite logs")),
    "files": ("Fichiers", ("files", "fichiers", "upload logs")),
    "soundboard": ("Soundboard", ("soundboard", "sons")),
}


def log_category_label(category: str) -> str:
    return (_LOG_MATCH_RULES.get(str(category)) or (str(category).capitalize(), ()))[0]


def _log_match_text(value: object) -> str:
    # Discord emploie naturellement des tirets/underscores dans les noms de salons.
    # Pour le scoring uniquement, « ticket-logs », « ticket_logs » et « ticket logs »
    # doivent être équivalents.
    text = normalize_text(str(value or ""))
    return re.sub(r"[-_]+", " ", text).strip()


def _channel_text(channel: Any) -> tuple[str, str, str]:
    name = _log_match_text(getattr(channel, "name", ""))
    topic = _log_match_text(getattr(channel, "topic", ""))
    category = _log_match_text(getattr(getattr(channel, "category", None), "name", ""))
    return name, topic, category


def _log_channel_score(channel: Any, keywords: tuple[str, ...]) -> tuple[int, str]:
    name, topic, category = _channel_text(channel)
    if not name:
        return 0, ""
    score = 0
    evidence: list[str] = []
    if any(token in name for token in ("log", "logs", "journal")):
        score += 2
        evidence.append("nom de salon de logs")
    for keyword in keywords:
        key = _log_match_text(keyword)
        if not key:
            continue
        if name == key:
            score += 10
            evidence.append(f"nom exact « {keyword} »")
        elif key in name:
            score += 7
            evidence.append(f"nom contient « {keyword} »")
        if key in topic:
            score += 3
            evidence.append(f"sujet contient « {keyword} »")
        if key in category:
            score += 2
            evidence.append(f"catégorie contient « {keyword} »")
    return score, evidence[0] if evidence else ""


def propose_log_routes(guild: Any, *, max_categories: int = 14) -> tuple[LogProposal, ...]:
    """Propose des routes sans rien écrire. Une proposition faible ou ambiguë est ignorée."""
    channels = [
        ch for ch in getattr(guild, "text_channels", ())
        if getattr(ch, "id", None) and getattr(ch, "name", None)
    ]
    candidates: list[tuple[int, str, str, Any, str]] = []
    for key, (label, keywords) in _LOG_MATCH_RULES.items():
        ranked: list[tuple[int, Any, str]] = []
        for channel in channels:
            score, evidence = _log_channel_score(channel, keywords)
            if score >= 7:
                ranked.append((score, channel, evidence))
        ranked.sort(key=lambda row: row[0], reverse=True)
        if not ranked:
            continue
        # Deux salons quasi équivalents = pas de devinette. L'utilisateur pourra les
        # configurer manuellement au lieu de recevoir un mauvais routage automatique.
        if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 2:
            continue
        score, channel, evidence = ranked[0]
        candidates.append((score, key, label, channel, evidence))

    candidates.sort(key=lambda row: row[0], reverse=True)
    used_channels: set[int] = set()
    proposals: list[LogProposal] = []
    for score, key, label, channel, evidence in candidates:
        cid = int(channel.id)
        if cid in used_channels:
            continue
        used_channels.add(cid)
        proposals.append(LogProposal(key, label, cid, str(channel.name), score, evidence))
        if len(proposals) >= max_categories:
            break
    return tuple(proposals)


def public_catalog() -> tuple[ActionSpec, ...]:
    return tuple(ACTIONS.values())

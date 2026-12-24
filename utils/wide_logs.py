"""SentriX Trace — renderer Components V2 et historique SQLite des journaux.

Le transport reste strictement Components V2. Tous les journaux partagent une
identité visuelle propre à SentriX : bannière, signature Trace, événement,
identité concernée, contexte, médias et actions. Aucun fallback embed legacy.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import traceback
from pathlib import Path
from typing import Any

import aiosqlite
import discord

import config
from utils.log_banners import COLORS, get_banner
from utils.premium_log_banners import BANNER_FILENAME, get_premium_log_banner
from utils.log_categories import (
    CATEGORIES,
    DEFAULT_EVENT_EMOJI,
    marqueur_evenement,
    EVENT_EMOJI,
    canonical_event_type,
    category_for,
    resolve,
)

logger = logging.getLogger("bot.wide-logs")

NO_PINGS = discord.AllowedMentions(everyone=False, users=False, roles=False, replied_user=False)
FALLBACK_ENABLED = False
_RUNTIME_CHECKED = False
_DB_READY = False

_MENTION_RE = re.compile(r"@(everyone|here)\b", re.IGNORECASE)
_SNOWFLAKE_RE = re.compile(r"(?<!\d)(\d{15,22})(?!\d)")
_CHANNEL_MENTION_RE = re.compile(r"<#\d{15,22}>")
_USER_MENTION_RE = re.compile(r"<@!?\d{15,22}>")
_ROLE_MENTION_RE = re.compile(r"<@&\d{15,22}>")
_EMOJI_PERSO_RE = re.compile(r"<a?:\w+:\d+>")
_MEDIAS_PERMANENTS = (
    "https://cdn.discordapp.com/stickers/",
    "https://media.discordapp.net/stickers/",
    "https://media.tenor.com/",
    "https://media.giphy.com/",
    "https://i.giphy.com/",
)
_DECORATIVE_LINE_RE = re.compile(r"^[\s━─═—–_\-•·┄┈┉┅┇]{4,}$")

_TARGET_LABELS = (
    "auteur", "author", "cible", "target", "membre", "member", "utilisateur",
    "user", "victime", "créateur", "createur", "creator", "rôle", "role",
    "salon", "channel", "joueur",
)
_MODERATOR_LABELS = (
    "modérateur", "moderateur", "moderator", "staff", "exécuteur", "executeur",
    "executor", "acteur", "actor", "responsable", "créateur", "createur",
    "ajouté par", "ajoute par", "modifié par", "modifie par",
    "supprimé par", "supprime par", "créé par", "cree par",
    "renommé par", "renomme par", "fermé par", "ferme par",
    "rouvert par", "retiré par", "retire par", "déclencheur", "declencheur",
)

_LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    log_type TEXT NOT NULL,
    banner_kind TEXT NOT NULL,
    target_id INTEGER,
    moderator_id INTEGER,
    title TEXT,
    description TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_guild_target_created
ON logs(guild_id, target_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_logs_guild_created
ON logs(guild_id, created_at DESC);
"""

# Pas de schéma log_config ici : cette table appartient à database/db.py. Une seconde
# définition (sans colonne updated_at) entrait en concurrence avec la définition
# canonique selon qui créait la table en premier.


def log_runtime_capabilities() -> None:
    global _RUNTIME_CHECKED
    if _RUNTIME_CHECKED:
        return
    _RUNTIME_CHECKED = True
    # Diagnostics d'environnement : utiles, mais ce ne sont pas des problèmes.
    # Les émettre en WARNING ajoutait dix fausses alertes à chaque démarrage.
    logger.info("RAILWAY GIT SHA = %s", os.getenv("RAILWAY_GIT_COMMIT_SHA") or "?")
    logger.info("DISCORD.PY RUNTIME VERSION = %s", getattr(discord, "__version__", "?"))
    for name in ("LayoutView", "Container", "MediaGallery", "Section", "TextDisplay", "Thumbnail", "Separator", "ActionRow"):
        logger.debug("discord.ui.%-14s = %s", name, hasattr(discord.ui, name))


def safe_text(value: object) -> str:
    text = str(value or "").strip()
    return _MENTION_RE.sub(lambda match: "@\u200b" + match.group(1), text)


def _clean_lines(value: object) -> str:
    lines: list[str] = []
    for raw in str(value or "").replace("\r", "").splitlines():
        stripped = raw.strip()
        if stripped and _DECORATIVE_LINE_RE.fullmatch(stripped):
            continue
        lines.append(raw.rstrip())
    return "\n".join(lines).strip()


def _field_map(embed: discord.Embed) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for field in embed.fields:
        name = safe_text(field.name)
        value = _clean_lines(safe_text(field.value))
        if name and value:
            # Ne plus réduire « Salon » à sa seule mention. Discord peut rendre
            # une mention privée comme « #inconnu » ; le nom brut conservé par
            # le producteur du log est alors la seule information lisible.
            result.append((name, value))
    return result


def _normalise_field_name(name: str) -> str:
    text = safe_text(name).casefold()
    text = re.sub(r"[^a-z0-9à-ÿ]+", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def _field_value_exact(embed: discord.Embed, *tokens: str) -> str:
    wanted = {_normalise_field_name(token) for token in tokens}
    for name, value in _field_map(embed):
        if _normalise_field_name(name) in wanted:
            return value
    return ""


def _field_value(embed: discord.Embed, *tokens: str) -> str:
    wanted = tuple(token.casefold() for token in tokens)
    for name, value in _field_map(embed):
        low = name.casefold()
        if any(token in low for token in wanted):
            return value
    return ""


def _first_snowflake(value: object) -> int | None:
    match = _SNOWFLAKE_RE.search(str(value or ""))
    return int(match.group(1)) if match else None


def _first_user_ref(value: object) -> str:
    match = _USER_MENTION_RE.search(str(value or ""))
    if match:
        return match.group(0)
    sid = _first_snowflake(value)
    return f"<@{sid}>" if sid else ""


def _first_role_ref(value: object) -> str:
    match = _ROLE_MENTION_RE.search(str(value or ""))
    if match:
        return match.group(0)
    sid = _first_snowflake(value)
    return f"<@&{sid}>" if sid else ""


def _id_chip(value: object) -> str:
    """« · `ID 123…` » pour un vrai identifiant Discord, rien sinon."""
    text = str(value or "").strip()
    if not (text.isdecimal() and 15 <= len(text) <= 21):
        return ""
    # Espace insécable : jamais « > » + espace après une mention, que
    # Discord pourrait lire comme une citation.
    return f"\u00a0· `{text}`"


def _first_channel_ref(value: object) -> str:
    match = _CHANNEL_MENTION_RE.search(str(value or ""))
    if match:
        return match.group(0)
    sid = _first_snowflake(value)
    return f"<#{sid}>" if sid else ""


def _code_block(value: object) -> str:
    text = _clean_lines(value) or "Contenu vide"
    text = text.replace("```", "`\u200b``")
    return f"```\n{text[:1600]}\n```"


def _message_quote(value: object, *, limit: int = 1500) -> str:
    """Affiche un contenu utilisateur sans casser les vraies mentions Discord.

    Les anciens blocs de code transformaient <@123> en texte brut. Ici on échappe
    seulement le Markdown décoratif, on neutralise @everyone/@here via safe_text,
    puis on utilise un blockquote : les <@user>, <#salon> et <@&role> restent
    cliquables/visuels sans ping grâce à NO_PINGS au transport.
    """
    text = safe_text(_clean_lines(value) or "Contenu vide")
    # 29/11/2026 : échapper « <:pepe_cry:…> » en « pepe\\_cry » cassait l'emoji.
    morceaux = _EMOJI_PERSO_RE.split(text)
    emojis = _EMOJI_PERSO_RE.findall(text)
    text = "".join(
        discord.utils.escape_markdown(m) + (emojis[i] if i < len(emojis) else "")
        for i, m in enumerate(morceaux)
    )
    text = couper_a_la_phrase(text, limit)
    # 24/11/2026 : une ligne vide devenait « > » tout seul, que Discord affiche
    # tel quel (une citation demande un contenu) : des « > » en trop entre
    # chaque ligne du message. Les lignes vides consécutives n'en font qu'une.
    lignes: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            if lignes and lignes[-1] == "> \u200b":
                continue
            lignes.append("> \u200b")
        else:
            lignes.append(f"> {line}")
    while lignes and lignes[-1] == "> \u200b":
        lignes.pop()
    return "\n".join(lignes)


def titre_court(titre: str, limite: int = 55) -> str:
    """Titre d'une carte qui tient sur une ligne à côté de l'avatar.

    30/11/2026 : Discord coupe d'un « … » un titre trop long (« Rôle retiré du
    membre (auc… »). On retire d'abord les précisions entre parenthèses, puis
    les derniers segments « · … » ; le détail reste dans le corps de la carte.
    """
    texte = re.sub(r"\s*\([^)]*\)", "", str(titre or "")).strip() or str(titre or "")
    while len(texte) > limite and " · " in texte:
        texte = texte.rsplit(" · ", 1)[0].strip()
    return texte


def couper_a_la_phrase(text: str, limit: int) -> str:
    """Coupe un texte trop long à la fin d'une phrase, jamais au milieu d'un mot.

    24/11/2026 Jayden : « fais qu'il finisse sa phrase ». On remonte jusqu'à
    la dernière fin de phrase (. ! ? ou retour à la ligne) dans la seconde
    moitié de la limite ; à défaut, au dernier espace. « … » marque la coupure.
    """
    if len(text) <= limit:
        return text
    morceau = text[:limit]
    plancher = limit // 2
    fins = [morceau.rfind(p) + 1 for p in (". ", "! ", "? ", ".\n", "!\n", "?\n")]
    fins.append(morceau.rfind("\n"))
    fin = max(fins)
    if fin < plancher:
        fin = morceau.rfind(" ")
    if fin < plancher:
        fin = limit
    return morceau[:fin].rstrip() + " …"


def _strip_identity_prelude(description: str, identity_name: str | None, identity_id: int | None) -> str:
    if not description:
        return ""
    lines = description.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if identity_name and lines:
        # A count like 17 is NOT the identity of a role-reorder log.
        # Matching by substring used to erase "Rôles concernés : 17".
        identity = str(identity_name).strip()
        if not (identity.isdecimal() and len(identity) < 15):
            first = re.sub(r"[*_`#>]", "", lines[0]).strip().casefold()
            if identity.casefold() in first:
                lines.pop(0)
    if identity_id and len(str(identity_id)) >= 15 and lines and str(identity_id) in lines[0]:
        lines.pop(0)
    while lines and not lines[0].strip():
        lines.pop(0)
    return _clean_lines("\n".join(lines))


def _display_entity_from_guild(
    guild: discord.Guild | None,
    category: str,
    entity_id: int | None,
) -> tuple[str | None, str | None]:
    if guild is None or not entity_id:
        return None, None
    try:
        if category in {"moderation", "members", "voice", "protection", "tickets"}:
            member = guild.get_member(entity_id)
            if member is not None:
                return member.display_name, str(member.display_avatar.url)
        if category == "roles":
            role = guild.get_role(entity_id)
            if role is not None:
                return role.name, None
        if category in {"channels", "server"}:
            channel = guild.get_channel(entity_id)
            if channel is not None:
                return getattr(channel, "name", str(channel)), None
    except Exception:
        logger.exception("SENTRIX V2 identity guild lookup failed")
    return None, None


def _carte_groupee(event_type: str, titre: str | None) -> bool:
    """« 6 salons supprimés » : son titre dit le nombre, et elle n'a pas UNE identité."""
    return event_type in {"channel_create", "channel_delete", "member_ban", "member_unban"} and bool(
        re.match(r"\d+ \w", titre or "")
    )


def derive_identity(
    embed: discord.Embed,
    *,
    log_type: str,
    guild: discord.Guild | None = None,
    identity_name: str | None = None,
    identity_id: int | None = None,
    identity_icon: str | None = None,
) -> tuple[str | None, int | None, str | None]:
    category, _emoji, _kind = resolve(log_type, embed.title or "", embed.description or "")
    event_type = canonical_event_type(log_type, embed.title or "", embed.description or "")

    if _carte_groupee(event_type, embed.title):
        return None, None, None

    # Soundboard targets a sound, not a Discord member/role/channel.
    if event_type.startswith("soundboard_"):
        if identity_name is None:
            sound_name = _field_value_exact(embed, "Son", "Nom du son")
            if sound_name:
                identity_name = sound_name.strip("` ").strip()[:80] or None
        if identity_id is None:
            identity_id = _first_snowflake(
                _field_value_exact(embed, "ID", "ID du son", "Sound ID")
            )

    # Un message a pour identité son AUTEUR, jamais son salon : sans auteur
    # connu (contenu hors cache), « Salon : <#…> » devenait
    # « Auteur · @utilisateur-inconnu · <id du salon> » (capture du 27/10/2026).
    labels = (
        tuple(l for l in _TARGET_LABELS if l not in {"salon", "channel"})
        if event_type.startswith("message_") else _TARGET_LABELS
    )

    if event_type in {"invite_create", "invite_delete"}:
        # L'identité est le CRÉATEUR de l'invitation, jamais son salon.
        # Sans ce garde, « Salon : <#...> » devenait une mention utilisateur
        # @utilisateur-inconnu dans l'en-tête du journal.
        actor_value = _field_value_exact(
            embed, "Créateur", "Créée par", "Créé par", "Responsable",
            "Invitateur", "Created by", "Creator",
        )
        if identity_id is None:
            identity_id = _first_snowflake(actor_value)
        if not identity_name and actor_value:
            identity_name = _first_user_ref(actor_value) or safe_text(actor_value)[:80]
    else:
        if identity_id is None:
            for label in labels:
                value = _field_value(embed, label)
                identity_id = _first_snowflake(value)
                if identity_id:
                    break
        if identity_id is None:
            identity_id = _first_snowflake(embed.description)

    looked_name, looked_icon = _display_entity_from_guild(guild, category, identity_id)
    if not identity_name:
        identity_name = looked_name
    if not identity_icon:
        identity_icon = looked_icon

    if not identity_name:
        author_name = safe_text(getattr(embed.author, "name", None))
        if author_name and author_name.casefold() not in {"sentrix", "journal sentrix"}:
            identity_name = author_name
    if not identity_icon:
        identity_icon = str(getattr(embed.author, "icon_url", None) or "") or None

    description = _clean_lines(embed.description)
    if not identity_name and description:
        first = description.splitlines()[0].strip()
        bold = re.match(r"\*\*(.+?)\*\*", first)
        if bold:
            candidat = safe_text(bold.group(1)).strip()
            # « **Joueur :** <@123> » : le gras est l'ÉTIQUETTE, pas l'entité. La
            # prendre pour un nom affichait « Joueur : » en titre du journal, sans
            # jamais le nom réel. On lit alors la valeur qui suit.
            if candidat.endswith(":"):
                valeur = safe_text(first[bold.end():]).strip(" :")
                candidat = valeur if valeur and not valeur.startswith("<") else ""
            identity_name = candidat[:80] or None

    if not identity_name and event_type not in {"invite_create", "invite_delete"}:
        for label in labels:
            value = _field_value(embed, label)
            if not value:
                continue
            mention = _first_user_ref(value) or _first_role_ref(value) or _first_channel_ref(value)
            identity_name = mention or value.splitlines()[0].strip("*` ")[:80]
            if identity_name:
                break

    if not identity_icon:
        thumb = getattr(embed.thumbnail, "url", None)
        identity_icon = str(thumb) if thumb else None

    return identity_name, identity_id, identity_icon


def _libelles_dacteur_ticket() -> tuple[tuple[str, str], ...]:
    """(titre, libellé d'acteur) des événements de ticket, depuis la source
    unique ``services.tickets.EVENEMENTS_TICKET``. Import différé : ce module
    est importé très tôt dans le boot."""
    try:
        from services.tickets import EVENEMENTS_TICKET
    except Exception:  # pragma: no cover - import circulaire improbable
        return ()
    return tuple(EVENEMENTS_TICKET.values())


class _LibellesDacteurTicket:
    """Évalué au premier usage, pas à l'import : services.tickets importe
    utils.log_service, qui importe ce module."""

    def __iter__(self):
        return iter(_libelles_dacteur_ticket())


_LIBELLES_DACTEUR_TICKET = _LibellesDacteurTicket()


def compact_fields(embed: discord.Embed, *, limit: int = 2200) -> str:
    """Compatibilité : ne conserve que les détails longs, jamais une ligne de métadonnées plate."""
    blocks: list[str] = []
    ignored = {"auteur", "author", "salon", "channel", "membre", "member", "modérateur", "moderateur", "staff", "rôle", "role"}
    # Les libellés d'identité des tickets sont parlants — « Fermé par »,
    # « Transféré par », « Membre concerné » — donc aucun ne figurait dans la
    # liste ci-dessus, et leur valeur contient un saut de ligne (embeds._who
    # rend « <@id> » puis l'identifiant en dessous). La règle « garder tout
    # champ multi-ligne » les réaffichait donc intégralement SOUS la phrase qui
    # venait déjà de les nommer :
    #
    #     « X a fermé le ticket de Y. »
    #     **Fermé par :** X
    #     `123456789012345678`
    #
    # narrative_body a besoin de ces champs pour composer sa phrase ; c'est leur
    # RÉ-AFFICHAGE qu'il faut supprimer, pas les champs.
    ignored |= {
        libelle.casefold()
        for _titre, libelle in _LIBELLES_DACTEUR_TICKET
    }
    ignored.add("membre concerné")
    ignored.add("membre concerne")
    # Les champs courts/longs du dossier de fermeture sont affichés une seule fois
    # dans la narration dédiée (motif) ou la synthèse détaillée (historique).
    if "fermeture du ticket" in (embed.title or "").casefold():
        ignored.add("📝 motif")
    # La mémoire d'arrivée est déjà narrée par narrative_body.
    ignored |= {"mémoire", "memoire", "memory"}
    # Supprimé par est rendu explicitement dans message_delete, pas une
    # deuxième fois comme champ avec l'ID recopié sous la citation.
    if (embed.title or "").casefold().startswith("message supprimé"):
        ignored |= {"supprimé par", "supprime par"}
    # Le contrôle adaptatif a une narration métier dédiée : son score, sa
    # décision et ses signaux sont lisibles dans des lignes courtes ci-dessous.
    # Ne jamais recopier tous ces champs une seconde fois en fin de panneau.
    if "vérification adaptative" in (embed.title or "").casefold():
        ignored |= {
            "décision", "decision", "blocage fort", "signaux non validés",
            "signaux neutres / non disponibles", "moteur",
        }
    for name, value in _field_map(embed):
        low = name.casefold().strip(" :")
        if any(token == low for token in ignored):
            continue
        if low in {"contenu", "content", "avant", "après", "apres"}:
            blocks.append(f"**{name}**\n{_message_quote(value)}")
        elif len(value) > 70 or "\n" in value or low in {"raison", "reason", "changements", "changes", "participants"}:
            blocks.append(f"**{name} :** {value}")
    text = "\n\n".join(blocks)
    return text[:limit]


def _with_id(mention: str) -> str:
    """Garde la mention lisible sans répéter le snowflake dans la phrase."""
    return str(mention or "")


#: Une phrase par événement de ticket. ``{membre}`` est le membre concerné,
#: ``{acteur}`` celui qui agit — les deux diffèrent sur tout ce que fait le
#: staff, et les confondre était l'autre défaut du rendu : « Un membre a fermé
#: le ticket » quand c'est un modérateur qui l'a fermé.
def phrase_nomme_lacteur(evenement: str) -> bool:
    """La phrase de cet événement nomme-t-elle déjà celui qui agit ?

    Symétrique de ``phrase_nomme_le_membre``. Les deux sont nécessaires :
    retirer seulement le doublon du membre laissait celui de l'acteur, et le
    journal disait encore

        « X a fermé le ticket de Y. »
        **Fermé par :** X
        `123456789012345678`
    """
    return "{acteur}" in _PHRASES_TICKET.get(str(evenement), "")


def phrase_nomme_le_membre(evenement: str) -> bool:
    """La phrase de cet événement nomme-t-elle déjà le membre concerné ?

    Sert à ne pas répéter l'information. Avant, un journal de fermeture disait

        « X a fermé le ticket de Y. »
        **Membre concerné :** Y
        `123456789012345678`

    soit le même membre trois fois, dont une en identifiant brut. La règle se
    déduit du gabarit de phrase et non d'une liste tenue à la main : ajouter un
    événement ne peut donc pas réintroduire le doublon.
    """
    return "{membre}" in _PHRASES_TICKET.get(str(evenement), "")


_PHRASES_TICKET: dict[str, str] = {
    "ticket_open": "{membre} a ouvert un ticket.",
    "ticket_close": "{acteur} a fermé le ticket de {membre}.",
    "ticket_autoclose": "Le ticket de {membre} a été fermé automatiquement pour inactivité.",
    "ticket_claim": "{acteur} a pris en charge le ticket de {membre}.",
    "ticket_unclaim": "{acteur} a abandonné la prise en charge du ticket de {membre}.",
    "ticket_member_add": "{acteur} a ajouté {membre} au ticket.",
    "ticket_member_remove": "{acteur} a retiré {membre} du ticket.",
    "ticket_rename": "{acteur} a renommé le salon du ticket.",
    "ticket_transfer": "{acteur} a transféré le ticket à {membre}.",
    "ticket_reopen": "{acteur} a rouvert le ticket de {membre}.",
    "ticket_delete": "Le salon du ticket de {membre} a été supprimé.",
    "ticket_rating": "{membre} a noté le support reçu.",
    "ticket_note": "{acteur} a ajouté une note interne au ticket.",
    "ticket_bump": "{acteur} a relancé {membre} sur son ticket.",
}


def narrative_body(
    embed: discord.Embed,
    *,
    log_type: str,
    identity_name: str | None = None,
    identity_id: int | None = None,
) -> str:
    """Construit le bloc événement narratif et les éventuels détails longs."""
    event_type = canonical_event_type(log_type, embed.title or "", embed.description or "")
    member = _first_user_ref(_field_value(embed, "membre", "auteur", "utilisateur", "cible"))
    if not member and identity_id:
        member = f"<@{identity_id}>"
    moderator = _with_id(
        _first_user_ref(_field_value(embed, *_MODERATOR_LABELS))
    )
    # « catégorie » en dernier : pour un salon, le champ « Salon » arrive avant
    # et gagne ; pour une catégorie, son champ d'identité s'appelle « Catégorie ».
    channel = _first_channel_ref(_field_value(embed, "salon", "channel", "catégorie", "categorie"))
    role = _first_role_ref(_field_value(embed, "rôle", "role"))
    reason = _field_value(embed, "raison", "reason")
    content = _field_value(embed, "contenu", "content")
    before = _field_value(embed, "avant", "before")
    after = _field_value(embed, "après", "apres", "after")
    account_created = _field_value(embed, "compte créé", "compte cree", "account created")
    duration = _field_value(embed, "durée", "duree", "présence", "presence")
    former_roles = _field_value(embed, "rôles avant le départ")

    lines: list[str] = []
    if event_type == "game_reward":
        # Titre et en-tête : jeu, issue et joueur. Corps : gain et transaction,
        # chacun sur sa propre ligne, jamais la même identité répétée.
        recompense = _field_value_exact(embed, "Récompense")
        reference = _field_value_exact(embed, "Référence")
        if recompense:
            lines.append(f"**Récompense :** {recompense}")
        if reference:
            lines.append(f"**Référence :** {reference}")
    elif event_type == "message_delete":
        # L'auteur est déjà dans l'en-tête avec sa photo, et le salon est
        # cliquable. Afficher les deux informations vraiment importantes ici :
        # contenu d'origine et exécuteur, sans répéter des identifiants bruts.
        if content:
            lines.append(_message_quote(content))
        else:
            lines.append("Le contenu du message supprimé n’était pas disponible.")
        delete_actor = _field_value(embed, "supprimé par", "supprime par")
        if delete_actor:
            actor_mention = _first_user_ref(delete_actor)
            if actor_mention:
                lines.append(f"**Supprimé par :** {actor_mention}")
            else:
                # Discord inscrit au journal d'audit toute suppression par un AUTRE
                # compte (bots compris) : sans entrée, c'est l'auteur lui-même.
                # 04/11/2026 : « l'auteur lui-même ou un bot » était vague.
                lines.append("**Supprimé par :** l’auteur du message")
    elif event_type == "message_edit":
        # Auteur + salon sont déjà dans l'en-tête compact : ne pas les répéter
        # dans une phrase supplémentaire.
        if before:
            lines.append(f"**Avant**\n{_message_quote(before)}")
        if after:
            lines.append(f"**Après**\n{_message_quote(after)}")
    elif event_type == "message_bulk":
        count = _field_value_exact(
            embed,
            "Messages supprimés",
            "Nombre de messages",
            "Nombre",
        )
        command = _field_value_exact(embed, "Commande")
        actor = _first_user_ref(moderator) or moderator
        if count:
            sentence = f"**{count} message(s)** ont été supprimé(s)"
        else:
            sentence = "Plusieurs messages ont été supprimés"
        if channel:
            sentence += f" dans {channel}"
        if actor:
            sentence += f" par {actor}"
        else:
            # 27/11/2026 : sans mention identifiée, le texte de « Supprimé par »
            # (« un bot ou un modérateur… ») est dit plutôt que rien.
            par = _field_value_exact(embed, "Supprimé par")
            if par:
                sentence += f" par {par[:1].lower()}{par[1:]}"
        lines.append(sentence + ".")
        if command:
            lines.append(f"**Commande :** {command}")
    elif event_type == "member_join":
        lines.append(f"{member or 'Un membre'} vient de rejoindre le serveur.")
        if account_created:
            lines.append(f"Son compte a été créé le **{account_created}**.")
        memory = _field_value(embed, "mémoire", "memoire", "memory")
        if memory:
            lines.append(f"**Mémoire :** {memory}")
    elif event_type == "member_leave":
        lines.append(f"{member or 'Un membre'} a quitté le serveur.")
        if duration:
            lines.append(f"Présence sur le serveur : **{duration}**.")
        if former_roles:
            lines.append(f"**Rôles avant le départ :** {former_roles}")
    elif event_type == "member_kick":
        lines.append(f"{member or 'Un membre'} a été expulsé" + (f" par {moderator}" if moderator else "") + ".")
        if reason:
            lines.append(f"**Raison :** {reason}")
        if former_roles:
            lines.append(f"**Rôles avant l'expulsion :** {former_roles}")
    elif event_type == "member_ban":
        lines.append(
            f"{member or 'Un membre'} a été banni" + (f" par {moderator}" if moderator else "")
            + (f" pour **{duration}**" if duration else "") + "."
        )
        if reason:
            lines.append(f"**Raison :** {reason}")
    elif event_type == "member_unban":
        lines.append(f"{member or 'Un membre'} a été débanni" + (f" par {moderator}" if moderator else "") + ".")
        if reason:
            lines.append(f"**Raison :** {reason}")
    elif event_type == "member_timeout":
        sentence = f"{member or 'Un membre'} a été mis en timeout"
        if moderator:
            sentence += f" par {moderator}"
        if duration:
            sentence += f" pour **{duration}**"
        lines.append(sentence + ".")
        if reason:
            lines.append(f"**Raison :** {reason}")
    elif event_type == "member_untimeout":
        lines.append(f"Le timeout de {member or 'ce membre'} a été retiré" + (f" par {moderator}" if moderator else "") + ".")
    elif event_type == "member_warn":
        lines.append(f"{member or 'Un membre'} a reçu un avertissement" + (f" de {moderator}" if moderator else "") + ".")
        if reason:
            lines.append(f"**Raison :** {reason}")
        details = _field_value(embed, "détails", "details")
        if details:
            lines.append(details)
    elif event_type in {"role_add", "role_remove"}:
        # Ces logs n'avaient AUCUNE branche narrative : le corps restait
        # entièrement vide, y compris le membre concerné. Le salon de logs
        # bloque déjà toute notification (allowed_mentions=NO_PINGS à
        # l'envoi) : la mention identifie le membre sans jamais le notifier.
        verb = "reçu" if event_type == "role_add" else "perdu"
        lines.append(
            f"{member or 'Un membre'} a {verb} le rôle {role or 'un rôle'}"
            + (f", par {moderator}" if moderator else "")
            + "."
        )
    elif event_type in {"channel_create", "channel_delete", "channel_update"}:
        verb = {"channel_create": "créé", "channel_delete": "supprimé", "channel_update": "modifié"}[event_type]
        # 12/12/2026 : sans identité dans l'en-tête, « Le salon **Un salon** a été créé ».
        nom_brut = _field_value_exact(embed, "Salon", "Catégorie").strip("`")
        entity = identity_name or channel or nom_brut or "Un salon"
        actor = _first_user_ref(moderator) or moderator
        # Une catégorie passe par le même événement. L'annoncer comme « Le salon »
        # envoyait chercher un salon qui n'existe pas.
        categorie = "catégorie" in (embed.title or "").casefold()
        emplacement = _field_value_exact(embed, "Emplacement")
        if emplacement and not categorie:
            # 12/12/2026 : « Le salon vocal #lien dans **Catégorie** » plutôt qu'un nom brut.
            lines.append(f"Le salon {emplacement} a été {verb}" + (f" par {actor}" if actor else "") + ".")
        else:
            lines.append(
                f"{'La catégorie' if categorie else 'Le salon'} **{entity}** a été "
                + (verb + "e" if categorie and verb.endswith("é") else verb)
                + (f" par {actor}" if actor else "")
                + "."
            )
        if event_type == "channel_update":
            # Mêmes raisons que role_update : compact_fields() écarte les valeurs
            # courtes, donc « Salon modifié » ne disait jamais CE QUI avait changé.
            # Les permissions ne sont pas reprises ici : leur champ est
            # multi-ligne, compact_fields le rend déjà en entier.
            for libelle, cle in (
                ("Nom", "nom"),
                ("Catégorie", "dans la catégorie"),
                ("Sujet", "sujet"),
                ("Slowmode", "slowmode"),
            ):
                valeur = _field_value_exact(embed, cle)
                if valeur:
                    lines.append(f"**{libelle} :** {valeur}")
    elif event_type in {"role_create", "role_delete", "role_update"}:
        verb = {"role_create": "créé", "role_delete": "supprimé", "role_update": "modifié"}[event_type]
        # Un mention de rôle (<@&id>) reste toujours cliquable et lisible ; un
        # nom de rôle brut peut contenir des astérisques ou autres caractères
        # qui cassent le markdown quand ils sont eux-mêmes mis en gras.
        entity = role or (f"**{identity_name}**" if identity_name else None) or "Un rôle"
        lines.append(f"Le rôle {entity} a été {verb}" + (f" par {moderator}" if moderator else "") + ".")
        if event_type == "role_update":
            # compact_fields() ignore les valeurs courtes (<70 caractères, pas
            # de saut de ligne) : « Nom » et « Couleur » ne passaient donc
            # jamais, et « Rôle modifié » ne disait jamais CE QUI avait changé.
            nom = _field_value(embed, "nom")
            if nom:
                lines.append(f"**Nom :** {nom}")
            couleur = _field_value(embed, "couleur")
            if couleur:
                lines.append(f"**Couleur :** {couleur}")
            position = _field_value(embed, "position modifiée", "position")
            if position:
                lines.append(f"**Position :** {position}")
            permissions_ajoutees = _field_value(embed, "permissions ajoutées")
            if permissions_ajoutees:
                lines.append(f"**Permissions ajoutées :** {permissions_ajoutees}")
            permissions_supprimees = _field_value(embed, "permissions supprimées")
            if permissions_supprimees:
                lines.append(f"**Permissions retirées :** {permissions_supprimees}")
    elif event_type == "member_update":
        # Seuls les changements de surnom passent par cette branche
        # aujourd'hui (cogs/logs.py). Avant/Après ne sont PAS ajoutés ici :
        # compact_fields() (plus bas) les rend déjà, dans le même style que
        # message_edit — les dupliquer ici les aurait affichés deux fois,
        # sous deux formats différents.
        if before and after:
            lines.append(f"{member or 'Un membre'} a changé de surnom" + (f", par {moderator}" if moderator else "") + ".")
        else:
            lines.append(f"{member or 'Un membre'} a été modifié" + (f" par {moderator}" if moderator else "") + ".")
    elif event_type in {"invite_create", "invite_delete"}:
        # Une seule identité (Créateur) est déjà affichée dans l'en-tête.
        # Les attributs de l'invitation méritent des lignes aérées plutôt que
        # « Responsable · Créateur · Salon · Lien · Expire · Utilisations ».
        code = _field_value_exact(embed, "Code")
        lien = _field_value_exact(embed, "Lien", "URL", "Lien d'invitation")
        expire = _field_value_exact(embed, "Expiration", "Expire", "Expires")
        utilisations = _field_value_exact(
            embed, "Utilisations max", "Utilisations maximum", "Max uses"
        )
        creator = _first_user_ref(_field_value(embed, "créateur", "createur", "creator"))
        # Avec une identité déjà portée par l'en-tête (identity_id), éviter
        # de répéter le créateur dans le corps de la carte.
        if creator and identity_id is None:
            lines.append(f"**Créateur**\n{creator}")
        if channel:
            lines.append(f"**Salon**\n{channel}")
        if code:
            lines.append(f"**Code**\n{code}")
        if lien:
            lines.append(f"**Lien**\n{lien}")
        if expire:
            lines.append(f"**Expiration** · {expire}")
        if utilisations:
            lines.append(f"**Utilisations maximum** · {utilisations}")
        if not lines:
            lines.append(
                "L'invitation a été créée." if event_type == "invite_create"
                else "L'invitation a été supprimée."
            )
    elif event_type.startswith("soundboard_"):
        sound_name = _field_value_exact(embed, "Son", "Nom du son").strip("` ").strip()
        sound_display = f"`{sound_name}`" if sound_name else "ce son"
        actor = _first_user_ref(_field_value(embed, *_MODERATOR_LABELS)) or moderator
        user = _first_user_ref(_field_value(embed, "Utilisateur", "Joué par", "Joue par"))

        if event_type == "soundboard_create":
            lines.append(
                f"Le son {sound_display} a été ajouté"
                + (f" par {actor}" if actor else "")
                + "."
            )
        elif event_type == "soundboard_update":
            lines.append(
                f"Le son {sound_display} a été modifié"
                + (f" par {actor}" if actor else "")
                + "."
            )
        elif event_type == "soundboard_delete":
            lines.append(
                f"Le son {sound_display} a été supprimé"
                + (f" par {actor}" if actor else "")
                + "."
            )
        elif event_type == "soundboard_play":
            sound_channel = _first_channel_ref(
                _field_value(embed, "Salon vocal", "Salon", "Channel")
            )
            lines.append(
                f"{user or 'Un membre'} a joué {sound_display}"
                + (f" dans {sound_channel}" if sound_channel else "")
                + "."
            )

        for field_name, display_name in (
            ("Nom", "Nom"),
            ("Emoji", "Emoji"),
            ("Volume", "Volume"),
        ):
            value = _field_value_exact(embed, field_name)
            if value:
                lines.append(f"**{display_name} :** {value}")

    elif event_type == "guild_update":
        lines.append(f"Les paramètres du serveur ont été modifiés" + (f" par {moderator}" if moderator else "") + ".")
        for label, affichage in (
            ("nom", "Nom"), ("niveau de vérification", "Niveau de vérification"),
            ("délai afk", "Délai AFK"),
        ):
            valeur = _field_value(embed, label)
            if valeur:
                lines.append(f"**{affichage} :** {valeur}")
    elif event_type == "voice_join":
        lines.append(f"{member or 'Un membre'} a rejoint {channel or 'un salon vocal'}.")
    elif event_type == "voice_leave":
        par = _first_user_ref(_field_value_exact(embed, "Déconnecté par"))
        lines.append(
            f"{member or 'Un membre'} " + (f"a été déconnecté de {channel or 'un salon vocal'} par {par}" if par
                                           else f"a quitté {channel or 'un salon vocal'}")
            + (f", après **{duration}**" if duration else "") + "."
        )
    elif event_type == "voice_move":
        # 12/12/2026 : « a été déplacé en vocal » même quand le membre changeait
        # de salon lui-même, et jamais par qui.
        avant, apres = _first_channel_ref(before), _first_channel_ref(after)
        par = _first_user_ref(_field_value_exact(embed, "Déplacé par"))
        trajet = f"de {avant or 'un salon'} à {apres or 'un autre salon'}"
        lines.append(
            f"{member or 'Un membre'} a été déplacé {trajet} par {par}." if par
            else f"{member or 'Un membre'} est passé {trajet}."
        )
    elif event_type == "voice_state":
        par = _first_user_ref(_field_value_exact(embed, "Par"))
        changement = _field_value_exact(embed, "Changement") or "a changé d'état vocal"
        lines.append(
            f"{member or 'Un membre'} : {changement} dans {channel or 'un salon vocal'}"
            + (f" par {par}" if par else "") + "."
        )
    elif event_type in _PHRASES_TICKET:
        # Les quatorze événements de ticket passent ici. Avant, seuls
        # ticket_open et ticket_close avaient leur branche ; les douze autres
        # tombaient dans le `else` final, qui ne sait rendre que
        # ``embed.description`` — or ces embeds n'en ont pas, tout est dans les
        # champs. Résultat mesuré sur le bot booté : un transfert de ticket
        # arrivait avec « Membre concerné » et « Transféré par », et RIEN
        # d'autre. Ni le numéro, ni le salon, ni la référence d'incident.
        #
        # C'est structurel, pas un oubli : compact_fields() écarte
        # délibérément toute valeur de moins de 70 caractères (les
        # métadonnées courtes sont censées être composées en prose ici) et
        # écarte aussi « salon » et « membre » par leur nom. Un champ court
        # ajouté à l'embed n'apparaît donc JAMAIS tant que cette fonction ne
        # le rend pas explicitement.
        base = _strip_identity_prelude(_clean_lines(embed.description), identity_name, identity_id)
        # ``moderator`` (plus haut) se résout sur « modérateur / staff / acteur /
        # créateur ». Les libellés d'acteur des tickets sont parlants — « Fermé
        # par », « Transféré par », « Pris en charge par » — donc AUCUN ne
        # correspond, et le repli `or member` faisait dire à la phrase « X a
        # transféré le ticket à X », le même membre des deux côtés. On relit donc
        # l'acteur sur les libellés réellement utilisés.
        # Mention SEULE, sans son identifiant entre parenthèses : l'en-tête du
        # panneau en affiche déjà un. Répéter des identifiants de dix-huit
        # chiffres dans la phrase est précisément ce qui rendait ces journaux
        # illisibles.
        acteur_ticket = _first_user_ref(_field_value(
            embed, "ouvert par", "fermé par", "ferme par", "pris en charge par",
            "abandonnée par", "abandonnee par", "ajouté par", "ajoute par",
            "retiré par", "retire par", "renommé par", "renomme par",
            "transféré par", "transfere par", "rouvert par", "supprimé par",
            "supprime par", "noté par", "note par", "auteur", "envoyé par",
            "envoye par", "déclencheur", "declencheur",
        )) or moderator
        lines.append(base or _PHRASES_TICKET[event_type].format(
            membre=member or "Un membre",
            acteur=acteur_ticket or "Un membre du staff",
        ))
        # 20/12/2026 : une information par ligne. Le numéro est dans le titre.
        details: list[str] = []
        salon_ticket = _field_value(embed, "salon", "channel")
        if salon_ticket:
            # Le nom brut ne sert que si le salon disparaît (mention « #inconnu »).
            if event_type not in {"ticket_close", "ticket_autoclose", "ticket_delete"}:
                mention = _CHANNEL_MENTION_RE.search(salon_ticket)
                salon_ticket = mention.group(0) if mention else salon_ticket
            details.append(f"**Salon :** {salon_ticket}")
        type_ticket = _field_value(embed, "type")
        if type_ticket:
            details.append(f"**Type :** {type_ticket}")
        # « Avant » et « Après » ne sont PAS dans cette liste, volontairement :
        # compact_fields() les rend déjà en blocs de code (ils font partie de sa
        # courte liste de champs toujours conservés), et les ajouter ici les
        # affichait DEUX fois — une fois dans la ligne de détails, une fois en
        # bloc en dessous. Le bloc de code est le meilleur rendu pour un nom de
        # salon : il ne s'interprète pas et les espaces se voient.
        for libelle, *noms in (
            ("Support", "rôle support", "role support"),
            ("Note", "note"),
            ("Reprise sur", "reprise sur"),
            ("Titulaire retiré", "titulaire retiré", "titulaire retire"),
            ("Précédemment en charge", "précédemment en charge", "precedemment en charge"),
            ("Seuil", "seuil configuré", "seuil configure"),
            ("Suppression automatique", "suppression automatique"),
            ("Longueur", "longueur"),
            ("Ouvert", "ouvert"),
        ):
            # « Ouvert par » est l'acteur, « 🕒 Ouvert » est la date. Le vieux
            # matching par sous-chaîne confondait les deux et affichait le
            # membre + son ID à la place de l'heure d'ouverture.
            valeur = (
                _field_value_exact(embed, *noms)
                if libelle == "Ouvert"
                else _field_value(embed, *noms)
            )
            # À l'ouverture, la date est déjà en pied de carte.
            if valeur and not (libelle == "Ouvert" and event_type == "ticket_open"):
                details.append(f"**{libelle} :** {valeur}")
        if details:
            lines.append("\n".join(details))
        # Ticket fermé : restituer tous les champs courts importants. Sans ce bloc,
        # compact_fields() les écarte (<70 caractères) et les logs n'affichent
        # jamais qui a pris le ticket, les heures ni la durée. Ne pas répéter
        # la ligne de référence ni l'historique long (rendus plus bas).
        if event_type == "ticket_close":
            opener = _field_value_exact(embed, "Membre concerné")
            closer = _field_value_exact(embed, "Fermé par")
            if opener or closer:
                parts = []
                if opener:
                    parts.append(f"**Ouvert par :** {opener}")
                if closer:
                    parts.append(f"**Fermé par :** {closer}")
                lines.append(" · ".join(parts))
            for title, name in (
                ("Ouverture", "Ouverture"),
                ("Fermeture", "Fermeture"),
                ("Pris en charge", "Pris en charge"),
                ("Équipe ayant pris en charge", "Équipe ayant pris en charge"),
                ("Avant première prise en charge", "Avant première prise en charge"),
                ("Durée totale", "Durée totale"),
            ):
                value = _field_value_exact(embed, name)
                if value:
                    lines.append(f"**{title} :** {value}")
            motif = _field_value_exact(embed, "Motif")
            if motif:
                lines.append(f"**Motif :** {motif}")
        raison_ticket = _field_value(embed, "raison", "reason")
        if raison_ticket and raison_ticket not in (base or ""):
            lines.append(f"**Raison :** {raison_ticket}")
        # La référence en dernier et sur sa propre ligne : c'est ce que le
        # staff recopie pour retrouver l'événement en base longtemps après la
        # suppression du salon. Noyée dans la liste de détails, elle serait
        # illisible.
        reference = _field_value(embed, "référence", "reference")
        if reference:
            lines.append(f"**Référence :** {reference}")
    elif (
        (event_type in {"automod", "antiraid", "spam", "raid"} or event_type.startswith("automod_"))
        and "vérification adaptative" in (embed.title or "").casefold()
    ):
        # Le moteur V5 fournit déjà score, seuil, décision, blocages et signaux.
        # La branche AutoMod générique les ignorait, puis remplaçait tout par
        # « Une protection SentriX s'est déclenchée pour ... » : très trompeur
        # pour un contrôle informatif, notamment quand il réussit.
        decision = _field_value_exact(embed, "Décision")
        original = _clean_lines(embed.description)
        scores = re.search(
            r"(\d+(?:[.,]\d+)?)\s*/\s*20\*{0,2}\s*[•·—-]\s*seuil\s*\*{0,2}(\d+(?:[.,]\d+)?)\s*/\s*20",
            original, flags=re.IGNORECASE,
        )
        lines.append("**Contrôle d'entrée du compte**")
        if decision:
            lines.append(f"**Résultat :** {decision}")
        else:
            lines.append("**Résultat :** Vérification effectuée, décision indisponible.")
        if scores:
            lines.append(f"**Score de confiance :** {scores.group(1)}/20 · **Seuil requis :** {scores.group(2)}/20")
        elif original:
            lines.append(f"**Analyse :** {_strip_identity_prelude(original, identity_name, identity_id)[:220]}")
        blockers = _field_value_exact(embed, "Blocage fort")
        if blockers:
            lines.append("**Blocage principal :**\n" + blockers[:650])
        failed = _field_value_exact(embed, "Signaux non validés")
        if failed and failed.casefold() != "aucun":
            # Un signal seul doit rester visible : compact_fields élimine les
            # petits champs, et une image sans contexte ne permet aucun audit.
            lines.append("**Critères non remplis :**\n" + criteres_non_remplis(failed)[:1050])
        elif decision and "non vérifié" in decision.casefold():
            lines.append("**Critères non remplis :** aucun signal individuel renseigné.")
        neutral = _field_value_exact(embed, "Signaux neutres / non disponibles")
        if neutral and neutral.isdecimal() and int(neutral):
            lines.append(f"**Signaux indisponibles (non pénalisants) :** {neutral}")
        if "web" in decision.casefold() and "requise" in decision.casefold():
            lines.append("**Suite :** le membre doit terminer le portail web et le CAPTCHA.")
        elif "non vérifié" in decision.casefold():
            lines.append("**Suite :** accès non vérifié conservé ; une revue staff est possible.")
        elif "vérifié" in decision.casefold():
            lines.append("**Suite :** vérification enregistrée.")
        lines.append("-# Information de vérification : aucune sanction automatique liée à ce score.")
    elif (event_type in {"automod", "antiraid", "spam", "raid"} or event_type.startswith("automod_")) \
            and _field_value_exact(embed, "Statut"):
        # Carte d'incident complète (utils/automod_incident_card, 29/10/2026) :
        # chaque information sur sa ligne, en sections, rien de tronqué en silence.
        # _style_automod_log renomme « Action » en « Sanction » et « Contenu » en « Message ».
        alias = {"Action": ("Action", "Sanction"), "Contenu": ("Contenu", "Message")}

        def ligne(nom: str, libelle: str | None = None) -> str | None:
            valeur = _field_value_exact(embed, *alias.get(nom, (nom,)))
            return f"**{libelle or nom}** · {valeur}" if valeur else None

        # 22/11/2026 : « les logs d'AutoMod sont moches et ne montrent rien ; des
        # émojis, comme Raid Protect ». Mesuré sur le bot booté : un mur de texte
        # sous trois titres (« Incident », « Action », « Récidive »), libellés nus,
        # et la sanction noyée au milieu. La carte s'ouvre maintenant sur CE QUI A
        # ÉTÉ FAIT, en titre, puis le motif encadré, puis le détail ligne à ligne.
        statut = _field_value_exact(embed, "Statut")
        action_txt = _field_value_exact(embed, *alias["Action"])
        # 27/11/2026 (« y a trop de trucs ») : sur la carte d'un blocage par
        # l'AutoMod NATIF de Discord, le titre affiché est déjà « AutoMod natif
        # Discord · Message bloqué » ; le second titre, la ligne Protection et la
        # ligne Action ne faisaient que le répéter. Les cartes SentriX gardent
        # tout : leur titre affiché (« Lien bloqué ») ne porte pas la sanction.
        natif = _field_value_exact(embed, "Protection").casefold() == "automod natif discord"

        def deja_dans_le_titre(_valeur: str) -> bool:
            return natif

        if not natif:
            lines.append(_titre_incident(statut, action_txt, _field_value_exact(embed, "Durée")))
        motif = _field_value_exact(embed, "Motif") or reason
        if motif:
            lines.append("**📝 Motif**\n```\n" + motif.replace("```", "ʼʼʼ")[:900] + "\n```")

        def pastille(emoji: str, nom: str, libelle: str | None = None) -> str | None:
            valeur = ligne(nom, libelle)
            return f"{emoji} {valeur}" if valeur else None

        detail = [
            None if deja_dans_le_titre(_field_value_exact(embed, "Protection")) else pastille("🛡️", "Protection"),
            pastille("📏", "Règle"), pastille("🔎", "Élément détecté"),
            pastille("👤", "Compte"), pastille("💬", "Salon"), pastille("🕒", "Date"),
        ]
        if any(detail):
            lines.append("\n".join(l for l in detail if l))
        contenu = _field_value_exact(embed, *alias["Contenu"])
        # Un long message arrive en plusieurs champs (« Contenu (suite N) »,
        # 1024 caractères chacun) : recollés ici, dans l'ordre, sans perte.
        suites_contenu = [v for n, v in _field_map(embed) if _normalise_field_name(n).startswith("contenu suite")]
        if contenu and suites_contenu:
            contenu = "\n".join([contenu, *suites_contenu])
        if contenu:
            lines.append("**🗨️ Message**\n" + contenu)
        suites = [
            None if deja_dans_le_titre(action_txt) else pastille("⚙️", "Action"), pastille("⏱️", "Durée"), pastille("🗑️", "Messages supprimés"),
            pastille("📶", "Niveau anti-spam"), pastille("📈", "Infractions (1 h)"), pastille("🔁", "Récidive"),
        ]
        if any(suites):
            lines.append("\n".join(l for l in suites if l))
        # Tout autre champ (Raid Protect : mesure, fin, webhook, créateur…) reste
        # visible : une information fournie n'est jamais perdue à la mise en page.
        connus = {_normalise_field_name(n) for n in (
            "Statut", "Compte", "Protection", "Règle", "Motif", "Élément détecté", "Salon", "Date", "Contenu",
            "Message", "Action", "Sanction", "Durée", "Messages supprimés", "Niveau anti-spam",
            "Infractions (1 h)", "Récidive", "Membre", "Raison",
        )}
        autres = [f"**{nom}** · {valeur}" for nom, valeur in _field_map(embed)
                  if _normalise_field_name(nom) not in connus
                  and not _normalise_field_name(nom).startswith("contenu suite")]
        if autres:
            lines.append("**📎 Contexte**\n" + "\n".join(autres))
        return "\n\n".join(part for part in lines if part.strip())[:3900]
    elif event_type in {"automod", "antiraid", "spam", "raid"} or event_type.startswith("automod_"):
        base = _strip_identity_prelude(_clean_lines(embed.description), identity_name, identity_id)
        lines.append(base or f"Une protection SentriX s'est déclenchée pour {member or 'un membre'}.")
        if reason:
            lines.append(f"**Raison :** {reason}")
        # Le message supprimé lui-même : sans lui, le staff ne peut pas juger
        # l'action (déjà cité « > … » par cogs/automod._automod_message_preview).
        preview = _field_value_exact(embed, "Message", "Contenu")
        if preview:
            lines.append(preview if preview.startswith(">") else _message_quote(preview))
        # Détails courts de l'incident (compact_fields ignore les valeurs brèves).
        details = []
        if channel:
            details.append(f"Salon : {channel}")
        supprimes = _field_value(embed, "messages")
        if supprimes:
            details.append(f"Messages supprimés : **{supprimes}**")
        # Libellé exact : « action » en sous-chaîne attrapait « Infr·actions (1h) »
        # et ne trouvait jamais « Sanction ».
        action = _field_value_exact(embed, "Sanction", "Action prise", "Action")
        if action:
            details.append(f"Sanction : **{action}**")
        infractions = _field_value(embed, "infractions")
        if infractions:
            details.append(f"Infractions (1h) : {infractions}")
        if details:
            lines.append(" · ".join(details))
        memory = _field_value(embed, "mémoire", "memoire", "memory")
        if memory:
            lines.append(f"**Mémoire :** {memory}")
    else:
        base = _strip_identity_prelude(_clean_lines(embed.description), identity_name, identity_id)
        if base:
            lines.append(base)

        # New/unknown event types must never render as an empty card merely
        # because all useful fields are short. IDs stay in copy-ID actions.
        fallback_details: list[str] = []
        actor_value = _first_user_ref(_field_value(embed, *_MODERATOR_LABELS))
        if actor_value:
            fallback_details.append(f"Responsable : {actor_value}")
        for field_name, value in _field_map(embed):
            normalized = _normalise_field_name(field_name)
            if normalized in {
                "id", "identifiant", "user id", "member id", "role id",
                "channel id", "message id", "guild id", "audit log id",
            }:
                continue
            if any(token in normalized for token in (
                "modérateur", "moderateur", "responsable", "acteur", "actor", " par"
            )):
                continue
            clean_value = safe_text(value)
            if not clean_value or len(clean_value) > 180:
                continue
            # L'identité est déjà dans l'en-tête (« Salon · #général · id ») :
            # la répéter dans le corps doublait l'information (+lock, +slowmode).
            if identity_id and str(identity_id) in clean_value:
                continue
            detail = f"{field_name} : {clean_value}"
            if detail not in fallback_details:
                fallback_details.append(detail)
            if len(fallback_details) >= 6:
                break
        if fallback_details:
            lines.append(" · ".join(fallback_details))

    # Ajoute uniquement les blocs longs qui n'ont pas déjà été rendus. La comparaison
    # porte sur le CORPS du bloc, pas sur le bloc entier : "**Contenu**\n```texte```"
    # et "```texte```" désignent la même information, et le contenu d'un message
    # supprimé sortait donc deux fois.
    extras = compact_fields(embed, limit=3000)
    if extras:
        existing = "\n\n".join(lines)
        for block in extras.split("\n\n"):
            if not block.strip():
                continue
            body = block.split("\n", 1)[1] if block.startswith("**") and "\n" in block else block
            if body.strip() and body.strip() in existing:
                continue
            # « > #salon » cité alors que la phrase le nomme déjà (déplacement vocal).
            if body.strip().startswith("> ") and body.strip()[2:].strip() in existing:
                continue
            # « **Nom :** valeur » sur une ligne : la valeur déjà narrée ne sort pas deux fois.
            if block.startswith("**") and ":** " in block:
                tail = block.split(":** ", 1)[1].strip()
                if tail and tail in existing:
                    continue
            if block in existing:
                continue
            lines.append(block)

    return "\n\n".join(part for part in lines if part.strip())[:3000]


def _clone_button(item: discord.ui.Button) -> discord.ui.Button | None:
    try:
        kwargs: dict[str, Any] = {
            "label": item.label,
            "style": item.style,
            "emoji": item.emoji,
            "disabled": item.disabled,
        }
        if item.style is discord.ButtonStyle.link:
            kwargs["url"] = item.url
        elif getattr(item, "sku_id", None):
            kwargs["sku_id"] = item.sku_id
        else:
            kwargs["custom_id"] = item.custom_id
        button = discord.ui.Button(**kwargs)
        if item.style is not discord.ButtonStyle.link and not getattr(item, "sku_id", None):
            button.callback = item.callback
        return button
    except Exception:
        logger.exception("SENTRIX V2 clone_button failed")
        return None


def build_rows(old_view: discord.ui.View | None) -> list[discord.ui.ActionRow]:
    if old_view is None:
        return []
    buttons: list[discord.ui.Button] = []
    vus: set[str | None] = set()
    # Boutons qui redisent la carte : le responsable y est mentionné, et le salon
    # a déjà son bouton d'accès. Un salon supprimé garde « Copier l'ID ».
    inutiles = {"Copier l'ID du responsable"}
    if any(getattr(item, "label", None) == "Accéder au salon" for item in old_view.children):
        inutiles.add("Copier l'ID du salon")
    for item in old_view.children:
        brut = getattr(item, "item", item)
        if getattr(brut, "label", None) in inutiles:
            continue
        # 21/12/2026 : deux « Copier l'ID » du même membre (il agit sur lui-même) ont le
        # même custom_id ; Discord refusait la carte entière et le log était perdu.
        custom_id = getattr(brut, "custom_id", None)
        if custom_id is not None and custom_id in vus:
            continue
        vus.add(custom_id)
        # « Copier l'ID » est un DynamicItem, pas un Button : il était jeté ici.
        if isinstance(item, discord.ui.DynamicItem):
            buttons.append(item)
            continue
        if not isinstance(item, discord.ui.Button):
            continue
        button = _clone_button(item)
        if button is None:
            continue
        if button.style is not discord.ButtonStyle.link and not getattr(button, "sku_id", None):
            button.style = discord.ButtonStyle.secondary
        buttons.append(button)
    rows: list[discord.ui.ActionRow] = []
    for start in range(0, len(buttons), 5):
        try:
            rows.append(discord.ui.ActionRow(*buttons[start:start + 5]))
        except Exception:
            logger.exception("SENTRIX V2 action row failed")
    return rows


def _sep() -> discord.ui.Separator:
    spacing_enum = getattr(discord, "SeparatorSpacing", None)
    small = getattr(spacing_enum, "small", None) if spacing_enum is not None else None
    if small is not None:
        try:
            return discord.ui.Separator(spacing=small)
        except (TypeError, ValueError):
            pass
    return discord.ui.Separator()


#: Couleur du liseré des cartes d'incident AutoMod, selon ce qui a été fait.
#: 22/11/2026 : « des bannières en rouge comme Raid Protect ». Le liseré avait été
#: retiré de tous les logs le 31/08 (format neutre) ; il revient sur les cartes
#: d'incident seulement, là où il dit quelque chose. Les avertissements dans les
#: salons restent sans liseré (demande du 22/10/2026).
ACCENT_INCIDENT = {
    "sanction": 0xED4245,   # rouge : une sanction a été appliquée
    "bloque": 0xF39C12,     # orange : message retiré, sans sanction
    "detection": 0xFEE75C,  # jaune : détection seule
    "echec": 0x992D22,      # rouge sombre : la sanction prévue a échoué
}


def _etat_incident(statut: str) -> str | None:
    bas = (statut or "").casefold()
    if not bas:
        return None
    if "échec" in bas or "echec" in bas:
        return "echec"
    if "sanction appliquée" in bas or "action réussie" in bas:
        return "sanction"
    if "bloqué" in bas or "bloque" in bas:
        return "bloque"
    if "détection" in bas or "detection" in bas:
        return "detection"
    return None


def _titre_incident(statut: str, action: str, duree: str) -> str:
    """Le titre de la carte : ce qui a été fait, en un coup d'œil."""
    etat = _etat_incident(statut)
    action = action or ""
    if etat == "sanction":
        derniere = action.split(" · ")[-1] if action else "Sanction"
        icone = {"Exclusion temporaire": "🔇", "Bannissement": "🔨", "Expulsion": "👢",
                 "Avertissement enregistré": "⚠️", "Rôles à risque retirés": "🛡️"}.get(derniere, "🔨")
        titre = f"### {icone} Sanction : {derniere}"
        if duree:
            titre += f" · {duree.split(' · ')[0]}"
    elif etat == "bloque":
        titre = "### 🗑️ Message supprimé"
        if "Avertissement" in action:
            titre += " · ⚠️ averti"
    elif etat == "detection":
        titre = "### 👁️ Détection seule"
    elif etat == "echec":
        titre = "### ❌ Sanction non appliquée"
    else:
        titre = "### 🛡️ Incident AutoMod"
    return titre + (f"\n-# {statut}" if statut else "")



def _accent_for_kind(kind: str) -> int | None:
    accent = COLORS.get(kind)
    if not accent:
        return None
    # COLORS ne porte plus qu'UNE couleur par famille depuis le passage aux bannières
    # transparentes : le liseré du conteneur doit être exactement celle du trait.
    r, g, b = accent
    return (r << 16) | (g << 8) | b


_TRACE_TITLES: dict[str, str] = {
    "member_kick": "Membre expulsé",
    "member_ban": "Membre banni",
    "member_unban": "Membre débanni",
    "member_timeout": "Timeout appliqué",
    "member_untimeout": "Timeout retiré",
    "member_warn": "Avertissement ajouté",
    "member_clear": "Messages nettoyés",
    "message_delete": "Message supprimé",
    "message_edit": "Message modifié",
    "message_bulk": "Suppression multiple",
    "member_join": "Membre arrivé",
    "member_leave": "Membre parti",
    "member_remove": "Membre parti",
    "member_update": "Profil membre modifié",
    "member_roles": "Rôles du membre modifiés",
    "role_add": "Rôle ajouté au membre",
    "role_remove": "Rôle retiré du membre",
    "channel_create": "Salon créé",
    "channel_delete": "Salon supprimé",
    "channel_update": "Salon modifié",
    "pins_update": "Épingles modifiées",
    "role_create": "Rôle créé",
    "role_delete": "Rôle supprimé",
    "role_update": "Rôle modifié",
    "voice_join": "Entrée en vocal",
    "voice_leave": "Sortie du vocal",
    "voice_move": "Déplacement vocal",
    "voice_state": "État vocal modifié",
    "voice_update": "Vocal modifié",
    "soundboard_create": "Son ajouté",
    "soundboard_update": "Son modifié",
    "soundboard_delete": "Son supprimé",
    "soundboard_play": "Son joué",
    "guild_update": "Serveur modifié",
    "ticket_open": "Ticket ouvert",
    "ticket_close": "Ticket fermé",
    "ticket_claim": "Ticket pris en charge",
    "ticket_unclaim": "Prise en charge retirée",
    "ticket_member_add": "Membre ajouté au ticket",
    "ticket_member_remove": "Membre retiré du ticket",
    "ticket_rename": "Ticket renommé",
    "ticket_transfer": "Ticket transféré",
    "ticket_reopen": "Ticket rouvert",
    "ticket_delete": "Ticket supprimé",
    "ticket_rating": "Ticket évalué",
    "ticket_autoclose": "Ticket fermé automatiquement",
    "ticket_note": "Note ajoutée au ticket",
    "ticket_bump": "Ticket relancé",
    "automod_link": "Lien bloqué",
    "automod_invite": "Invitation bloquée",
    "automod_scam": "Arnaque bloquée",
    "automod_word": "Contenu bloqué",
    "automod_mention": "Mentions bloquées",
    "automod_spam": "Spam bloqué",
    "spam_detected": "Spam détecté",
    "spam_purge": "Spam nettoyé",
    "spam_boost": "Renfort anti-raid activé",
    "antiraid": "Protection anti-raid",
    "raid_detected": "Raid détecté",
    "raid_lockdown": "Serveur verrouillé",
    "emoji_update": "Émojis modifiés",
    "invite_create": "Invitation créée",
    "invite_delete": "Invitation supprimée",
    "sticker_update": "Stickers modifiés",
    "webhook_update": "Webhooks modifiés",
    "resource_add": "Ressource ajoutée",
    "resource_remove": "Ressource supprimée",
    "file_delete": "Fichier supprimé",
    "file_upload": "Fichier envoyé",
    "file_blocked": "Fichier bloqué",
}

_TRACE_TOKEN_CODES: dict[str, str] = {
    "member": "MBR",
    "message": "MSG",
    "channel": "CH",
    "role": "ROLE",
    "voice": "VC",
    "soundboard": "SND",
    "guild": "SRV",
    "ticket": "TKT",
    "automod": "AM",
    "spam": "SPAM",
    "raid": "RAID",
    "emoji": "EMJ",
    "invite": "INV",
    "sticker": "STK",
    "webhook": "WH",
    "resource": "RES",
    "file": "FILE",
    "create": "NEW",
    "delete": "DEL",
    "update": "UPD",
    "join": "JOIN",
    "leave": "LEAVE",
    "remove": "REM",
    "add": "ADD",
    "kick": "KICK",
    "ban": "BAN",
    "unban": "UNBAN",
    "timeout": "TO",
    "untimeout": "UNTO",
    "warn": "WARN",
    "clear": "CLR",
    "edit": "EDIT",
    "bulk": "BULK",
    "open": "OPEN",
    "close": "CLOSE",
    "claim": "CLAIM",
    "unclaim": "UNCLAIM",
    "rename": "RENAME",
    "transfer": "MOVE",
    "reopen": "REOPEN",
    "rating": "RATE",
    "autoclose": "AUTO",
    "note": "NOTE",
    "bump": "BUMP",
    "link": "LINK",
    "scam": "SCAM",
    "word": "WORD",
    "mention": "MENTION",
    "detected": "DETECT",
    "purge": "PURGE",
    "lockdown": "LOCK",
    "blocked": "BLOCK",
    "upload": "UP",
}


def _trace_code(event_type: str) -> str:
    event = canonical_event_type(event_type)
    parts = [part for part in str(event or "event").split("_") if part]
    coded = [
        _TRACE_TOKEN_CODES.get(part, re.sub(r"[^A-Z0-9]", "", part.upper())[:4] or "EVT")
        for part in parts
    ]
    return "-".join(coded)[:22] or "EVT"


def _trace_title(event_type: str, fallback: str = "") -> str:
    event = canonical_event_type(event_type, fallback, "")
    if event in _TRACE_TITLES:
        if _carte_groupee(event, fallback):
            return fallback[:120]
        return _TRACE_TITLES[event]
    clean = safe_text(fallback or "").strip()
    if clean and clean.casefold() not in {"journal sentrix", "sentrix"}:
        return clean[:120]
    return str(event or "Événement").replace("_", " ").strip().capitalize()[:120]


def _trace_meta(event_type: str, *, emoji: str = "") -> str:
    """En-tête utilisateur : famille lisible, jamais le code technique interne."""
    event = canonical_event_type(event_type)
    category = category_for(event)
    category_label = CATEGORIES.get(category, category.replace("_", " ").title())
    marker = (emoji or marqueur_evenement(event)).strip()
    prefix = f"{marker} " if marker else ""
    if event == "game_reward":
        category_label = "Jeux"
    if event in {"invite_create", "invite_delete"}:
        # Icône explicite : un lien d'invitation ne doit pas hériter de
        # l'icône « Paramètres » utilisée pour les autres Ressources.
        prefix = "🔗 "
    # L'en-tête d'une carte de journal est de l'HABILLAGE SentriX : son marqueur
    # de famille (📘, 📕, 📗…) venait de log_categories et ne passait par aucune
    # traduction. C'est lui qu'on voyait encore en Unicode alors que le titre et
    # les noms de champs portaient déjà les icônes.
    # La ligne ne contient aucun contenu rapporté : traduire ici est sans risque.
    try:
        from utils.sentrix_emojis import traduire as _icones

        return _icones(f"-# {prefix}{category_label}")
    except Exception:
        return f"-# {prefix}{category_label}"


def _trace_footer(event_type: str, footer: str = "") -> str:
    """Pied compact : aucune référence à Trace/CH-NEW/MSG-DEL côté utilisateur."""
    del event_type
    clean = safe_text(footer)
    clean = re.sub(r"^SentriX\s*(?:Trace)?\s*[•·]\s*", "", clean, flags=re.IGNORECASE).strip()
    return f"SentriX · {clean}" if clean else "SentriX"


#: Un rôle donné à un membre ou retiré d'un membre : l'événement porte sur le
#: MEMBRE, pas sur le rôle. Les traiter comme role_create/role_update affichait
#: « Rôle · <@&identifiant du membre> » — l'identifiant d'un membre rendu comme
#: une mention de rôle (constaté le 08/10/2026 sur +giverole).
_MEMBER_ROLE_EVENTS = frozenset({
    "role_add", "role_remove",
    # Actions staff journalisées par utils.audit_trail.journaliser : leur sujet
    # est un membre, mais leur nom ne commence pas par « member_ » — l'en-tête
    # affichait « Élément · <pseudo brut> » au lieu de « Membre · <@membre> ».
    "warnings_cleared", "levels_xp_set", "economy_grant",
})


def _trace_identity_ref(event_type: str, identity_id: int | None) -> str:
    if not identity_id:
        return ""
    event = canonical_event_type(event_type)
    if event in _MEMBER_ROLE_EVENTS or event == "game_reward":
        return f"<@{identity_id}>"
    if event.startswith("role_"):
        return f"<@&{identity_id}>"
    if event.startswith("channel_") or event == "pins_update":
        return f"<#{identity_id}>"
    if (
        event in {"automod", "antiraid", "spam", "raid"}
        or event.startswith(("message_", "member_", "voice_", "ticket_", "automod_", "spam_", "raid_"))
        or event.startswith("invite_")
    ):
        return f"<@{identity_id}>"
    return ""


def _trace_identity_label(event_type: str) -> str:
    """Libellé humain de l'identité affichée dans SentriX Trace.

    L'ancien rendu disait toujours « Entité Discord », même pour un membre,
    un salon ou un rôle. Trace garde la même structure légère mais nomme ce que
    l'on regarde : le panneau paraît moins générique sans ajouter de bloc.
    """
    event = canonical_event_type(event_type)
    if event == "game_reward":
        return "Joueur"
    if event in {"invite_create", "invite_delete"}:
        return "Créateur"
    if event in _MEMBER_ROLE_EVENTS:
        return "Membre"
    if event.startswith("message_"):
        return "Auteur"
    if event in {"automod", "antiraid", "spam", "raid"} or event.startswith(("member_", "voice_", "ticket_", "automod_", "spam_", "raid_")):
        return "Membre"
    if event.startswith("channel_") or event == "pins_update":
        return "Salon"
    if event.startswith("role_"):
        return "Rôle"
    if event == "guild_update":
        return "Serveur"
    if event.startswith("invite_"):
        return "Créateur"
    if event.startswith("soundboard_"):
        return "Son"
    if event.startswith(("file_", "resource_")):
        return "Élément"
    return "Élément"


def _bold_log_labels_as_badges(content: str) -> str:
    """Preserve real Discord Markdown without inventing inline-code badges.

    The previous regex had double-escaped quantifiers (\\\\*): it matched
    ordinary letters and split titles and role names into random code chips.
    Keep the author's intentional **bold**, headings and clickable mentions.
    Discord's own renderer supplies typography; code chips do not belong here.
    """
    return str(content or "")


def _clean_role_positions(content: str) -> str:
    """Show small role positions as 4 → 17, not grey `4` → `17` tokens.

    Only role-movement summaries use this cleanup. In particular it must never
    touch the original content of deleted or edited user messages.
    """
    return re.sub(r"`([0-9]{1,3})`", r"\1", str(content or ""))

#: Discord limite le TEXTE d'un message Components V2 à 4000 caractères en tout.
#: 26/11/2026 (« fait que ça affiche tout ») : les détails prennent ce que le
#: résumé laisse, au lieu d'un plafond fixe de 2200 qui coupait un message
#: supprimé de 2000 caractères. Marge pour l'en-tête, le titre et le pied.
_TEXTE_CARTE_MAX = 3600


def _budget_details(resume: str) -> int:
    return max(2200, _TEXTE_CARTE_MAX - len(resume or ""))


def _trace_body_parts(body: str) -> tuple[str, str]:
    """Sépare le résumé immédiat des détails longs.

    Les anciens logs empilaient « Détails », l'identité puis le même contexte dans
    plusieurs blocs. Le premier paragraphe devient le résumé lisible en un coup d'œil ;
    le reste reste disponible sans être perdu.
    """
    clean = str(body or "").strip()
    if not clean:
        return "", ""
    parts = [part.strip() for part in clean.split("\n\n") if part.strip()]
    if not parts:
        return "", ""
    resume = parts[0][:1200]
    return resume, "\n\n".join(parts[1:])[:_budget_details(resume)]


def _trace_time_text(embed: discord.Embed) -> str:
    timestamp = getattr(embed, "timestamp", None)
    if timestamp is None:
        return ""
    try:
        return f"<t:{int(timestamp.timestamp())}:R>"
    except Exception:
        return ""



# ---------------------------------------------------------------------------
# SENTRIX TICKET CENTER V2 — présentation structurée dans Discord Components V2.
# Ne modifie aucune permission ni action métier. Les champs du log viennent du
# journal durable des tickets ; aucune identité / durée n'est inventée.
# ---------------------------------------------------------------------------
def _ticket_one_line(value: object, *, max_chars: int = 400) -> str:
    """Préserve les mentions et timestamps Discord, neutralise les faux titres."""
    content = " ".join(str(value or "").split()).strip()
    if len(content) > max_chars:
        content = content[:max_chars - 1] + "…"
    return content or "Non renseigné"


def ticket_close_blocks(embed: discord.Embed, language: str = "fr") -> list[str]:
    """Fermeture lisible en un coup d'œil ; ne jamais inventer de staff.

    La source durable (ticket_events) conserve le détail des opérations.
    Le panneau public de logs n'a besoin que d'identifier qui, quoi, quand
    et pourquoi. Les lignes de « non prise en charge » ne sont pas
    dupliquées dans trois sections.
    """
    exact = lambda *names: _field_value_exact(embed, *names)
    ticket = _ticket_one_line(exact("Ticket"), max_chars=100)
    salon = _ticket_one_line(exact("Salon"), max_chars=190)
    demandeur = _ticket_one_line(exact("Membre concerné"), max_chars=160)
    ferme_par = _ticket_one_line(exact("Fermé par"), max_chars=160)
    ouvert = _ticket_one_line(exact("Ouverture"), max_chars=100)
    ferme = _ticket_one_line(exact("Fermeture"), max_chars=100)
    titulaire = _ticket_one_line(exact("Pris en charge"), max_chars=230)
    equipe = _ticket_one_line(exact("Équipe ayant pris en charge"), max_chars=310)
    delai = _ticket_one_line(exact("Avant première prise en charge"), max_chars=90)
    duree = _ticket_one_line(exact("Durée totale"), max_chars=90)
    motif = _ticket_one_line(exact("Motif"), max_chars=390)
    historique = str(exact("Historique") or "").strip()[:940]
    reference = _ticket_one_line(exact("Référence"), max_chars=75)

    english = language == "en"
    unclaimed = titulaire.casefold() in {
        "non pris en charge", "not claimed", "non renseigné", "unavailable",
    }
    # Un ticket clôturé par le DEMANDEUR n'a pas automatiquement été pris
    # en charge par lui ; seuls l'audit claim et le champ claimed_by prouvent
    # une intervention staff.
    if english:
        blocks = [
            "\n".join((
                "**🎫  Ticket record**",
                f"{ticket} · {salon}",
                f"**Opened by**  {demandeur}  ·  **Closed by**  {ferme_par}",
            )),
            "\n".join((
                "**🕒  Times & duration**",
                f"**Opened:** {ouvert}  ·  **Closed:** {ferme}",
                f"**Duration:** {duree}",
            )),
        ]
        if unclaimed:
            blocks.append("**👥  Support team**\nNot claimed")
        else:
            team = ["**👥  Support team**", f"**Handler:** {titulaire}"]
            if equipe not in {"No staff member recorded", "Non renseigné"} and equipe not in titulaire:
                team.append(f"**Staff involved:** {equipe}")
            if delai not in {"No claim recorded", "Unavailable", "Non renseigné"}:
                team.append(f"**First claim:** {delai} after opening")
            blocks.append("\n".join(team))
        blocks.append("**📝  Closing reason**\n" + discord.utils.escape_markdown(motif))
    else:
        blocks = [
            "\n".join((
                "**🎫  Dossier du ticket**",
                f"{ticket} · {salon}",
                f"**Ouvert par**  {demandeur}  ·  **Fermé par**  {ferme_par}",
            )),
            "\n".join((
                "**🕒  Horaires & durée**",
                f"**Ouverture :** {ouvert}  ·  **Fermeture :** {ferme}",
                f"**Durée totale :** {duree}",
            )),
        ]
        if unclaimed:
            blocks.append("**👥  Équipe de support**\nAucune prise en charge enregistrée")
        else:
            team = ["**👥  Équipe de support**", f"**Responsable :** {titulaire}"]
            if equipe not in {"Aucun membre du staff enregistré", "Non renseigné"} and equipe not in titulaire:
                team.append(f"**Intervenants :** {equipe}")
            if delai not in {"Aucune prise en charge enregistrée", "Durée indisponible", "Non renseigné"}:
                team.append(f"**Première prise :** {delai} après l'ouverture")
            blocks.append("\n".join(team))
        blocks.append("**📝  Motif de fermeture**\n" + discord.utils.escape_markdown(motif))

    # Une chronologie ouverture+fermeture ne répète que les identités déjà
    # affichées. Garder les actions vraiment informatives (claim/transfert,
    # ajout membre, réouverture) pour les dossiers qui en ont.
    actions = [
        line for line in historique.splitlines()
        if any(word in line.casefold() for word in (
            "prise en charge", "claim", "transfert", "transfer",
            "membre ajouté", "membre retiré", "member added", "member removed",
            "renommage", "renamed", "réouverture", "reopened", "note interne",
        ))
    ]
    if actions:
        blocks.append(
            ("**🧭  Recent actions**\n" if english else "**🧭  Dernières actions**\n")
            + "\n".join(actions[-3:])[:660]
        )
    if reference and reference != "Non renseigné":
        blocks.append(
            f"-# {'Tracking reference' if english else 'Référence'} : {reference}"
        )
    return blocks


def _ticket_general_blocks(
    embed: discord.Embed, *, event_type: str, identity_name: str | None,
    identity_id: int | None,
) -> list[str]:
    """Toutes les autres actions de ticket bénéficient du même rythme visuel."""
    text = narrative_body(
        embed, log_type=event_type, identity_name=identity_name,
        identity_id=identity_id,
    ).strip()
    # La référence va en pied de carte (voir WideLogView).
    text = re.sub(r"\n*^\*\*Référence :\*\* .*$", "", text, flags=re.MULTILINE)
    if not text:
        return ["Action de ticket enregistrée."]
    parts = [line.strip() for line in text.splitlines() if line.strip()]
    if not parts:
        return ["Action de ticket enregistrée."]
    introduction = parts[0][:1600]
    remaining = "\n".join(parts[1:])[:2600]
    return [introduction] + ([remaining] if remaining else [])


def _add_ticket_log_content(
    container: discord.ui.Container, embed: discord.Embed, *,
    event_type: str, identity_name: str | None,
    identity_id: int | None, transcript_filename: str | None,
    language: str = "fr",
) -> None:
    """Un seul conteneur : informations, déroulé et transcript téléchargeable."""
    if event_type == "ticket_close" and _field_value_exact(embed, "Fermeture"):
        parts = ticket_close_blocks(embed, language=language)
        # Regrouper l'identité / temps / support, puis motif / historique.
        for index, part in enumerate(parts):
            if index in {1, 3, 4}:
                container.add_item(_sep())
            container.add_item(discord.ui.TextDisplay(part[:1900]))
    else:
        for part in _ticket_general_blocks(
            embed, event_type=event_type, identity_name=identity_name,
            identity_id=identity_id,
        ):
            container.add_item(discord.ui.TextDisplay(part[:2600]))

    if transcript_filename:
        filename = str(transcript_filename).strip()
        # Le composant natif rend le fichier DANS la carte au lieu de
        # le laisser dans un grand rectangle Discord détaché en dessous.
        if filename.startswith("sentrix-ticket-") and filename.endswith("-transcript.txt"):
            container.add_item(_sep())
            container.add_item(discord.ui.TextDisplay(
                ("**📄  Full transcript**\n-# Ticket messages and actions · open or download the TXT file."
                 if language == "en" else
                 "**📄  Transcript complet**\n-# Messages et actions du ticket · fichier TXT à ouvrir ou télécharger.")
            ))
            file_cls = getattr(discord.ui, "File", None)
            if file_cls is not None:
                try:
                    container.add_item(file_cls(media=f"attachment://{filename}"))
                except (TypeError, ValueError, discord.HTTPException):
                    logger.exception("Le composant du transcript ticket est indisponible.")



# ---------------------------------------------------------------- 14/12/2026
# Refonte demandée par Jayden (« les cartes sont dégueulasses, trop de trucs,
# pas d'emojis personnalisés ») : une carte = un titre et une info par ligne.
# 20/12/2026 (« trop de trucs collés, trop de trucs inutiles ») : l'icône reste
# sur le titre seul, la carte respire en blocs séparés (qui et où, détails,
# contenu cité) et aucune information n'est écrite deux fois.

#: Champs qui ne disent rien de plus que le titre, la couleur ou le pied de carte.
_CHAMPS_BRUIT = frozenset({
    "statut", "protection", "date", "arrivée", "arrivee", "id", "identifiant", "user id", "member id",
    "role id", "channel id", "message id", "guild id", "audit log id", "référence", "reference",
})

#: Contenu rapporté : cité tel quel, jamais traduit en icônes. Avant/Après ne sont
#: du contenu que pour un message ; un nom de salon ou un pseudo reste en ligne.
_CHAMPS_CITES = ("contenu", "message", "nouveau contenu", "ancien contenu")
_CHAMPS_CITES_MESSAGE = ("avant", "après", "apres")


def couleur_fiche(event_type: str) -> int:
    """Couleur du liseré : la gravité se lit avant le texte."""
    e = canonical_event_type(event_type)
    if any(m in e for m in ("ban", "raid", "nuke", "automod", "spam", "scam")) and "unban" not in e:
        return 0xE24B4A
    if any(m in e for m in ("kick", "timeout", "warn", "mute")) and "untimeout" not in e:
        return 0xEF9F27
    if any(m in e for m in ("create", "join", "add", "unban", "untimeout", "open", "reward")):
        return 0x1D9E75
    if any(m in e for m in ("update", "edit", "move", "rename", "claim", "transfer")):
        return 0x378ADD
    return 0x888780


def _valeur_automod(bas: str, valeur: str, embed: discord.Embed) -> str:
    """Valeur utile au staff sur une carte AutoMod, "" si elle répète le reste."""
    motif = _field_value_exact(embed, "Motif")
    if bas.startswith("infractions") or (bas == "règle" and motif):
        return ""
    if bas == "élément détecté" and motif and valeur.strip("`") in _field_value_exact(embed, "Contenu", "Message"):
        return ""
    if bas == "récidive":
        return " · ".join(x for x in valeur.split(" · ") if not x.startswith("sur le serveur depuis"))
    if bas == "salon":
        return re.sub(r" · \[ouvrir\]\([^)]*\)", "", valeur)
    return valeur


def fiche_blocs(
    embed: discord.Embed,
    *,
    event_type: str,
    titre: str,
    identity_label: str,
    identity_display: str,
    identity_id: int | None,
) -> list[str]:
    """Blocs de la carte : titre avec qui et où, puis détails et contenus cités."""
    from utils.sentrix_emojis import traduire

    icone_titre = traduire(marqueur_evenement(event_type) or "").strip()
    entete = [f"### {icone_titre} {titre_court(titre)}".replace("###  ", "### ")]
    if identity_display:
        entete.append(f"**{identity_label} :** {identity_display}")
    blocs: list[str] = []
    courtes: list[str] = []

    def clore() -> None:
        if courtes:
            blocs.append("\n".join(courtes))
            courtes.clear()

    automod = event_type in {"automod", "antiraid", "spam", "raid"} or event_type.startswith("automod_")
    emplacement = event_type.startswith("channel_") and _field_value_exact(embed, "Emplacement")
    # Salon supprimé : sa mention est morte, seul son nom reste lisible.
    nom_supprime = re.search(r"\*\*.+\*\*", emplacement or "")
    if nom_supprime and identity_display:
        entete[1] = f"**{identity_label} :** {nom_supprime.group(0)}"
    # Salon créé : « Salon » n'a que le nom brut, la mention est dans « Emplacement ».
    mention_salon = re.match(r"(?:\S+ )?(<#\d+>)", emplacement or "")
    if mention_salon and mention_salon.group(1) not in "\n".join(entete):
        ligne = f"**{identity_label if identity_display else 'Salon'} :** {mention_salon.group(1)}"
        entete[1:2] = [ligne]
    vus: set[str] = set()
    titre_bas = titre.casefold()
    for nom, valeur in _field_map(embed):
        bas = _normalise_field_name(nom)
        valeur = str(valeur or "").strip()
        if not valeur or bas in vus or bas.startswith("contenu suite"):
            continue
        if bas in _CHAMPS_BRUIT and not (bas == "statut" and ("échec" in valeur.casefold() or "echec" in valeur.casefold())):
            continue
        # L'identité est déjà sur sa propre ligne : on ne saute qu'un champ qui ne dit rien
        # d'autre (mention, ID, nom). Un contenu ou une raison qui cite le membre reste.
        # « Supprimé par @auteur » dit qui a agi : ce n'est pas une répétition (revue Codex, PR 777).
        if identity_id and str(identity_id) in valeur and len(valeur) < 120 and not bas.endswith(" par"):
            reste = re.sub(rf"<@!?{identity_id}>|`?{identity_id}`?|\bID\s*:?", "", valeur)
            reste = re.sub(r"\*\*[^*]*\*\*", "", reste).strip(" ·•\n")
            if not reste:
                continue
        if identity_display and bas == _normalise_field_name(identity_label):
            continue
        if bas in {"action", "sanction"} and valeur.casefold() in titre_bas:
            continue
        if automod:
            valeur = _valeur_automod(bas, valeur, embed)
            if not valeur:
                continue
        if emplacement and bas == "type":
            valeur = emplacement.split(" ", 1)[0] if emplacement[0] not in "<*" else valeur
        if emplacement and bas == "emplacement":
            # Le salon est déjà sur la ligne d'identité : il ne reste que sa catégorie.
            categorie = re.search(r"dans (<#\d+>)$", valeur)
            if categorie:
                entete.append(f"**Catégorie :** {categorie.group(1)}")
            continue
        vus.add(bas)
        cites = _CHAMPS_CITES + (_CHAMPS_CITES_MESSAGE if event_type.startswith("message_") else ())
        if bas in cites or bas.startswith(("contenu ", "nouveau contenu", "ancien contenu")):
            # Un long message arrive découpé en « Contenu (suite N) », quel que soit le nom du 1er champ.
            racine = "contenu" if bas in {"contenu", "message"} else bas
            suites = [v for n, v in _field_map(embed) if _normalise_field_name(n).startswith(racine + " suite")]
            texte = "\n".join([valeur, *suites])
            cite = texte if texte.startswith(">") or texte.startswith("```") else _message_quote(texte)
            clore()
            blocs.append(f"**{nom} :**\n{cite}")
        elif "\n" in valeur or len(valeur) > 160:
            courtes.append(f"**{nom} :**\n{valeur}")
        else:
            # Une mention seule garde son ID copiable : elle ne survit pas au départ du membre
            # ou à la suppression du salon (« logs : ID toujours affiché »).
            # Les IDs sont dans les boutons « Copier l'ID » : la ligne garde la mention seule.
            (entete if bas == "salon" else courtes).append(f"**{nom} :** {valeur}")
    clore()
    # La phrase du producteur : seule information s'il n'y a pas de champ, sinon elle
    # porte parfois ce qu'aucun champ ne dit (score et seuil de la vérification…).
    phrase = _strip_identity_prelude(_clean_lines(embed.description), None, identity_id)
    phrase = re.sub(r"^\s*[—–-]\s*", "", phrase or "").strip()
    # Le préambule « **Pseudo** / ID : `…` » redit la ligne d'identité : on l'enlève.
    # Un vrai ID Discord seulement : un compte comme « 17 » n'est pas une identité.
    vrai_id = identity_id if identity_id and len(str(identity_id)) >= 15 else None
    restes = phrase.splitlines()
    while vrai_id and restes and not re.sub(rf"\*\*[^*]*\*\*|ID\s*:|`?{vrai_id}`?", "", restes[0]).strip(" ·•"):
        restes.pop(0)
    phrase = "\n".join(restes).strip()
    # « Toxic a rejoint le serveur. » redit le titre de la carte.
    if re.fullmatch(r"[^\n]{0,80}\ba (?:rejoint|quitté) le serveur\.?", phrase):
        phrase = ""
    blocs.insert(0, "\n".join(entete))
    if phrase and phrase not in "\n".join(blocs):
        blocs.append(couper_a_la_phrase(phrase, 400 if len(blocs) > 1 else 1500))
    if "rôles déplacés" in titre.casefold() or "roles moved" in titre.casefold():
        blocs = [_clean_role_positions(bloc) for bloc in blocs]
    # Discord : 4000 caractères de texte par message, tous blocs confondus.
    reste, gardes = 3800, []
    for bloc in blocs:
        if reste <= 0:
            break
        gardes.append(bloc[:reste])
        reste -= len(bloc)
    return gardes


class WideLogView(discord.ui.LayoutView):
    """SentriX Trace V7 — une lecture en trois zones : identité, événement, actions."""

    def __init__(
        self,
        embed: discord.Embed,
        banner_filename: str,
        old_view: discord.ui.View | None = None,
        accent: int | None = None,
        identity_name: str | None = None,
        identity_id: int | None = None,
        identity_icon: str | None = None,
        emoji: str = "",
        log_type: str = "",
        media_items: list[tuple[str, str, str]] | None = None,
        *,
        guild_id: int | None = None,
        available_attachments: set[str] | None = None,
        ticket_attachment_filename: str | None = None,
        language: str = "fr",
    ) -> None:
        super().__init__(timeout=None)
        # Format neutre : image de 1200x24 presque transparente.
        # Un MediaGallery en tête propose un ratio très large, SANS l'ancienne
        # grande bannière. La photo du membre reste à droite dans Section.
        # Le client Discord garde la maîtrise de la largeur réelle du panneau.
        container = discord.ui.Container()
        if banner_filename:
            strip_gallery = discord.ui.MediaGallery()
            strip_gallery.add_item(media=f"attachment://{banner_filename}")
            container.add_item(strip_gallery)

        event_type = canonical_event_type(
            log_type,
            embed.title or "",
            embed.description or "",
        )
        # Liseré des cartes d'incident AutoMod (voir ACCENT_INCIDENT) : la couleur
        # dit ce qui a été fait avant même de lire.
        if event_type in {"automod", "antiraid", "spam", "raid"} or event_type.startswith("automod_"):
            etat = _etat_incident(_field_value_exact(embed, "Statut"))
            if etat is not None:
                container.accent_colour = discord.Colour(ACCENT_INCIDENT[etat])
                container._sentrix_liseré_voulu = True  # épargné par embeds.clean_view
        title = _trace_title(event_type, embed.title or "")
        if language == "en" and event_type.startswith("ticket_"):
            title = {
                "ticket_open": "Ticket opened", "ticket_close": "Ticket closed",
                "ticket_claim": "Ticket claimed", "ticket_unclaim": "Ticket released",
                "ticket_autoclose": "Ticket automatically closed",
                "ticket_reopen": "Ticket reopened", "ticket_delete": "Ticket deleted",
                "ticket_transfer": "Ticket transferred", "ticket_rename": "Ticket renamed",
                "ticket_member_add": "Member added to ticket",
                "ticket_member_remove": "Member removed from ticket",
                "ticket_rating": "Ticket rated", "ticket_note": "Staff note added",
                "ticket_bump": "Member reminded",
            }.get(event_type, title)
        if event_type.startswith("ticket_"):
            ticket_number = re.search(r"#(\d+)", _field_value_exact(embed, "Ticket"))
            if ticket_number:
                title += f" · #{ticket_number.group(1)}"
        title = re.sub(r"(?i)\bDossier\s*#\d+\s*(?:[—:\-]\s*)?", "", title)
        title = re.sub(r"(?i)\b(?:SX-[A-Z0-9]+|(?:BAN|WARN|MUTE|KICK)-\d+)\b", "", title).strip(" —:-") or "Événement"
        meta = _trace_meta(event_type, emoji=emoji)
        identity_label = _trace_identity_label(event_type)

        # 2 — en-tête compact : vraie mention Discord, suivie de son ID. Une
        # mention ne survit pas au départ du membre ou à la suppression du
        # salon (« @utilisateur inconnu ») : l'ID reste lisible et copiable.
        header_lines = [meta, f"### {titre_court(title)}"]
        identity_ref = _trace_identity_ref(event_type, identity_id)
        # 05/11/2026 : « Membre vérifié — site SentriX » (journal Sécurité)
        # s'affichait « Élément · . » — le pseudo du membre sans sa mention.
        # Quand la description mentionne la personne visée, c'est un membre.
        if not identity_ref and identity_id and identity_label == "Élément" and re.search(
            rf"<@!?{int(identity_id)}>", str(embed.description or "")
        ):
            identity_ref, identity_label = f"<@{int(identity_id)}>", "Membre"
        mention_seule = identity_ref
        if identity_ref:
            identity_ref += _id_chip(identity_id)
        identity_display = identity_ref or (safe_text(identity_name)[:80] if identity_name else "")
        # 04/11/2026 : Discord affiche « @utilisateur-inconnu » (ou « @. ») pour un
        # membre qu'il n'a pas en cache — un nouvel arrivant comme un membre parti.
        # Pour toute mention de MEMBRE, son nom en clair passe devant la mention.
        nom_clair = safe_text(identity_name or "").strip()
        if (
            identity_ref.startswith("<@") and not identity_ref.startswith("<@&")
            and nom_clair and not nom_clair.startswith("<")
        ):
            identity_display = f"**{discord.utils.escape_markdown(nom_clair)[:60]}** · {identity_display}"
        # A role-reorder event may carry a count (17, « 18** ») as its "identity".
        # It is not an individual Discord entity: avoid "Élément · 17".
        compte = identity_display.strip("*` ")
        if title.casefold() in {"rôles déplacés", "roles moved", "rôles échangés"} and compte.isdecimal() and len(compte) < 15:
            identity_display = ""
        if not identity_display and event_type in {"invite_create", "invite_delete"}:
            identity_display = "Non renseigné par Discord"
        context_bits: list[str] = []
        if identity_display:
            context_bits.append(f"**{identity_label}** · {identity_display}")
        if event_type.startswith("message_"):
            channel_ref = _first_channel_ref(_field_value(embed, "salon", "channel"))
            if channel_ref:
                context_bits.append(f"**Salon** · {channel_ref}{_id_chip(_first_snowflake(channel_ref))}")
        if context_bits:
            header_lines.append(" · ".join(context_bits))

        fiche_mode = not event_type.startswith("ticket_")
        blocs: list[str] = []
        if not fiche_mode:
            # 20/12/2026 : le corps du ticket nomme déjà le membre ; le répéter avec
            # sa famille (« Tickets ») et son ID chargeait l'en-tête pour rien.
            header_lines = [f"### {titre_court(title)}"]
        else:
            blocs = fiche_blocs(
                embed, event_type=event_type, titre=title, identity_label=identity_label,
                identity_display=(
                    identity_display if event_type in {"member_join", "member_leave"} else mention_seule or identity_display
                ).replace(_id_chip(identity_id), ""), identity_id=identity_id,
            )
            # Couleur par gravité sur toutes les cartes (le liseré d'incident garde la priorité).
            if not getattr(container, "_sentrix_liseré_voulu", False):
                container.accent_colour = discord.Colour(couleur_fiche(event_type))
                container._sentrix_liseré_voulu = True
            header_lines = [blocs[0]]
        header = _bold_log_labels_as_badges("\n".join(header_lines))
        placed_header = False
        if identity_icon:
            try:
                container.add_item(
                    discord.ui.Section(
                        discord.ui.TextDisplay(header),
                        accessory=discord.ui.Thumbnail(str(identity_icon)),
                    )
                )
                placed_header = True
            except Exception:
                logger.exception("SENTRIX TRACE V7 header section")
        if not placed_header:
            container.add_item(discord.ui.TextDisplay(header))

        for bloc in blocs[1:]:
            container.add_item(discord.ui.TextDisplay(bloc))

        # 3 — résumé d'abord, détails secondaires ensuite. Plus de titre « Détails »
        # vide ou répétitif lorsqu'une seule phrase suffit.
        body = "" if fiche_mode else narrative_body(
            embed,
            log_type=event_type,
            identity_name=identity_name,
            identity_id=identity_id,
        )
        summary, details = _trace_body_parts(body) if body else ("", "")
        # L'auteur est déjà visible juste à côté de sa photo de profil :
        # ne pas le répéter en début de phrase pour les événements vocaux.
        if event_type in {"voice_join", "voice_leave"} and identity_id and summary:
            prefix = f"<@{identity_id}> "
            if summary.startswith(prefix):
                summary = summary[len(prefix):]
                summary = summary[:1].upper() + summary[1:]
        # Role moves need legible numeric positions, not inline code chips.
        if "rôles déplacés" in title.casefold() or "roles moved" in title.casefold():
            summary = _clean_role_positions(summary)
            details = _clean_role_positions(details)
        # Tous les journaux métiers utilisent les mêmes pastilles que les
        # permissions. Ne pas réécrire le Markdown de messages d'utilisateurs
        # supprimés/édités : leur contenu doit rester fidèle à l'original.
        if not event_type.startswith("message_"):
            summary = _bold_log_labels_as_badges(summary)
            details = _bold_log_labels_as_badges(details)
        if event_type.startswith("ticket_"):
            _add_ticket_log_content(
                container, embed, event_type=event_type,
                identity_name=identity_name, identity_id=identity_id,
                language=language,
                transcript_filename=(
                    ticket_attachment_filename
                    if ticket_attachment_filename in set(available_attachments or ())
                    else None
                ),
            )
        else:
            if summary:
                # Pas de grand encadré ni de barre de citation grise sur une action
                # standard. Les citations existantes de messages utilisateur
                # restent inchangées (elles sont créées par narrative_body).
                container.add_item(discord.ui.TextDisplay(summary[:1600]))
            if details:
                container.add_item(discord.ui.TextDisplay(details[:_budget_details(summary)]))

        # Médias seulement après le contexte métier.
        if media_items:
            # An original Discord CDN image URL can expire immediately after
            # message deletion. A gallery using those URLs displays four broken
            # placeholders instead of four photos. Preview ONLY files actually
            # re-uploaded on THIS log message (attachment://).
            attached = set(available_attachments or ())
            media_gallery = discord.ui.MediaGallery()
            gallery_count = 0
            fallback_files: list[tuple[str, str]] = []

            for source, filename, content_type in list(media_items)[:10]:
                source = str(source or "").strip()
                filename = safe_text(filename or "fichier")[:120]
                content_type = str(content_type or "").casefold()
                if not source:
                    continue

                attached_name = source[len("attachment://"):] if source.startswith("attachment://") else ""
                verified_local_image = (
                    content_type.startswith("image/")
                    and attached_name in attached
                    and bool(attached_name)
                ) or (
                    # Stickers et GIFs : URL permanentes, toujours servies.
                    source.startswith(_MEDIAS_PERMANENTS)
                    and content_type.startswith(("image/", "video/"))
                )
                if verified_local_image:
                    try:
                        media_gallery.add_item(media=source)
                        gallery_count += 1
                        continue
                    except Exception:
                        logger.exception(
                            "SENTRIX TRACE V7 media gallery item failed filename=%s type=%s",
                            filename, content_type,
                        )
                fallback_files.append((source, filename))

            if gallery_count:
                try:
                    container.add_item(media_gallery)
                except Exception:
                    logger.exception("SENTRIX TRACE V7 media gallery failed")

            file_cls = getattr(discord.ui, "File", None)
            for source, filename in fallback_files[:5]:
                attached_name = source[len("attachment://"):] if source.startswith("attachment://") else ""
                if file_cls is not None and attached_name and attached_name in attached:
                    try:
                        container.add_item(file_cls(media=source))
                        continue
                    except Exception:
                        logger.exception(
                            "SENTRIX TRACE V7 file component failed filename=%s",
                            filename,
                        )
                if source.startswith("https://"):
                    container.add_item(
                        discord.ui.TextDisplay(
                            f"[Ouvrir {filename}]({source})\n"
                            "-# Aperçu non conservé ; le lien d'origine peut avoir expiré."
                        )
                    )
                else:
                    container.add_item(discord.ui.TextDisplay(f"**{filename}** · Aperçu indisponible"))

        # Footer discret AVANT les actions : les boutons restent réellement tout en
        # bas de la carte, comme une barre d'actions premium, et ne sont plus coupés
        # du contenu utile par une ligne technique.
        footer = safe_text(getattr(embed.footer, "text", None))[:160]
        time_text = _trace_time_text(embed)
        footer_text = _trace_footer(event_type, footer)
        if time_text:
            footer_text = f"{time_text} · {footer_text}"
        if event_type.startswith("ticket_") and not _field_value_exact(embed, "Fermeture"):
            reference = _field_value_exact(embed, "Référence").strip("`")
            footer_text = " · ".join(x for x in ("SentriX", reference, time_text) if x)
        if fiche_mode:
            famille = CATEGORIES.get(category_for(event_type), "")
            heure = time_text or re.sub(r"^SentriX\s*[·•]?\s*", "", _trace_footer(event_type, footer))
            footer_text = " · ".join(x for x in ("SentriX", famille, heure) if x)
        # Plus de référence technique SX/BAN dans les logs visibles.
        # Les numéros internes restent accessibles à la base de données.
        container.add_item(discord.ui.TextDisplay(f"-# {footer_text}"))

        rows = build_rows(old_view)
        if rows:
            try:
                container.add_item(_sep())
            except Exception:
                logger.exception("SENTRIX TRACE V7 actions separator")
            for row in rows:
                container.add_item(row)
        # 04/11/2026 (« enlève l'historique des logs ») : plus de bouton
        # « Historique » sous chaque log, ni de « Débannir » depuis le 23/12/2026.
        self.add_item(container)


def _database_path() -> str:
    return str(config.DATABASE_PATH)


def _ensure_database_parent() -> None:
    path = _database_path()
    if path == ":memory:" or path.startswith("file:"):
        return
    Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def _main_postgres():
    """La base principale si elle tourne sur Postgres : l'historique doit y vivre,
    pas dans un fichier SQLite local que l'autre service ne voit pas."""
    try:
        from database import db as database_module
    except Exception:
        return None
    active = getattr(database_module, "ACTIVE", None)
    if active is not None and getattr(active, "backend", "sqlite") == "postgres" and active._conn is not None:
        return active
    return None


async def ensure_log_storage(force: bool = False) -> None:
    global _DB_READY
    if _DB_READY and not force:
        return
    main = _main_postgres()
    if main is not None:
        await main._conn.executescript(_LOG_SCHEMA)
        _DB_READY = True
        return
    _ensure_database_parent()
    async with aiosqlite.connect(_database_path()) as db:
        await db.execute("PRAGMA busy_timeout = 30000")
        # Uniquement la table d'historique des logs. Le routage (log_config) est créé et
        # migré par database/db.py sur la connexion principale du bot.
        await db.executescript(_LOG_SCHEMA)
        await db.commit()
    _DB_READY = True


def _field_id(embed: discord.Embed, labels: tuple[str, ...]) -> int | None:
    for field in embed.fields:
        name = str(field.name or "").casefold()
        if any(label in name for label in labels):
            sid = _first_snowflake(field.value)
            if sid is not None:
                return sid
    return None


def extract_history_ids(embed: discord.Embed, log_type: str = "") -> tuple[int | None, int | None]:
    # Journal de message : la cible est l'auteur. Sans lui, l'ID du salon était
    # enregistré comme membre et « History » cherchait l'historique du salon.
    event_type = canonical_event_type(log_type, embed.title or "", embed.description or "")
    labels = (
        tuple(l for l in _TARGET_LABELS if l not in {"salon", "channel"})
        if event_type.startswith("message_") else _TARGET_LABELS
    )
    target_id = _field_id(embed, labels)
    moderator_id = _field_id(embed, _MODERATOR_LABELS)
    if target_id is None:
        target_id = _first_snowflake(embed.description)
    return target_id, moderator_id


def _history_description(embed: discord.Embed) -> str:
    parts: list[str] = []
    if embed.description:
        parts.append(safe_text(embed.description))
    for name, value in _field_map(embed):
        parts.append(f"{name}: {value}")
        if len("\n".join(parts)) >= 1800:
            break
    return "\n".join(parts)[:1800]


async def _record_log(*, guild_id: int, log_type: str, kind: str, embed: discord.Embed) -> None:
    await ensure_log_storage()
    target_id, moderator_id = extract_history_ids(embed, log_type)
    main = _main_postgres()
    if main is not None:
        await main.execute(
            "INSERT INTO logs (guild_id,log_type,banner_kind,target_id,moderator_id,title,description,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (int(guild_id), str(log_type), str(kind), target_id, moderator_id, safe_text(embed.title)[:300], _history_description(embed), int(time.time())),
        )
        return
    async with aiosqlite.connect(_database_path()) as db:
        await db.execute("PRAGMA busy_timeout = 30000")
        await db.execute(
            "INSERT INTO logs (guild_id,log_type,banner_kind,target_id,moderator_id,title,description,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (int(guild_id), str(log_type), str(kind), target_id, moderator_id, safe_text(embed.title)[:300], _history_description(embed), int(time.time())),
        )
        await db.commit()


async def _record_log_safe(**kwargs: Any) -> None:
    try:
        await _record_log(**kwargs)
    except Exception:
        logger.exception("Historique SQLite du log ignoré après échec")


def _schedule_history(channel: discord.abc.Messageable, embed: discord.Embed, log_type: str, kind: str) -> None:
    guild_id = getattr(getattr(channel, "guild", None), "id", None)
    if guild_id is None:
        return
    try:
        asyncio.create_task(_record_log_safe(guild_id=int(guild_id), log_type=log_type, kind=kind, embed=embed.copy()))
    except RuntimeError:
        logger.debug("Aucune boucle asyncio active pour l'historique des logs.")


def _copier_fichiers(files: list[discord.File]) -> list[tuple[bytes, str, bool, str | None]]:
    """Contenu des pièces jointes, lu une fois AVANT le premier envoi.

    04/11/2026 : un webhook refusé (NotFound) ferme les fichiers après son essai ;
    le repli « envoi par le bot » repartait avec des fichiers fermés et le log
    était perdu (« I/O operation on closed file », des dizaines par heure en
    production). Chaque tentative reçoit désormais des fichiers neufs.
    """
    copies = []
    for item in files:
        try:
            item.fp.seek(0)
            donnees = item.fp.read()
        except Exception:  # noqa: BLE001 — fichier déjà inutilisable : on l'écarte
            logger.warning("Pièce jointe de log illisible : %s", getattr(item, "filename", "?"))
            continue
        copies.append((
            donnees, str(getattr(item, "filename", "") or "fichier"),
            bool(getattr(item, "spoiler", False)), getattr(item, "description", None),
        ))
    return copies


def _fichiers_neufs(copies: list[tuple[bytes, str, bool, str | None]]) -> list[discord.File]:
    import io

    return [
        discord.File(io.BytesIO(donnees), filename=nom, spoiler=spoiler, description=description)
        for donnees, nom, spoiler, description in copies
    ]


_AGE_COMPTE = re.compile(r"compte âgé d'au moins (\d+)\s*(heure|jour)s?", re.IGNORECASE)


def criteres_non_remplis(texte: str) -> str:
    """« Points à examiner » listait des critères écrits au positif (« Profil avec
    avatar ») alors qu'ils ne sont PAS remplis, et les cinq seuils d'âge à la suite.
    04/11/2026 : chaque critère manqué porte ❌, et l'âge tient sur une ligne."""
    lignes = [l.strip().lstrip("•-*· ").strip() for l in str(texte or "").splitlines() if l.strip()]
    ages, autres = [], []
    for ligne in lignes:
        trouve = _AGE_COMPTE.search(ligne)
        if trouve:
            heures = int(trouve.group(1)) * (24 if trouve.group(2).lower().startswith("jour") else 1)
            ages.append((heures, trouve.group(1), trouve.group(2).lower()))
        else:
            autres.append(ligne)
    sortie = [f"❌ {ligne}" for ligne in autres]
    if ages:
        _h, nombre, unite = min(ages)
        if int(nombre) == 1:
            duree = "d'une heure" if unite.startswith("heure") else "d'un jour"
        else:
            duree = f"de {nombre} {unite}s"
        sortie.insert(0, f"❌ Compte créé il y a moins {duree}")
    return "\n".join(sortie)


def _rewind_file(file: discord.File | None) -> None:
    if file is None:
        return
    try:
        file.fp.seek(0)
    except Exception:
        logger.warning("Étape non critique ignorée dans _rewind_file", exc_info=True)


# =============================================================================
# Salons de logs devenus inaccessibles
# =============================================================================
#
# Mesuré en production le 2026-09-26 : deux salons répondaient 403 « Missing
# Access » à CHAQUE évènement journalisable, et chaque échec imprimait une
# trace complète. Le garde log_service.validate_channel passe pourtant avant
# l'envoi — il lit `channel.permissions_for(me)`, donc le cache local, que
# Discord contredit quand les permissions ont changé sans que la passerelle
# l'ait encore répercuté.
#
# Un 403 ou un 404 sur un envoi n'est pas une panne passagère : il ne se
# résoudra pas au prochain évènement. On retient donc le salon pendant un
# moment, on cesse d'essayer, et on ne journalise qu'UNE ligne lisible au lieu
# d'une trace par message. La quarantaine expire d'elle-même : si un
# administrateur rétablit l'accès, les logs repartent sans intervention.

QUARANTAINE_SECONDES = 900.0
_SALONS_INACCESSIBLES: dict[int, float] = {}
_ECHECS_PERMANENTS: dict[int, int] = {}


def salon_inaccessible(channel_id: int | None) -> bool:
    """Vrai tant que ce salon est en quarantaine."""
    if channel_id is None:
        return False
    expire = _SALONS_INACCESSIBLES.get(int(channel_id))
    if expire is None:
        return False
    if time.monotonic() >= expire:
        _SALONS_INACCESSIBLES.pop(int(channel_id), None)
        return False
    return True


def echecs_permanents(channel_id: int | None) -> int:
    """Nombre d'échecs définitifs constatés sur ce salon depuis le démarrage."""
    return _ECHECS_PERMANENTS.get(int(channel_id), 0) if channel_id is not None else 0


def oublier_salon(channel_id: int | None) -> None:
    """Lève la quarantaine — appelé quand la configuration change."""
    if channel_id is None:
        return
    _SALONS_INACCESSIBLES.pop(int(channel_id), None)
    _ECHECS_PERMANENTS.pop(int(channel_id), None)


def _est_definitif(exc: discord.HTTPException) -> bool:
    """403 et 404 ne se corrigent pas tout seuls au prochain message.

    Tout le reste — 429, 5xx, coupure réseau — mérite d'être réessayé et
    gardé avec sa trace, parce que c'est réellement inattendu.
    """
    return getattr(exc, "status", None) in (403, 404)


def _mettre_en_quarantaine(channel_id: int | None, exc: discord.HTTPException) -> int:
    if channel_id is None:
        return 0
    identifiant = int(channel_id)
    compte = _ECHECS_PERMANENTS.get(identifiant, 0) + 1
    _ECHECS_PERMANENTS[identifiant] = compte
    premiere = identifiant not in _SALONS_INACCESSIBLES
    _SALONS_INACCESSIBLES[identifiant] = time.monotonic() + QUARANTAINE_SECONDES
    if premiere:
        # Une seule ligne, sans trace : elle dit le salon, la cause et le geste
        # qui répare. Une trace de pile n'apprend rien sur une permission
        # Discord manquante, et répétée elle masque les vraies erreurs.
        logger.error(
            "Logs suspendus pour le salon %s : Discord répond %s (%s). "
            "Vérifiez que SentriX voit ce salon et peut y écrire, ou changez-le "
            "dans +setup. Nouvel essai automatique dans %d minutes.",
            identifiant, getattr(exc, "status", "?"),
            getattr(exc, "text", None) or type(exc).__name__,
            int(QUARANTAINE_SECONDES // 60),
        )
    return compte


async def send_wide_log(
    channel: discord.abc.Messageable,
    embed: discord.Embed,
    *,
    log_type: str,
    old_view: discord.ui.View | None = None,
    extra_file: discord.File | None = None,
    extra_files: list[discord.File] | None = None,
    media_items: list[tuple[str, str, str]] | None = None,
    identity_name: str | None = None,
    identity_id: int | None = None,
    identity_icon: str | None = None,
    sender_profile: dict | None = None,
    language: str = "fr",
) -> bool:
    """Envoie un log compact Components V2 avec avatar et actions."""
    if salon_inaccessible(getattr(channel, "id", None)):
        logger.debug(
            "SXTRACE 6 TRANSPORT phase=skip channel=%s reason=QUARANTAINE",
            getattr(channel, "id", "?"),
        )
        return False
    log_runtime_capabilities()
    event_type = canonical_event_type(log_type, embed.title or "", embed.description or "")
    _category, emoji, kind = resolve(event_type, embed.title or "", embed.description or "")
    # Un seul bandeau gris presque transparent pour TOUTES les catégories,
    # y compris la modération, le vocal, les messages, rôles et tickets.
    # Le type d'événement ne modifie jamais son apparence.
    banner_filename = ""
    banner_path = None
    payload_file_candidates = ([extra_file] if extra_file is not None else []) + list(extra_files or [])
    # Ne jamais sacrifier un fichier de message pour une décoration : Discord
    # limite à 10 fichiers, et chaque MediaGallery doit référencer un fichier.
    if len(payload_file_candidates) < 10:
        try:
            banner_path = get_premium_log_banner(event_type, embed.title or "")
            banner_filename = BANNER_FILENAME
        except (OSError, ValueError):
            logger.exception("Bande neutre indisponible : log envoyé sans bande.")

    logger.debug(
        "SXTRACE 6 TRANSPORT phase=enter channel=%s log_type=%s event_type=%s kind=%s "
        "decorative_banner=disabled",
        getattr(channel, "id", "?"), log_type, event_type, kind,
    )

    guild = getattr(channel, "guild", None)
    identity_name, identity_id, identity_icon = derive_identity(
        embed,
        log_type=event_type,
        guild=guild if isinstance(guild, discord.Guild) else None,
        identity_name=identity_name,
        identity_id=identity_id,
        identity_icon=identity_icon,
    )

    try:
        view = WideLogView(
            embed,
            banner_filename,
            old_view,
            _accent_for_kind(kind),
            identity_name,
            identity_id,
            identity_icon,
            emoji,
            event_type,
            media_items,
            guild_id=int(guild.id) if guild is not None else None,
            available_attachments={
                str(getattr(f, "filename", "") or "")
                for f in ([extra_file] if extra_file is not None else []) + list(extra_files or [])
                if getattr(f, "filename", None)
            },
            language=language,
            ticket_attachment_filename=(
                str(getattr(extra_file, "filename", "") or "")
                if event_type == "ticket_close" and extra_file is not None
                else None
            ),
        )
    except Exception as exc:
        logger.error(
            "SXTRACE 6 TRANSPORT phase=abort reason=VIEW_BUILD_FAILED type=%s",
            type(exc).__name__,
        )
        logger.error("SENTRIX TRACE FAILED construction type=%s message=%s\n%s", type(exc).__name__, exc, traceback.format_exc())
        return False

    # Discord doit recevoir la bande avec la carte. Les vrais médias
    # restent conservés en priorité ; un message avec 10 fichiers ne réserve
    # aucune place pour la décoration.
    files: list[discord.File] = (
        [discord.File(str(banner_path), filename=banner_filename)]
        if banner_path is not None else []
    )
    payload_files: list[discord.File] = payload_file_candidates

    seen_names: set[str] = set()
    for candidate in payload_files:
        filename = str(getattr(candidate, "filename", "") or "")
        if not filename or filename in seen_names:
            continue
        seen_names.add(filename)
        _rewind_file(candidate)
        files.append(candidate)
        if len(files) >= 10:
            break

    logger.debug(
        "SXTRACE 6 TRANSPORT phase=before-send channel=%s event_type=%s files=%s view=%s",
        getattr(channel, "id", "?"), event_type, len(files), type(view).__name__,
    )
    copies = _copier_fichiers(files)
    try:
        message = None
        if sender_profile and sender_profile.get("enabled"):
            from utils.log_sender_profiles import send_with_profile
            message = await send_with_profile(
                channel, view, _fichiers_neufs(copies), sender_profile, allowed_mentions=NO_PINGS,
            )
        if message is None:
            # Fichiers neufs : ceux du webhook ont pu être fermés par son échec.
            message = await channel.send(view=view, files=_fichiers_neufs(copies), allowed_mentions=NO_PINGS)
        logger.debug(
            "SXTRACE 6 TRANSPORT phase=after-send channel=%s event_type=%s message_id=%s",
            getattr(channel, "id", "?"), event_type, getattr(message, "id", "?"),
        )
        flags_value = int(getattr(getattr(message, "flags", None), "value", 0) or 0)
        logger.debug(
            "SENTRIX LOG V2 SUCCESS message_id=%s type=%s kind=%s components_v2=%s",
            getattr(message, "id", "?"), event_type, kind, bool(flags_value & 32768),
        )
        _schedule_history(channel, embed, event_type, kind)
        return True
    except discord.HTTPException as exc:
        logger.debug(
            "SXTRACE 6 TRANSPORT phase=send-failed channel=%s reason=HTTP status=%s code=%s",
            getattr(channel, "id", "?"), getattr(exc, "status", None), getattr(exc, "code", None),
        )
        if _est_definitif(exc):
            _mettre_en_quarantaine(getattr(channel, "id", None), exc)
        else:
            logger.error(
                "SENTRIX TRACE FAILED HTTP status=%s code=%s text=%r\n%s",
                getattr(exc, "status", None), getattr(exc, "code", None),
                getattr(exc, "text", None), traceback.format_exc(),
            )
    except Exception as exc:
        logger.error(
            "SXTRACE 6 TRANSPORT phase=send-failed channel=%s reason=%s",
            getattr(channel, "id", "?"), type(exc).__name__,
        )
        logger.error("SENTRIX TRACE FAILED type=%s message=%s\n%s", type(exc).__name__, exc, traceback.format_exc())
    return False


# upsert_log_config SUPPRIMÉ : il écrivait le routage sur une connexion aiosqlite
# distincte de bot.db, avec un schéma sans updated_at. Le seul point d'écriture est
# désormais log_service.set_log_config.


async def fetch_log_history(guild_id: int, target_id: int, limit: int = 10) -> list[dict[str, Any]]:
    await ensure_log_storage()
    safe_limit = max(1, min(int(limit), 50))
    main = _main_postgres()
    if main is not None:
        rows = await main.fetchall(
            "SELECT id,guild_id,log_type,banner_kind,target_id,moderator_id,title,description,created_at "
            "FROM logs WHERE guild_id=? AND target_id=? ORDER BY created_at DESC,id DESC LIMIT ?",
            (int(guild_id), int(target_id), safe_limit),
        )
        return [dict(zip(row.keys(), row)) for row in rows]
    async with aiosqlite.connect(_database_path()) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA busy_timeout = 30000")
        cursor = await db.execute(
            "SELECT id,guild_id,log_type,banner_kind,target_id,moderator_id,title,description,created_at "
            "FROM logs WHERE guild_id=? AND target_id=? ORDER BY created_at DESC,id DESC LIMIT ?",
            (int(guild_id), int(target_id), safe_limit),
        )
        rows = await cursor.fetchall()
        await cursor.close()
    return [dict(row) for row in rows]


async def fetch_log_history_page(
    guild_id: int,
    target_id: int,
    *,
    offset: int = 0,
    limit: int = 4,
    event_types: tuple[str, ...] | None = None,
) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
    """Pagination de l'historique à travers le backend canonique (Postgres/SQLite)."""
    await ensure_log_storage()
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(int(limit), 20))
    filters = tuple(str(item) for item in (event_types or ()))
    where = "guild_id=? AND target_id=?"
    params: list[Any] = [int(guild_id), int(target_id)]
    if filters:
        where += " AND log_type IN (" + ",".join("?" for _ in filters) + ")"
        params.extend(filters)
    summary_sql = (
        "SELECT log_type, COUNT(*) AS n FROM logs "
        "WHERE guild_id=? AND target_id=? GROUP BY log_type"
    )
    count_sql = f"SELECT COUNT(*) AS n FROM logs WHERE {where}"
    records_sql = (
        "SELECT id,guild_id,log_type,banner_kind,target_id,moderator_id,title,description,created_at "
        f"FROM logs WHERE {where} ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?"
    )
    main = _main_postgres()
    if main is not None:
        summary_rows = await main.fetchall(summary_sql, (int(guild_id), int(target_id)))
        count_row = await main.fetchone(count_sql, tuple(params))
        rows = await main.fetchall(records_sql, tuple(params) + (safe_limit, safe_offset))
        counts = {str(row["log_type"]): int(row["n"]) for row in summary_rows}
        return [dict(zip(row.keys(), row)) for row in rows], int(count_row["n"] if count_row else 0), counts

    async with aiosqlite.connect(_database_path()) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA busy_timeout = 30000")
        async with db.execute(summary_sql, (int(guild_id), int(target_id))) as cursor:
            counts = {str(row["log_type"]): int(row["n"]) for row in await cursor.fetchall()}
        async with db.execute(count_sql, tuple(params)) as cursor:
            count_row = await cursor.fetchone()
        async with db.execute(records_sql, tuple(params) + (safe_limit, safe_offset)) as cursor:
            rows = [dict(row) for row in await cursor.fetchall()]
    return rows, int(count_row["n"] if count_row else 0), counts


__all__ = [
    "FALLBACK_ENABLED", "NO_PINGS", "WideLogView", "build_rows", "compact_fields",
    "derive_identity", "ensure_log_storage", "extract_history_ids", "fetch_log_history",
    "fetch_log_history_page",
    "log_runtime_capabilities", "narrative_body", "safe_text", "send_wide_log",
]

"""Coffre des messages « vitrine » : règlement, annonces, panneaux.

30/12/2026 (Jayden) : « SentriX refait les messages des salons config et restaure bien
tout ». Le même jour : un panneau d'un autre bot n'est refait que si SentriX sait le
faire marcher (tickets) ; sinon rien, plutôt qu'un texte sans ses boutons.
Un salon supprimé emporte ses messages : il faut les avoir copiés AVANT. La copie se
prend avec l'empreinte du serveur ; après un raid, chaque message est reposté par
SentriX dans le salon recréé.

Gardé : les salons où les membres lisent sans pouvoir écrire, et les panneaux SentriX
où qu'ils soient. Jamais les discussions, ni les salons de logs ou de tickets.
shortcut: les images jointes ne sont pas copiées (leur lien meurt avec le message) ;
à ajouter si on dispose d'un stockage de fichiers.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import discord
from discord.http import Route

logger = logging.getLogger(__name__)

TABLE = "sentrix_coffre_messages"
SCHEMA = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
    message_id INTEGER PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    contenu_json TEXT NOT NULL,
    ecrit_le INTEGER NOT NULL,
    vu_le INTEGER NOT NULL,
    supprime_le INTEGER NOT NULL DEFAULT 0
)"""

MESSAGES_PAR_SALON = 15
SALONS_PAR_SERVEUR = 40
TAILLE_MAX = 20_000
#: Un message plus récent peut venir du raid lui-même : il attend le tour suivant.
AGE_MIN_S = 600
#: Une modification ne change pas last_message_id : relecture complète une fois par jour.
RELECTURE_S = 24 * 3600
#: Salon supprimé pour de bon ou serveur quitté : plus relu, donc effacé (même durée que l'empreinte).
CONSERVATION_S = 7 * 24 * 3600
#: Ce qu'un membre sanctionné (ou un webhook) a publié la veille du raid n'est pas reposté.
#: Plus ancien, c'est souvent le règlement écrit par un admin dont le compte a été volé.
SUSPECT_S = 24 * 3600
V2, SILENCIEUX = 1 << 15, 1 << 12

#: Panneaux SentriX (guild_id, channel_id, message_id), et ce qui les rend actifs.
PANNEAUX = {
    "notification_role_panels": "", "sentrix_role_panels": "", "sentrix_public_activity_panels": "",
    "sentrix_reaction_role_panels": "", "reaction_role_panels": "", "self_role_panels": "",
    "platform_role_menus": "", "shop_panels": "", "bot_tracker_panels": "",
    "giveaways_v2": " AND status='actif'", "giveaways": " AND status='actif'",
}
#: Panneaux que leur module republie lui-même après un raid : les reposter ferait un doublon.
REGENERES = (
    ("ticket_panels_v2", "message_id"),
    ("automatic_verification_panel_messages_v5", "verify_message_id"),
    ("automatic_verification_panel_messages_v5", "trap_message_id"),
)
_LOGS_RE = re.compile(r"log|journal|audit|transcript", re.IGNORECASE)
_TICKET_RE = re.compile(r"ticket", re.IGNORECASE)
_ID_RE = re.compile(r"\d{17,20}")
_PIECE_JOINTE_RE = re.compile(r"^(?:attachment://|https://(?:cdn|media)\.discordapp\.(?:com|net)/(?:ephemeral-)?attachments/)")


async def installer(db) -> None:
    await db.execute(SCHEMA)
    await db.execute(f"CREATE INDEX IF NOT EXISTS idx_{TABLE}_guild ON {TABLE} (guild_id, channel_id)")


# ------------------------------------------------------------------ QUELS SALONS


def est_vitrine(channel: discord.TextChannel) -> bool:
    """Des membres le lisent sans pouvoir y écrire ; une petite équipe (< 10 %) peut y publier."""
    guild = channel.guild
    everyone = guild.default_role
    refus = channel.overwrites_for(everyone)
    if refus.send_messages is not False and refus.view_channel is not False:
        return False
    lisible = False
    for role in [everyone, *(r for r in channel.overwrites if isinstance(r, discord.Role) and r != everyone)]:
        base = role.permissions
        if role.managed or base.administrator or base.manage_guild or base.manage_messages or base.moderate_members:
            continue
        droits = channel.permissions_for(role)
        if droits.view_channel and droits.send_messages:
            if role == everyone or not guild.chunked or len(role.members) * 10 > (guild.member_count or 0):
                return False
        elif droits.view_channel:
            lisible = True
    return lisible


# ------------------------------------------------------------------ COPIE


def _lien(valeur: Any) -> str | None:
    url = valeur.get("url") if isinstance(valeur, dict) else None
    return url if url and not _PIECE_JOINTE_RE.match(url) else None


def _embed(brut: dict[str, Any]) -> dict[str, Any] | None:
    if brut.get("type", "rich") != "rich":
        return None  # aperçu d'un lien : Discord le refait tout seul
    propre = {k: brut[k] for k in ("title", "description", "url", "color", "timestamp", "fields") if brut.get(k)}
    for cle in ("image", "thumbnail"):
        if _lien(brut.get(cle)):
            propre[cle] = {"url": _lien(brut[cle])}
    for cle, texte in (("footer", "text"), ("author", "name")):
        if (brut.get(cle) or {}).get(texte):
            propre[cle] = {
                k: v for k, v in brut[cle].items() if k in (texte, "url", "icon_url") and not _PIECE_JOINTE_RE.match(str(v))
            }
    return propre if set(propre) - {"color", "timestamp", "url"} else None


def _composants(bruts: list[dict[str, Any]], sien: bool) -> list[dict[str, Any]]:
    """Composants renvoyables. ``sien`` : les boutons de SentriX remarchent (même custom_id) ;
    ceux d'un autre bot ne répondraient jamais, seuls ses liens sont gardés."""
    sortie: list[dict[str, Any]] = []
    for brut in bruts or []:
        c = {k: v for k, v in brut.items() if k != "id" and v is not None}
        type_ = c.get("type")
        if type_ == 2 or type_ in (3, 5, 6, 7, 8):
            if sien:
                sortie.append(c)
            elif type_ == 2 and c.get("style") == 5:
                # L'emoji personnalisé d'un autre bot ferait refuser tout le message.
                if (c.get("emoji") or {}).get("id"):
                    c.pop("emoji")
                    c.setdefault("label", "Lien")
                sortie.append(c)
        elif type_ == 9:
            textes = _composants(c.get("components"), sien)
            accessoire = _composants([c.get("accessory") or {}], sien)
            if textes and accessoire:
                sortie.append({**c, "components": textes, "accessory": accessoire[0]})
            else:
                sortie.extend(textes)
        elif type_ == 11:
            if _lien(c.get("media")):
                sortie.append({**c, "media": {"url": _lien(c["media"])}})
        elif type_ == 12:
            images = [
                {**{k: v for k, v in i.items() if k in ("description", "spoiler") and v}, "media": {"url": _lien(i.get("media"))}}
                for i in c.get("items") or [] if _lien(i.get("media"))
            ]
            if images:
                sortie.append({**c, "items": images})
        elif type_ in (10, 14):
            sortie.append(c)
        elif type_ in (1, 17):
            enfants = _composants(c.get("components"), sien)
            if any(e.get("type") != 14 for e in enfants):
                sortie.append({**c, "components": enfants})
    return sortie


def _parcourir(composants):
    for c in composants or []:
        yield c
        yield from _parcourir(c.get("components"))
        if c.get("accessory"):
            yield c["accessory"]


def _panneau_ticket(message: dict[str, Any]) -> dict[str, Any] | None:
    """Le panneau de tickets d'un autre bot, traduit en réglages SentriX."""
    tous = list(_parcourir(message.get("components")))
    interactifs = [c for c in tous if c.get("custom_id")]
    embeds = message.get("embeds") or []
    textes = [c["content"] for c in tous if c.get("type") == 10 and c.get("content")]
    if not interactifs or not _TICKET_RE.search(json.dumps([message.get("content"), embeds, textes, interactifs])):
        return None
    types = []
    for c in interactifs:
        for choix in (c.get("options") or []) if c.get("type") == 3 else [c]:
            emoji = choix.get("emoji") or {}
            types.append({
                "nom": str(choix.get("label") or "Support")[:80],
                "description": str(choix.get("description") or "")[:100],
                # L'emoji personnalisé d'un autre serveur ne s'afficherait pas.
                "emoji": emoji.get("name") if emoji.get("name") and not emoji.get("id") else "🎫",
            })
    if not types:
        return None
    premier = embeds[0] if embeds else {}
    corps = premier.get("description") or message.get("content") or "\n".join(textes)
    return {
        "titre": str(premier.get("title") or "🎫 Support")[:250],
        "texte": str(corps or "Choisissez une option ci-dessous pour ouvrir un ticket.")[:3000],
        "couleur": premier.get("color"),
        "types": types[:10],
    }


def copier(message: dict[str, Any], bot_id: int) -> dict[str, Any] | None:
    """Ce qu'il faut pour reposter ce message brut de l'API, ou ``None`` s'il n'y a rien à garder."""
    if message.get("type", 0) not in (0, 19):
        return None
    auteur = message.get("author") or {}
    sien = int(auteur.get("id") or 0) == int(bot_id)
    copie: dict[str, Any] = {}
    if not sien:
        copie["auteur"] = int(auteur.get("id") or 0)
        if message.get("webhook_id"):
            copie["webhook"] = 1
    if auteur.get("bot") and not sien:
        copie["bot"] = int(auteur["id"])
        ticket = _panneau_ticket(message)
        if ticket:
            return {**copie, "ticket": ticket}
        if any(c.get("custom_id") for c in _parcourir(message.get("components"))):
            return None  # SentriX ne peut pas faire marcher ces boutons
    composants = _composants(message.get("components"), sien)
    if int(message.get("flags") or 0) & V2:
        envoi: dict[str, Any] = {"flags": V2, "components": composants} if composants else {}
    else:
        embeds = [e for e in map(_embed, message.get("embeds") or []) if e]
        envoi = {k: v for k, v in (("content", message.get("content")), ("embeds", embeds), ("components", composants)) if v}
        if not envoi.get("content") and not embeds:
            envoi = {}
        elif len(envoi.get("content") or "") > 2000:
            # Un membre Nitro écrit 4000 caractères, un bot 2000 : le bloc de texte V2 en accepte 4000.
            envoi = {"flags": V2, "components": [{"type": 10, "content": envoi["content"][:4000]}]}
    if envoi:
        copie["envoi"] = {**envoi, "flags": envoi.get("flags", 0) | SILENCIEUX}
    else:
        return None
    reactions = [
        f"{e['name']}:{e['id']}" if e.get("id") else e.get("name")
        for r in message.get("reactions") or [] if r.get("me") for e in [r["emoji"]]
    ]
    if reactions:
        copie["reactions"] = reactions
    return copie


def _ecrit_le(message: dict[str, Any], bot_id: int) -> float:
    """Date du CONTENU : un vieux message modifié pendant le raid n'est plus un vieux message."""
    cree = discord.utils.snowflake_time(int(message["id"])).timestamp()
    modifie = discord.utils.parse_time(message.get("edited_timestamp"))
    # SentriX retouche ses propres panneaux en continu (compteurs) : seule leur création compte.
    if modifie is None or int((message.get("author") or {}).get("id") or 0) == int(bot_id):
        return cree
    return max(cree, modifie.timestamp())


async def _garder(db, guild_id: int, channel_id: int, message: dict[str, Any], bot_id: int) -> bool:
    ecrit = _ecrit_le(message, bot_id)
    if ecrit > time.time() - AGE_MIN_S:
        return False  # la copie précédente, s'il y en a une, reste en place
    copie = copier(message, bot_id)
    texte = json.dumps(copie, ensure_ascii=False) if copie else ""
    if not copie or len(texte) > TAILLE_MAX:
        # Copie d'avant cette règle, ou message devenu illisible : elle ne doit plus revenir.
        await db.execute(f"DELETE FROM {TABLE} WHERE message_id=?", (int(message["id"]),))
        return False
    # Message d'un autre modifié depuis : sa date suit. Celle d'un message de SentriX reste, sinon
    # un règlement reposté après un raid paraîtrait trop récent pour être restauré au suivant.
    date = "" if int(message["author"]["id"]) == int(bot_id) else ", ecrit_le=excluded.ecrit_le"
    await db.execute(
        f"INSERT INTO {TABLE}(message_id,guild_id,channel_id,contenu_json,ecrit_le,vu_le) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(message_id) DO UPDATE SET contenu_json=excluded.contenu_json, vu_le=excluded.vu_le" + date,
        (int(message["id"]), guild_id, channel_id, texte, int(ecrit), int(time.time())),
    )
    return True


def _assez_vieux(message_id: int, avant: float) -> bool:
    return discord.utils.snowflake_time(int(message_id)).timestamp() <= avant


async def _panneaux(db, guild) -> list[tuple[int, int]]:
    """(salon, message) de chaque panneau SentriX enregistré dont le salon existe."""
    trouves = []
    for table, actif in PANNEAUX.items():
        try:
            lignes = await db.fetchall(f"SELECT channel_id, message_id FROM {table} WHERE guild_id=?{actif}", (guild.id,))
        except Exception:  # noqa: BLE001 — module jamais utilisé : sa table n'existe pas
            continue
        trouves += [(int(r["channel_id"] or 0), int(r["message_id"] or 0)) for r in lignes]
    return [(salon, message) for salon, message in trouves if message and guild.get_channel(salon) is not None]


async def capturer(bot, guild: discord.Guild, etat: dict[int, tuple]) -> int:
    """Met la copie à jour. ``etat`` évite de relire un salon qui n'a pas bougé."""
    db, bot_id, maintenant = bot.db, bot.user.id, time.time()
    exclus = {int(r["channel_id"] or 0) for r in await db.fetchall("SELECT channel_id FROM log_config WHERE guild_id=?", (guild.id,))}
    exclus |= {
        int(r["channel_id"] or 0)
        for r in await db.fetchall("SELECT channel_id FROM tickets WHERE guild_id=? AND status='ouvert'", (guild.id,))
    }
    vitrines = [
        c for c in guild.text_channels
        if c.id not in exclus and _assez_vieux(c.id, maintenant - AGE_MIN_S) and not _LOGS_RE.search(c.name) and est_vitrine(c)
        and c.permissions_for(guild.me).view_channel and c.permissions_for(guild.me).read_message_history
    ][:SALONS_PAR_SERVEUR]
    panneaux = await _panneaux(db, guild)
    a_garder = ",".join(str(message) for _salon, message in panneaux) or "0"
    gardes = 0
    for channel in vitrines:
        connu = etat.setdefault(channel.id, (None, 0))  # dès maintenant : ses suppressions sont suivies
        dernier = channel.last_message_id  # avant la lecture : une annonce peut arriver pendant
        if connu[0] == dernier and maintenant - connu[1] < RELECTURE_S:
            continue
        try:
            messages = await bot.http.logs_from(channel.id, MESSAGES_PAR_SALON)
        except discord.HTTPException:
            continue
        for message in messages:
            gardes += await _garder(db, guild.id, channel.id, message, bot_id)
        ids = [int(m["id"]) for m in messages]
        # Absent alors qu'il devrait être dans la page : supprimé pendant que SentriX ne regardait pas.
        absents = [
            int(r["message_id"]) for r in await db.fetchall(
                f"SELECT message_id FROM {TABLE} WHERE channel_id=? AND supprime_le=0", (channel.id,)
            ) if int(r["message_id"]) not in ids and int(r["message_id"]) > min(ids, default=0)
        ]
        await marquer_supprimes(db, absents)
        if all(_ecrit_le(m, bot_id) <= maintenant - AGE_MIN_S for m in messages):
            # Trop anciens pour la page. Pas tant qu'elle contient du neuf : quinze messages de
            # raid pousseraient le règlement hors du coffre.
            if ids:
                await db.execute(
                    f"DELETE FROM {TABLE} WHERE channel_id=? AND message_id<? AND message_id NOT IN ({a_garder})",
                    (channel.id, min(ids)),
                )
            etat[channel.id] = (dernier, maintenant)
        await asyncio.sleep(0.5)
    return gardes + await _capturer_panneaux(bot, guild, etat, panneaux, maintenant)


async def _capturer_panneaux(bot, guild, etat, panneaux, maintenant: float) -> int:
    """Un par un : dans un salon où les membres écrivent, ou trop ancien pour la page d'un salon vitrine."""
    gardes = 0
    for salon, message_id in panneaux:
        connu = etat.get(message_id)
        if connu and maintenant - connu[1] < RELECTURE_S:
            continue
        etat[message_id] = (None, maintenant)
        try:
            message = await bot.http.get_message(salon, message_id)
        except discord.NotFound:
            await marquer_supprimes(bot.db, [message_id])
            continue
        except discord.Forbidden:
            continue
        except discord.HTTPException:
            etat[message_id] = (None, 0)
            continue
        if _ecrit_le(message, bot.user.id) > maintenant - AGE_MIN_S:
            etat[message_id] = (None, 0)  # trop récent : au tour suivant, pas demain
        gardes += await _garder(bot.db, guild.id, salon, message, bot.user.id)
        await asyncio.sleep(0.5)
    return gardes


async def marquer_supprimes(db, message_ids) -> None:
    """Un message retiré par le staff ne doit pas revenir après un raid.

    Marqué, pas effacé : si le raideur vide le salon juste avant de le supprimer, il est restauré.
    """
    for message_id in message_ids:
        await db.execute(
            f"UPDATE {TABLE} SET supprime_le=? WHERE message_id=? AND supprime_le=0", (int(time.time()), int(message_id))
        )


async def purger(db) -> None:
    await db.execute(f"DELETE FROM {TABLE} WHERE vu_le < ?", (int(time.time()) - CONSERVATION_S,))


# ------------------------------------------------------------------ REPUBLICATION


async def _creer_panneau_ticket(bot, guild, channel, ticket: dict[str, Any]) -> int | None:
    """Refait le panneau de tickets d'un autre bot avec le module Tickets de SentriX."""
    from cogs.setup_v2_core import module_row_value, set_module_enabled

    tickets, rafraichir = bot.get_cog("Tickets"), bot.get_cog("PanelsRefresh")
    if tickets is None or rafraichir is None:
        return None
    actif = await module_row_value(bot, guild.id, "tickets")
    if actif is not None and not actif:
        return None  # Tickets coupés exprès sur ce serveur : seul le texte est reposté.
    panel_id = await tickets.create_panel(guild.id, ticket["titre"][:80])
    try:
        await bot.db.execute(
            "UPDATE ticket_panels_v2 SET title=?, description=?, color=?, channel_id=? WHERE id=?",
            (ticket["titre"], ticket["texte"], ticket.get("couleur"), channel.id, panel_id),
        )
        categorie = next((c.id for c in guild.categories if _TICKET_RE.search(c.name)), None)
        for type_ in ticket["types"]:
            type_id = await tickets.add_type(guild.id, panel_id, type_["nom"])
            await bot.db.execute(
                "UPDATE ticket_types SET description=?, emoji=?, button_label=?, category_id=? WHERE id=?",
                (type_["description"], type_["emoji"], type_["nom"], categorie, type_id),
            )
        if actif is None:
            await set_module_enabled(bot, guild.id, "tickets", True)
        panel = await bot.db.fetchone("SELECT * FROM ticket_panels_v2 WHERE id=?", (panel_id,))
        _etat, message = await rafraichir.refresh_one(guild, panel, allow_new=True)
        if message is not None:
            return int(message.id)
    except Exception:  # noqa: BLE001 — le texte du panneau sera reposté à la place
        logger.warning("Panneau de tickets non refait sur %s.", guild.id, exc_info=True)
    await bot.db.execute("DELETE FROM ticket_types WHERE panel_id=?", (panel_id,))
    await bot.db.execute("DELETE FROM ticket_panels_v2 WHERE id=?", (panel_id,))
    return None


async def _reposter(bot, channel, copie: dict[str, Any]) -> int:
    recu = await bot.http.request(
        Route("POST", "/channels/{channel_id}/messages", channel_id=channel.id),
        json={**copie["envoi"], "allowed_mentions": {"parse": []}},
    )
    for emoji in copie.get("reactions") or []:
        try:
            await bot.http.add_reaction(channel.id, recu["id"], emoji)
        except discord.HTTPException:
            logger.debug("Réaction non remise sur %s.", recu["id"], exc_info=True)
    return int(recu["id"])


async def _regeneres(db, guild_id: int) -> set[int]:
    ids: set[int] = set()
    for table, colonne in REGENERES:
        try:
            lignes = await db.fetchall(f"SELECT {colonne} AS m FROM {table} WHERE guild_id=?", (guild_id,))
        except Exception:  # noqa: BLE001 — module jamais utilisé
            continue
        ids |= {int(r["m"]) for r in lignes if r["m"]}
    return ids


def destinations(correspondances: dict[int, int]) -> dict[int, int]:
    """Un salon recréé puis supprimé de nouveau donne A → B → C : chaque ancien ID va au dernier (Codex, PR 761)."""
    brut = {int(a): int(b) for a, b in correspondances.items() if int(a) != int(b)}
    corr = {}
    for ancien, nouveau in brut.items():
        vus = {ancien}
        while nouveau in brut and nouveau not in vus:
            vus.add(nouveau)
            nouveau = brut[nouveau]
        if nouveau != ancien:
            corr[ancien] = nouveau
    return corr


def _suivre(texte: str, ids: dict[str, str]) -> str:
    """« Allez dans #règlement » doit mener au salon recréé, pas à l'ancien."""
    return _ID_RE.sub(lambda m: ids.get(m[0], m[0]), texte)


async def suivre_panneaux(bot, guild, ids: dict[int, int], deja=()) -> int:
    """Panneaux SentriX restés en place : leurs menus et boutons portent encore les anciens rôles."""
    corr = {str(a): str(b) for a, b in destinations(ids).items()}
    modifies = 0
    for salon, message_id in await _panneaux(bot.db, guild):
        if message_id in deja:
            continue
        try:
            message = await bot.http.get_message(salon, message_id)
            if int(message["author"]["id"]) != bot.user.id:
                continue
            neuf = {}
            # Renvoyer un embed illustré par une pièce jointe l'afficherait en double.
            for cle in ("content", "components") + (() if message.get("attachments") else ("embeds",)):
                texte = json.dumps(message.get(cle) or [])
                if _suivre(texte, corr) != texte:
                    neuf[cle] = json.loads(_suivre(texte, corr))
            if neuf:
                await bot.http.request(
                    Route("PATCH", "/channels/{channel_id}/messages/{message_id}", channel_id=salon, message_id=message_id),
                    json={**neuf, "allowed_mentions": {"parse": []}},
                )
                modifies += 1
        except discord.HTTPException:
            logger.warning("Panneau %s non mis à jour sur %s.", message_id, guild.id, exc_info=True)
        await asyncio.sleep(0.5)
    return modifies


async def republier(
    bot, guild, salons: dict[int, int], *, avant: float, roles: dict[int, int] | None = None, auteurs=()
) -> dict[int, int]:
    """Reposte dans les salons recréés les messages d'avant le raid : {ancien id: nouvel id}.

    ``avant`` (epoch) écarte ce qui a été posté pendant l'attaque. ``auteurs`` (sanctionnés) :
    rien d'un bot attaquant, rien de récent d'un membre. Une copie repostée change de salon dans le coffre : une
    seconde restauration du même incident ne la reposte pas.
    """
    salons = destinations(salons)
    ids = {str(a): str(b) for a, b in {**destinations(roles or {}), **salons}.items()}
    # Tout le coffre suit, pas seulement ce qui est reposté : au raid suivant, seuls les
    # identifiants d'aujourd'hui seront connus.
    for ligne in await bot.db.fetchall(f"SELECT message_id, contenu_json FROM {TABLE} WHERE guild_id=?", (guild.id,)):
        texte = _suivre(ligne["contenu_json"], ids)
        if texte != ligne["contenu_json"]:
            await bot.db.execute(f"UPDATE {TABLE} SET contenu_json=? WHERE message_id=?", (texte, ligne["message_id"]))
    regeneres = await _regeneres(bot.db, guild.id)
    nouveaux: dict[int, int] = {}
    for ancien, nouveau in salons.items():
        channel = guild.get_channel(int(nouveau))
        if channel is None:
            continue
        for ligne in await bot.db.fetchall(
            f"SELECT message_id, contenu_json, ecrit_le FROM {TABLE} WHERE guild_id=? AND channel_id=? "
            "AND ecrit_le<=? AND (supprime_le=0 OR supprime_le>=?) ORDER BY message_id",
            (guild.id, int(ancien), int(avant), int(avant)),
        ):
            message_id = int(ligne["message_id"])
            if message_id in regeneres:
                await bot.db.execute(f"DELETE FROM {TABLE} WHERE message_id=?", (message_id,))
                continue
            try:
                copie = json.loads(ligne["contenu_json"])
                recent = int(ligne["ecrit_le"]) > avant - SUSPECT_S
                if copie.get("auteur") in auteurs and (copie.get("bot") or recent) or copie.get("webhook") and recent:
                    continue
                envoye = await _creer_panneau_ticket(bot, guild, channel, copie["ticket"]) if copie.get("ticket") else None
                if envoye is None and copie.get("envoi"):
                    envoye = await _reposter(bot, channel, copie)
                if envoye is None:
                    continue
                nouveaux[message_id] = envoye
                await bot.db.execute(
                    f"UPDATE {TABLE} SET message_id=?, channel_id=?, supprime_le=0 WHERE message_id=?",
                    (envoye, channel.id, message_id),
                )
            except Exception:  # noqa: BLE001 — un message refusé ne bloque pas les suivants
                logger.warning("Message %s non reposté sur %s.", message_id, guild.id, exc_info=True)
    return nouveaux

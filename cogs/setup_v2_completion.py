"""Compléments de sûreté/UX pour Setup V2.

Cette couche ferme les écarts qui ne sont pas détectés par les audits statiques :
validation avant activation, reset explicite, pagination notifications, test d'envoi,
accueil riche configurable et maintenance create-server strictement opt-in.
"""
from __future__ import annotations

import asyncio
import logging
import time

import discord
from discord.ext import commands

from utils import checks, embeds, log_service
from utils import sentrix_panels as panels
from utils import event_backgrounds, join_dedup, welcome_autoroles, onboarding_recovery
from utils.member_event_cards import build_member_event_card, EVENT_BACKGROUND_PRESETS, read_member_avatar
from . import bot_tracker
from . import control_center_v3
from . import setup_control_center as setup_ui
from . import setup_v2_core as core
from . import setup_v2_ui as v2ui
from . import server_builder
from . import voix_ia
from . import server_builder_existing_bootstrap as managed_builder

logger = logging.getLogger("bot.setup-v2-completion")

WELCOME_DEFAULT_TITLE = "Bienvenue sur {server}"
WELCOME_DEFAULT_TEXT = "Bienvenue sur **{server}**."
GOODBYE_DEFAULT_TEXT = "Au revoir **{username}**. Merci d’avoir fait partie de **{server}**."
WELCOME_DEFAULT_TITLE_EN = "Welcome to {server}"
WELCOME_DEFAULT_TEXT_EN = "Welcome to **{server}**."
GOODBYE_DEFAULT_TEXT_EN = "Goodbye **{username}**. Thank you for being part of **{server}**."

# Ancien texte, conservé comme entrée de migration en lecture seule.
_LEGACY_FR_WELCOME = "Heureux de t’accueillir parmi nous sur **{server}**."


def _localized_default_template(value: str | None, kind: str, language: str) -> str:
    """Localiser UNIQUEMENT les modèles système, pas le texte écrit par un admin."""
    text = str(value or "").strip()
    if language != "en":
        return WELCOME_DEFAULT_TEXT if not text and kind == "welcome_text" else text
    if kind == "welcome_title" and text in {
        WELCOME_DEFAULT_TITLE, "Welcome sur {server}", "",
    }:
        return WELCOME_DEFAULT_TITLE_EN
    if kind == "welcome_text" and text in {
        WELCOME_DEFAULT_TEXT, _LEGACY_FR_WELCOME, "",
    }:
        return WELCOME_DEFAULT_TEXT_EN
    if kind == "goodbye_text" and text in {GOODBYE_DEFAULT_TEXT, ""}:
        return GOODBYE_DEFAULT_TEXT_EN
    return text


async def ensure_schema(bot) -> None:
    await core.ensure_schema(bot)
    await bot.db.execute(
        """
        CREATE TABLE IF NOT EXISTS welcome_presentation_v2 (
            guild_id INTEGER PRIMARY KEY,
            title TEXT,
            show_avatar INTEGER NOT NULL DEFAULT 1,
            show_member_count INTEGER NOT NULL DEFAULT 1,
            mode TEXT NOT NULL DEFAULT 'embed',
            goodbye_mode TEXT NOT NULL DEFAULT 'embed',
            updated_by INTEGER,
            updated_at INTEGER NOT NULL
        )
        """
    )
    # « mode » : 'embed' (panneau, historique) ou 'text' (message simple, choisi depuis le
    # dashboard). Colonne ajoutée après coup sur les bases existantes.
    try:
        columns = await bot.db.fetchall("PRAGMA table_info(welcome_presentation_v2)")
        names = {str(c["name"]) for c in columns}
        if "mode" not in names:
            await bot.db.execute("ALTER TABLE welcome_presentation_v2 ADD COLUMN mode TEXT NOT NULL DEFAULT 'embed'")
        if "goodbye_mode" not in names:
            await bot.db.execute("ALTER TABLE welcome_presentation_v2 ADD COLUMN goodbye_mode TEXT NOT NULL DEFAULT 'embed'")
        # « ping » : le membre est-il NOTIFIÉ ? La mention s'affiche et reste
        # cliquable dans les deux cas — c'est la notification qui se règle ici,
        # pas la présence du @. Notification désactivée sans choix explicite.
        if "ping" not in names:
            await bot.db.execute("ALTER TABLE welcome_presentation_v2 ADD COLUMN ping INTEGER NOT NULL DEFAULT 0")
        if "goodbye_ping" not in names:
            await bot.db.execute("ALTER TABLE welcome_presentation_v2 ADD COLUMN goodbye_ping INTEGER NOT NULL DEFAULT 0")
        # « dm » : copie de la bienvenue en message privé. Off par défaut : un
        # MP non sollicité ressemble vite à du spam, c'est au serveur de le vouloir.
        if "dm" not in names:
            await bot.db.execute("ALTER TABLE welcome_presentation_v2 ADD COLUMN dm INTEGER NOT NULL DEFAULT 0")
    except Exception:
        logger.debug("Colonne mode de welcome_presentation_v2 non vérifiable", exc_info=True)
    migration = "welcome_ping_explicit_optin_v1"
    done = await bot.db.fetchone("SELECT name FROM sentrix_migrations WHERE name=?", (migration,))
    if done is None:
        # L'ancien défaut 1 ne permet pas de prouver un choix volontaire.
        await bot.db.execute("UPDATE welcome_presentation_v2 SET ping=0 WHERE ping=1")
        await bot.db.execute(
            "INSERT OR IGNORE INTO sentrix_migrations (name, applied_at) VALUES (?, ?)",
            (migration, int(time.time())),
        )
    await managed_builder.ensure_managed_schema(bot)


def _conf_value(conf, key, default=None):
    try:
        value = conf[key] if conf else None
    except (KeyError, IndexError, TypeError):
        value = None
    return default if value is None else value


async def _welcome_presentation(bot, guild_id: int) -> dict:
    await ensure_schema(bot)
    row = await bot.db.fetchone(
        "SELECT title,show_avatar,show_member_count,mode,goodbye_mode,ping,goodbye_ping,dm "
        "FROM welcome_presentation_v2 WHERE guild_id=?",
        (guild_id,),
    )
    if row is None:
        # Aucun ping sans activation explicite.
        # goodbye_ping=False : la personne est partie, Discord ne peut plus la
        # notifier, et pinguer le salon à chaque départ est le meilleur moyen
        # de faire couper le module.
        return {"title": WELCOME_DEFAULT_TITLE, "show_avatar": True, "show_member_count": True,
                "mode": "embed", "goodbye_mode": "embed", "ping": False, "goodbye_ping": False, "dm": False}

    def _drapeau(key: str, defaut: bool) -> bool:
        """Colonne ajoutée après coup : absente sur les bases non migrées."""
        try:
            valeur = row[key]
        except (KeyError, IndexError, TypeError):
            return defaut
        return defaut if valeur is None else bool(valeur)

    def _mode(key: str) -> str:
        try:
            value = str(row[key] or "embed")
        except (KeyError, IndexError, TypeError):
            value = "embed"
        return "text" if value == "text" else "embed"

    return {
        "title": str(row["title"] or WELCOME_DEFAULT_TITLE),
        "show_avatar": bool(row["show_avatar"]),
        "show_member_count": bool(row["show_member_count"]),
        "mode": _mode("mode"),
        "goodbye_mode": _mode("goodbye_mode"),
        # _drapeau et non un littéral : la colonne est la source de vérité.
        # Un littéral ici rendait le réglage illisible — un serveur qui avait
        # coupé le ping était pingué quand même, et « tout personnaliser »
        # devenait faux.
        "ping": _drapeau("ping", False),
        # La mention s'affiche dans les deux cas et reste cliquable : c'est
        # allowed_mentions qui décide seul de faire sonner le téléphone.
        "goodbye_ping": _drapeau("goodbye_ping", False),
        "dm": _drapeau("dm", False),
    }


async def _save_welcome_presentation(bot, guild_id: int, *, title: str | None, show_avatar: bool, show_member_count: bool, actor_id: int, mode: str | None = None, goodbye_mode: str | None = None, ping: bool | None = None, goodbye_ping: bool | None = None, dm: bool | None = None) -> None:
    await ensure_schema(bot)
    if mode is None or goodbye_mode is None or ping is None or goodbye_ping is None:
        # Appel historique (modale /setup) : les réglages déjà enregistrés sont
        # conservés. Chacun est repris séparément — écraser le ping parce qu'on
        # change le titre serait une surprise désagréable.
        current = await _welcome_presentation(bot, guild_id)
        mode = current["mode"] if mode is None else mode
        goodbye_mode = current["goodbye_mode"] if goodbye_mode is None else goodbye_mode
        ping = current["ping"] if ping is None else ping
        goodbye_ping = current["goodbye_ping"] if goodbye_ping is None else goodbye_ping
    if dm is None:
        dm = (await _welcome_presentation(bot, guild_id)).get("dm", False)
    mode = "text" if str(mode) == "text" else "embed"
    goodbye_mode = "text" if str(goodbye_mode) == "text" else "embed"
    # Pas de « ping = True » ici : ces deux lignes écrasaient, juste avant
    # l'INSERT, la valeur que le bloc ci-dessus prend soin de conserver. Le
    # commentaire « écraser le ping parce qu'on change le titre serait une
    # surprise désagréable » décrivait l'intention ; le code faisait l'inverse.
    await bot.db.execute(
        "INSERT INTO welcome_presentation_v2 "
        "(guild_id,title,show_avatar,show_member_count,mode,goodbye_mode,ping,goodbye_ping,dm,updated_by,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(guild_id) DO UPDATE SET title=excluded.title,show_avatar=excluded.show_avatar,"
        "show_member_count=excluded.show_member_count,mode=excluded.mode,goodbye_mode=excluded.goodbye_mode,"
        "ping=excluded.ping,goodbye_ping=excluded.goodbye_ping,dm=excluded.dm,updated_by=excluded.updated_by,updated_at=excluded.updated_at",
        (guild_id, title or None, int(show_avatar), int(show_member_count), mode, goodbye_mode,
         int(bool(ping)), int(bool(goodbye_ping)), int(bool(dm)), actor_id, int(time.time())),
    )


def _format_welcome(value: str, member: discord.Member) -> str:
    # Seul renderer de variables pour la bienvenue/le départ.
    return control_center_v3.render_member_template(value, member)


def _modele_carte(language: str, compteur: bool, n: int) -> str:
    """Texte par défaut au-dessus de la carte ; le dashboard montre le même."""
    compteur = compteur and n > 0
    if language == "en":
        return "Welcome {member} to **{server}**!" + (" You are member **#{member_count}** 🎉" if compteur else " 🎉")
    rang = "1ᵉʳ" if n == 1 else "{member_count}ᵉ"
    return "Bienvenue {member} sur **{server}** !" + (f" Tu es notre **{rang}** membre 🎉" if compteur else " 🎉")


def _texte_bienvenue_carte(template: str, title: str, member: discord.Member, *, compteur: bool, language: str) -> str:
    """Texte au-dessus de la carte : le vrai @, une seule fois, et le titre s'il a été choisi."""
    modele = _localized_default_template(template, "welcome_text", language)
    if modele in {WELCOME_DEFAULT_TEXT, _LEGACY_FR_WELCOME, WELCOME_DEFAULT_TEXT_EN}:
        modele = _modele_carte(language, compteur, int(member.guild.member_count or 0))
    texte = _format_welcome(modele, member)
    avant, mention, apres = texte.partition(member.mention)
    texte = avant + mention + _without_duplicate_member_mention(apres, member) if mention else f"{member.mention}\n{texte}"
    if title and title not in {WELCOME_DEFAULT_TITLE, WELCOME_DEFAULT_TITLE_EN, "Welcome sur {server}"}:
        titre = _without_duplicate_member_mention(_format_welcome(title, member), member)
        texte = f"**{titre}**\n{texte}"
    return texte[:2000]


NIVEAU_DEFAUT = "Bravo {member}, vous passez au niveau **{level}** 🎉"
NIVEAU_DEFAUT_EN = "Well done {member}, you reached level **{level}** 🎉"
# Écrit par les modèles de serveur du temps où ce réglage n'était pas lu : personne ne l'a choisi.
_ANCIEN_NIVEAU = "Bravo {mention}, tu viens de passer au niveau **{level}** !"


def _texte_niveau(template: str | None, member: discord.Member, level: int, *, language: str) -> str:
    """Texte au-dessus de la carte de niveau, avec le vrai @ une seule fois."""
    modele = str(template or "").strip()
    if modele in {"", NIVEAU_DEFAUT, _ANCIEN_NIVEAU}:
        modele = NIVEAU_DEFAUT_EN if language == "en" else NIVEAU_DEFAUT
    modele = modele.replace("{level}", str(level)).replace("{niveau}", str(level))
    return _texte_bienvenue_carte(modele, "", member, compteur=False, language=language)


async def _carte_evenement(bot, channel, member: discord.Member, conf, presentation: dict, *, kind: str, language: str,
                           level: int | None = None):
    """La carte à joindre, ou None : une image impossible ne bloque jamais le message."""
    try:
        me = member.guild.me
        if me is None or not channel.permissions_for(me).attach_files:
            return None
        preset = str(_conf_value(conf, kind + "_image_url", "preset:sentrix") or "preset:sentrix")
        fond = await event_backgrounds.lire(bot, member.guild.id, kind) if preset == event_backgrounds.PERSONNALISE else None
        if preset not in EVENT_BACKGROUND_PRESETS:
            preset = "preset:sentrix"
        avatar = await read_member_avatar(member) if presentation["show_avatar"] else None
        numero = int(member.guild.member_count or 0) if kind == "welcome" and presentation["show_member_count"] else None
        # Dans un fil : composer l'image prend plusieurs dixièmes de seconde.
        return await asyncio.to_thread(
            build_member_event_card, member, kind=kind, background_bytes=fond, background_preset=preset,
            avatar_bytes=avatar, member_number=numero, language=language, level=level,
        )
    except Exception:
        logger.exception("Carte %s impossible guild=%s user=%s", kind, member.guild.id, member.id)
        return None


def _without_duplicate_member_mention(value: str, member: discord.Member) -> str:
    """Le @ cliquable est déjà envoyé une fois au-dessus du message de bienvenue."""
    text = str(value or "")
    name = str(getattr(member, "display_name", None) or getattr(member, "name", None) or "Membre")
    for token in {
        str(getattr(member, "mention", "") or ""),
        f"<@{getattr(member, 'id', 0)}>",
        f"<@!{getattr(member, 'id', 0)}>",
    }:
        if token:
            text = text.replace(token, name)
    return text


async def _event_destination(
    bot,
    guild: discord.Guild,
    *,
    field: str,
    label: str,
):
    conf = await bot.db.get_guild_config(guild.id)
    channel_id = _conf_value(conf, field)
    channel = guild.get_channel(int(channel_id)) if channel_id else None
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return None, f"Aucun salon de {label} n’est configuré (ou il a été supprimé)."
    me = guild.me
    if me is None:
        return None, "SentriX n’est pas disponible dans le cache du serveur."
    perms = channel.permissions_for(me)
    missing = []
    if not perms.view_channel:
        missing.append("Voir le salon")
    if not perms.send_messages:
        missing.append("Envoyer des messages")
    if missing:
        return None, f"Permissions manquantes dans {channel.mention} : **{', '.join(missing)}**."
    return channel, None


async def _welcome_destination(bot, guild: discord.Guild):
    return await _event_destination(
        bot,
        guild,
        field="welcome_channel",
        label="bienvenue",
    )


async def _goodbye_destination(bot, guild: discord.Guild):
    return await _event_destination(
        bot,
        guild,
        field="goodbye_channel",
        label="départ",
    )


async def _send_welcome_dm(
    member: discord.Member, presentation: dict, body: str, *,
    language: str = "fr",
) -> bool | None:
    """Copie privée de la bienvenue. None = non demandée ; False = MP fermés.

    Un MP refusé n'est pas une erreur du module : beaucoup de membres ferment
    leurs messages privés, le message du salon est déjà parti.
    """
    if not presentation.get("dm"):
        return None
    title = _without_duplicate_member_mention(
        _format_welcome(
            _localized_default_template(presentation["title"], "welcome_title", language),
            member,
        ),
        member,
    )
    try:
        await member.send(content=f"**{title}**\n{body}"[:2000], allowed_mentions=discord.AllowedMentions.none())
    except (discord.HTTPException, AttributeError):
        return False
    return True


def _welcome_result(channel, test: bool, dm: bool | None) -> str:
    text = f"Test envoyé dans {channel.mention}." if test else "Bienvenue envoyée."
    if dm is True:
        text += " Copie envoyée en message privé."
    elif dm is False:
        text += " Le message privé a été refusé (messages privés fermés)."
    return text


async def _send_welcome(bot, member: discord.Member, *, test: bool = False) -> tuple[bool, str]:
    if getattr(member, "bot", False) is True:
        return False, "Les bots ne reçoivent pas de bienvenue."
    if not test and not await core.module_enabled(bot, member.guild.id, "welcome"):
        return False, "Le module Bienvenue est désactivé."
    from . import language_runtime
    language = await language_runtime.get_language(bot, member.guild.id)
    conf = await bot.db.get_guild_config(member.guild.id)
    presentation = await _welcome_presentation(bot, member.guild.id)
    channel, error = await _welcome_destination(bot, member.guild)
    if channel is None:
        return False, error or "Salon de bienvenue indisponible."
    body = _without_duplicate_member_mention(
        _format_welcome(
            _localized_default_template(
                _conf_value(conf, "welcome_message", WELCOME_DEFAULT_TEXT),
                "welcome_text", language,
            ), member,
        ),
        member,
    )
    # La mention et la NOTIFICATION sont deux choses distinctes, et les
    # confondre était le défaut. Un vrai @ s'affiche, se clique et ouvre le
    # profil ; allowed_mentions décide seul s'il fait sonner le téléphone.
    # C'est le réglage « ping / pas ping » demandé par Jayden — et il faut le
    # LIRE : ce commentaire était déjà là alors que le code ne consultait que
    # `test`. Un serveur qui avait coupé le ping était pingué quand même.
    mentions = (
        discord.AllowedMentions.none()
        if test or not presentation.get("ping", False)
        else discord.AllowedMentions(users=[member], roles=False, everyone=False)
    )
    if presentation.get("mode") == "text":
        # La ligne de mention en tête est TOUJOURS posée. La retirer quand le
        # texte contenait déjà @membre paraissait logique, mais elle ne fait pas
        # le même travail : elle ouvre le message sur la personne accueillie, et
        # sans elle un message long noyait l'arrivant au milieu du texte.
        try:
            # La prévisualisation n'a pas la ligne de notification : elle ne
            # pingue personne, donc l'afficher donnerait une fausse idée du
            # message. Elle montre le texte tel qu'il se lira.
            content = body if test else f"{member.mention}\n{body}"
            await channel.send(content=content, allowed_mentions=mentions)
        except discord.HTTPException as exc:
            return False, f"Discord a refusé l’envoi : {exc}"
        return True, _welcome_result(channel, test, await _send_welcome_dm(member, presentation, body, language=language))
    # 21/12/2026 (Jayden, capture à l'appui) : une ligne de texte avec le vrai @, puis
    # l'image seule. L'encadré qui les entourait répétait le titre et le nom.
    carte = await _carte_evenement(bot, channel, member, conf, presentation, kind="welcome", language=language)
    try:
        await channel.send(
            content=_texte_bienvenue_carte(
                str(_conf_value(conf, "welcome_message", "") or WELCOME_DEFAULT_TEXT), presentation["title"], member,
                compteur=presentation["show_member_count"], language=language,
            ),
            file=carte,
            allowed_mentions=mentions,
        )
    except discord.HTTPException as exc:
        return False, f"Discord a refusé l’envoi : {exc}"
    resultat = _welcome_result(channel, test, await _send_welcome_dm(member, presentation, body, language=language))
    if carte is None:
        resultat += " La carte n'a pas pu être créée ou jointe : vérifiez d'abord la permission « Joindre des fichiers »."
    return True, resultat


async def _send_goodbye(bot, member: discord.Member, *, test: bool = False) -> discord.abc.Messageable | None:
    """Renvoie le salon utilisé en cas d'envoi réussi (None sinon) : sert au filet de
    sécurité anti-doublon après coup, voir cogs/bot_tracker.py::_cleanup_presence_duplicates.

    ``test=True`` permet de prévisualiser le départ depuis /setup, exactement
    comme la bienvenue. Sans lui, un administrateur configurait son message de
    départ à l'aveugle et ne le découvrait qu'au premier vrai départ — trop tard
    pour corriger une faute de frappe.
    """
    if not test and not await core.module_enabled(bot, member.guild.id, "goodbye"):
        return None
    from . import language_runtime
    language = await language_runtime.get_language(bot, member.guild.id)
    conf = await bot.db.get_guild_config(member.guild.id)
    presentation = await _welcome_presentation(bot, member.guild.id)
    channel, _error = await _goodbye_destination(bot, member.guild)
    if channel is None:
        return None
    template = _localized_default_template(
        _conf_value(conf, "goodbye_message", GOODBYE_DEFAULT_TEXT),
        "goodbye_text", language,
    )
    # Réglage SÉPARÉ de celui de la bienvenue, et par défaut à False : la
    # personne est partie, Discord ne peut plus la notifier, et pinguer le
    # salon à chaque départ est le meilleur moyen de faire couper le module.
    # Le @ reste affiché et cliquable dans tous les cas — c'est allowed_mentions
    # qui décide seul de faire sonner le téléphone.
    mentions_depart = (
        discord.AllowedMentions.none()
        if test or not presentation.get("goodbye_ping", False)
        else discord.AllowedMentions(users=[member], roles=False, everyone=False)
    )
    goodbye_body = _without_duplicate_member_mention(
        _format_welcome(template, member),
        member,
    )
    if presentation.get("goodbye_mode") == "text":
        try:
            content = goodbye_body if test else f"{member.mention}\n{goodbye_body}"
            await channel.send(content=content, allowed_mentions=mentions_depart)
        except discord.HTTPException:
            return None
        return channel
    try:
        await channel.send(
            content=goodbye_body if test else f"{member.mention}\n{goodbye_body}",
            file=await _carte_evenement(bot, channel, member, conf, presentation, kind="goodbye", language=language),
            allowed_mentions=mentions_depart,
        )
    except discord.HTTPException:
        return None
    return channel


def _replace_welcome_listeners(bot) -> None:
    for event_name, wanted_name in (("on_member_join", "on_member_join_v2"), ("on_member_remove", "on_member_remove_v2")):
        listeners = list(getattr(bot, "extra_events", {}).get(event_name, ()) or ())
        kept = []
        for listener in listeners:
            function = getattr(listener, "__func__", listener)
            module = str(getattr(function, "__module__", "") or "")
            name = str(getattr(function, "__name__", "") or "")
            if module.endswith("setup_v2_core") and name == wanted_name:
                continue
            kept.append(listener)
        if kept: bot.extra_events[event_name] = kept
        else: bot.extra_events.pop(event_name, None)

    async def on_member_join(member: discord.Member):
        if getattr(member, "bot", False) is True:
            return
        # Garde HA : évite un double message/double autorole si le PRIMARY et le standby
        # sont brièvement connectés à Discord en même temps pendant une bascule de lease.
        if not control_center_v3._is_primary_sentrix_service():
            return False
        await onboarding_recovery.ensure_schema(bot.db)
        roles_ok = True
        if await core.module_enabled(bot, member.guild.id, "roles"):
            # Chaque rôle est revérifié ici (hiérarchie, rôle géré, permissions
            # dangereuses) : la configuration a pu changer depuis le réglage.
            # 04/11/2026 : un rôle supprimé ou mal placé est un problème de
            # configuration, pas un échec à réessayer. Le compter comme échec
            # relançait le rattrapage des arrivées en boucle (268 tentatives et
            # un scan complet des membres à chaque tour, mesuré en production).
            _given, _definitifs, temporaires = await welcome_autoroles.apply_detail(bot, member)
            roles_ok = not temporaires
        # Ne réserve l'événement que si le module Bienvenue est réellement actif.
        # Sinon un autre module d'onboarding pourrait être bloqué alors que SentriX
        # n'enverra finalement aucun message.
        if not await core.module_enabled(bot, member.guild.id, "welcome"):
            return roles_ok
        if await onboarding_recovery.welcomed(bot.db, member):
            return roles_ok
        if not await join_dedup.reclamer(bot, member.guild.id, member.id, "welcome"):
            return False
        ok, _message = await _send_welcome(bot, member)
        if ok:
            await onboarding_recovery.mark_welcomed(bot.db, member)
            # Filet de sécurité après coup (channel.history, garde même contre un doublon
            # envoyé par un AUTRE processus SentriX) : voir cogs/bot_tracker.py.
            channel, _error = await _welcome_destination(bot, member.guild)
            if channel is not None:
                asyncio.create_task(
                    bot_tracker._cleanup_presence_duplicates(bot, channel, member, "join"),
                    name=f"sentrix-dedupe-welcome-{member.guild.id}-{member.id}",
                )

        return ok and roles_ok

    async def on_member_remove(member: discord.Member):
        if not control_center_v3._is_primary_sentrix_service():
            return
        if not await core.module_enabled(bot, member.guild.id, "goodbye"):
            return
        if not await join_dedup.reclamer(bot, member.guild.id, member.id, "goodbye"):
            return
        channel = await _send_goodbye(bot, member)
        if channel is not None:
            asyncio.create_task(
                bot_tracker._cleanup_presence_duplicates(bot, channel, member, "leave"),
                name=f"sentrix-dedupe-goodbye-{member.guild.id}-{member.id}",
            )

    bot.add_listener(on_member_join, "on_member_join")
    bot.add_listener(on_member_remove, "on_member_remove")
    recovery = onboarding_recovery.Recovery(bot, on_member_join, control_center_v3._is_primary_sentrix_service)
    bot._sentrix_onboarding_recovery = recovery
    bot.add_listener(recovery.on_ready, "on_ready")
    bot.add_listener(recovery.on_ready, "on_resumed")


def _options_lues(valeur: str) -> dict[str, bool]:
    """Lit « avatar=on; membres=off; ping=on; ping-depart=off ».

    Un vrai découpage clé=valeur plutôt qu'un ``"ping=off" in texte`` : la
    sous-chaîne ``ping=off`` ne se distingue pas proprement de
    ``ping-depart=off`` quand les séparateurs changent, et une option mal
    reconnue retombe en silence sur le défaut — donc un réglage qui semble
    accepté sans effet.
    """
    lu: dict[str, bool] = {}
    for morceau in str(valeur or "").casefold().replace(" ", "").split(";"):
        if "=" not in morceau:
            continue
        cle, _, brut = morceau.partition("=")
        cle = cle.strip()
        if not cle:
            continue
        lu[cle] = brut.strip() in {"on", "oui", "1", "true", "vrai"}
    return lu


def _option(lu: dict[str, bool], *cles: str, defaut: bool) -> bool:
    """Première clé présente ; sinon le défaut, donc aucun réglage perdu."""
    for cle in cles:
        if cle in lu:
            return lu[cle]
    return defaut


class WelcomeSettingsModal(discord.ui.Modal, title="Bienvenue / départ"):
    def __init__(self, owner, *, conf, presentation):
        super().__init__()
        self.owner = owner
        self.title_input = discord.ui.TextInput(label="Titre de bienvenue", default=str(presentation["title"] or WELCOME_DEFAULT_TITLE)[:200], max_length=200)
        self.welcome_input = discord.ui.TextInput(label="Message de bienvenue", default=str(_conf_value(conf, "welcome_message", WELCOME_DEFAULT_TEXT))[:1000], max_length=1000, style=discord.TextStyle.paragraph)
        self.goodbye_input = discord.ui.TextInput(label="Message de départ", default=str(_conf_value(conf, "goodbye_message", GOODBYE_DEFAULT_TEXT))[:1000], max_length=1000, style=discord.TextStyle.paragraph)
        # Discord limite une modale à cinq champs et ils sont pris : les
        # réglages suivants passent par ce champ, comme l'avatar et le
        # compteur. « ping » notifie le membre accueilli ; « ping-depart »
        # est SÉPARÉ et vaut off par défaut — la personne est partie, et
        # pinguer le salon à chaque départ fait couper le module.
        self.options_input = discord.ui.TextInput(
            label="Options",
            placeholder="avatar=on; membres=on; ping=on; ping-depart=off; mp=off",
            default=(
                f"avatar={'on' if presentation['show_avatar'] else 'off'}; "
                f"membres={'on' if presentation['show_member_count'] else 'off'}; "
                f"ping={'on' if presentation.get('ping', False) else 'off'}; "
                f"ping-depart={'on' if presentation.get('goodbye_ping', False) else 'off'}; "
                f"mp={'on' if presentation.get('dm', False) else 'off'}"
            ),
            max_length=120,
        )
        for child in (self.title_input, self.welcome_input, self.goodbye_input, self.options_input):
            self.add_item(child)

    async def on_submit(self, interaction):
        lu = _options_lues(self.options_input.value)
        await self.owner.bot.db.set_guild_config(self.owner.guild.id, "welcome_message", str(self.welcome_input.value).strip() or None)
        await self.owner.bot.db.set_guild_config(self.owner.guild.id, "goodbye_message", str(self.goodbye_input.value).strip() or None)
        # Les défauts sont ceux de la lecture : une option absente du champ ne
        # change rien. « ping = True » en dur ici rendait le réglage
        # inconfigurable — Jayden demandait l'inverse, « tout personnaliser,
        # ping pas ping ».
        ping = _option(lu, "ping", defaut=False)
        ping_depart = _option(lu, "ping-depart", "ping_depart", "pingdepart", defaut=False)
        dm = _option(lu, "mp", "dm", defaut=False)
        await _save_welcome_presentation(
            self.owner.bot, self.owner.guild.id,
            title=str(self.title_input.value).strip() or WELCOME_DEFAULT_TITLE,
            show_avatar=_option(lu, "avatar", defaut=True),
            show_member_count=_option(lu, "membres", "members", defaut=True),
            actor_id=interaction.user.id,
            ping=ping,
            goodbye_ping=ping_depart,
            dm=dm,
        )
        # Le récapitulatif nomme les DEUX. Il disait « Bienvenue enregistrée »
        # alors que le message de départ venait aussi d'être sauvegardé : on ne
        # voyait donc jamais que le départ était pris en compte, et Jayden l'a
        # signalé — « on voit que bienvenue ».
        # Dire l'état RÉEL : annoncer « mention activée » quoi qu'il arrive
        # faisait croire le réglage sans effet.
        recapitulatif = (
            f"**Bienvenue** — message enregistré · "
            f"{'notification activée' if ping else 'mention sans notification'}"
            f"{' · copie en message privé' if dm else ''}\n"
            f"**Départ** — message enregistré · "
            f"{'notification activée' if ping_depart else 'mention sans notification'}\n\n"
            "Les fonds se choisissent dans le dashboard parmi 3 modèles SentriX. "
            "Les tests n'envoient aucune notification."
        )
        await panels.envoyer(
            interaction.response,
            panels.avec_composants(
                panels.depuis_embed(embeds.success(recapitulatif, title="Bienvenue et départ enregistrés")),
                WelcomeTestView(self.owner.bot, self.owner.guild, interaction.user.id),
            ),
            ephemere=True,
        )


class WelcomeTestView(discord.ui.View):
    def __init__(self, bot, guild, author_id: int):
        super().__init__(timeout=180); self.bot = bot; self.guild = guild; self.author_id = author_id
    async def interaction_check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Ce test ne vous appartient pas.", ephemeral=True); return False
        return True
    @discord.ui.button(label="Tester la bienvenue", emoji="👋", style=discord.ButtonStyle.secondary)
    async def test(self, interaction, _button):
        if not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Membre Discord introuvable.", ephemeral=True)
        ok, message = await _send_welcome(self.bot, interaction.user, test=True)
        await panels.envoyer(interaction.response, panels.depuis_embed(embeds.success(message) if ok else embeds.error(message)), ephemere=True)

    @discord.ui.button(label="Tester le départ", emoji="🚪", style=discord.ButtonStyle.secondary)
    async def test_depart(self, interaction, _button):
        """Le départ n'avait aucun bouton de test : on configurait son message à
        l'aveugle et on le découvrait au premier vrai départ, trop tard pour
        corriger une faute de frappe."""
        if not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Membre Discord introuvable.", ephemeral=True)
        salon = await _send_goodbye(self.bot, interaction.user, test=True)
        if salon is None:
            return await panels.envoyer(
                interaction.response,
                panels.depuis_embed(embeds.error(
                    "Aucun salon de départ configuré, ou Discord a refusé l'envoi."
                )),
                ephemere=True,
            )
        await panels.envoyer(
            interaction.response,
            panels.depuis_embed(embeds.success(f"Test envoyé dans {salon.mention}.")),
            ephemere=True,
        )


class PaginatedNotificationSelect(discord.ui.Select):
    def __init__(self, view, rows):
        self.owner = view
        if not hasattr(view, "notification_page"): view.notification_page = 0
        total = len(rows); page_count = max(1, (total + 22) // 23)
        page = max(0, int(view.notification_page)) % page_count; view.notification_page = page
        chunk = rows[page * 23:page * 23 + 23]
        options = [discord.SelectOption(label=f"{str(row['platform']).title()} #{row['id']}"[:100], value=str(row["id"]), description=str(row["source_url"])[:100]) for row in chunk]
        if page_count > 1:
            options += [
                discord.SelectOption(label=f"← Page précédente ({page + 1}/{page_count})", value="__prev__"),
                discord.SelectOption(label=f"Page suivante → ({page + 1}/{page_count})", value="__next__"),
            ]
        if not options: options = [discord.SelectOption(label="Aucune notification", value="__none__")]
        super().__init__(placeholder="Choisir une notification", options=options[:25], row=2)
    async def callback(self, interaction):
        value = self.values[0]
        if value == "__next__": self.owner.notification_page += 1; self.owner.selected_notification = None
        elif value == "__prev__": self.owner.notification_page -= 1; self.owner.selected_notification = None
        elif value != "__none__": self.owner.selected_notification = int(value)
        await self.owner.refresh(interaction)


class NotificationManageViewV3(discord.ui.View):
    def __init__(self, owner, author_id: int):
        super().__init__(timeout=240); self.owner = owner; self.author_id = author_id
    async def interaction_check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Ce menu ne vous appartient pas.", ephemeral=True); return False
        return True
    def _selected_id(self): return getattr(self.owner, "selected_notification", None)
    @discord.ui.button(label="Ajouter", style=discord.ButtonStyle.success, row=0)
    async def add(self, interaction, _button): await interaction.response.send_modal(v2ui.NotificationSourceModal(self.owner, "add"))
    @discord.ui.button(label="Modifier", style=discord.ButtonStyle.secondary, row=0)
    async def edit(self, interaction, _button):
        if not self._selected_id(): return await interaction.response.send_message("Sélectionnez d’abord une source dans +setup.", ephemeral=True)
        await interaction.response.send_modal(v2ui.NotificationSourceModal(self.owner, "edit"))
    @discord.ui.button(label="Activer / Désactiver", style=discord.ButtonStyle.primary, row=1)
    async def toggle(self, interaction, _button):
        selected = self._selected_id()
        if not selected: return await interaction.response.send_message("Sélectionnez d’abord une source.", ephemeral=True)
        row = await self.owner.bot.db.fetchone("SELECT enabled FROM social_notifications WHERE guild_id=? AND id=?", (self.owner.guild.id, selected))
        if row is None: return await interaction.response.send_message("Source introuvable.", ephemeral=True)
        await self.owner.bot.db.execute("UPDATE social_notifications SET enabled=? WHERE guild_id=? AND id=?", (0 if row["enabled"] else 1, self.owner.guild.id, selected))
        await interaction.response.send_message(f"Source #{selected} : {'INACTIF' if row['enabled'] else 'ACTIF'}.", ephemeral=True)
    @discord.ui.button(label="Tester", style=discord.ButtonStyle.secondary, row=1)
    async def test(self, interaction, _button):
        selected = self._selected_id()
        if not selected: return await interaction.response.send_message("Sélectionnez d’abord une source.", ephemeral=True)
        row = await self.owner.bot.db.fetchone("SELECT * FROM social_notifications WHERE guild_id=? AND id=?", (self.owner.guild.id, selected))
        if row is None: return await interaction.response.send_message("Source introuvable.", ephemeral=True)
        channel = self.owner.guild.get_channel(int(row["discord_channel_id"])); role = self.owner.guild.get_role(int(row["role_id"]))
        if not isinstance(channel, (discord.TextChannel, discord.Thread)) or role is None:
            return await interaction.response.send_message("Le salon ou le rôle de cette source n’existe plus.", ephemeral=True)
        me = self.owner.guild.me; perms = channel.permissions_for(me) if me else discord.Permissions.none()
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            return await interaction.response.send_message(f"SentriX n’a pas les permissions d’envoi complètes dans {channel.mention}.", ephemeral=True)
        panel = embeds.brand(f"Test notification — {row['platform']}", row["custom_text"] or "Test de livraison SentriX : aucune publication réelle n’est créée.")
        if row["image_url"]: panel.set_image(url=row["image_url"])
        try:
            await channel.send(content=role.mention, embed=panel, allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[role], replied_user=False))
        except discord.HTTPException as exc:
            return await interaction.response.send_message(f"Échec du test : {exc}", ephemeral=True)
        await interaction.response.send_message(f"Test de la source #{selected} envoyé dans {channel.mention}.", ephemeral=True)
    @discord.ui.button(label="Supprimer", style=discord.ButtonStyle.danger, row=1)
    async def delete(self, interaction, _button):
        selected = self._selected_id()
        if not selected: return await interaction.response.send_message("Sélectionnez d’abord une source.", ephemeral=True)
        await self.owner.bot.db.execute("DELETE FROM social_notifications WHERE guild_id=? AND id=?", (self.owner.guild.id, selected))
        self.owner.selected_notification = None
        await interaction.response.send_message(f"Source #{selected} supprimée ; les autres sources sont intactes.", ephemeral=True)


async def _module_enable_errors(bot, guild: discord.Guild, category: str) -> list[str]:
    errors = []; me = guild.me
    if me is None: return ["SentriX n’est pas disponible dans le cache de ce serveur."]
    permissions = getattr(me, "guild_permissions", discord.Permissions.none()); labels = getattr(setup_ui, "PERM_LABELS", {})
    for permission in setup_ui.BOT_PERMS.get(category, ()):
        if not getattr(permissions, permission, False): errors.append(f"Permission du bot manquante : **{labels.get(permission, permission)}**.")
    if category == "logs":
        active = 0
        for log_type, meta in log_service.LOG_TYPES.items():
            if not meta.get("emits"): continue
            setting = await log_service.get_log_setting(bot, guild.id, log_type)
            if not setting.get("enabled"): continue
            active += 1; ok, reason = log_service.validate_channel(guild, setting.get("channel_id"))
            if not ok: errors.append(f"{meta.get('category', log_type)} : {reason}.")
        if active == 0: errors.append("Activez au moins **un type de log** et choisissez son salon avant d’activer le module Logs.")
    elif category == "welcome":
        channel, error = await _welcome_destination(bot, guild)
        if channel is None: errors.append(error or "Choisissez un salon de bienvenue.")
    elif category == "notifications":
        rows = await bot.db.fetchall("SELECT discord_channel_id,role_id FROM social_notifications WHERE guild_id=? AND enabled=1", (guild.id,))
        if not rows: errors.append("Ajoutez et activez au moins **une source de notification**.")
        for row in rows:
            if guild.get_channel(int(row["discord_channel_id"])) is None: errors.append("Une source active pointe vers un salon supprimé.")
            if guild.get_role(int(row["role_id"])) is None: errors.append("Une source active pointe vers un rôle supprimé.")
    elif category == "roles":
        conf = await bot.db.get_guild_config(guild.id)
        configured = any(_conf_value(conf, key) for key in ("autorole", "verify_role", "member_role", "booster_role"))
        if configured and not permissions.manage_roles: errors.append("Accordez **Gérer les rôles** à SentriX et placez son rôle au-dessus des rôles gérés.")
    return errors


async def _reset_config(bot, guild: discord.Guild, target: str) -> str:
    aliases = {"modération":"moderation","moderation":"moderation","sécurité":"security","securite":"security","security":"security","logs":"logs","tickets":"tickets","bienvenue":"welcome","welcome":"welcome","départ":"goodbye","depart":"goodbye","goodbye":"goodbye","rôles":"roles","roles":"roles","niveaux":"levels","levels":"levels","économie":"economy","economie":"economy","economy":"economy","notifications":"notifications","ia":"ai","ai":"ai","permissions":"permissions","tout":"all","all":"all"}
    target = aliases.get(target.casefold().strip(), target.casefold().strip())
    if target not in set(core.MODULES) | {"permissions", "all"}: raise ValueError("module_inconnu")
    targets = list(core.MODULES) + ["permissions"] if target == "all" else [target]; gid = guild.id
    for item in targets:
        if item in core.MODULES:
            await bot.db.execute("DELETE FROM module_settings WHERE guild_id=? AND module=?", (gid, item))
            # SQL direct : le cache de core ne peut pas le deviner.
            core.invalidate_module_cache(gid, item)
        if item == "permissions": await bot.db.execute("DELETE FROM command_role_permissions WHERE guild_id=?", (gid,))
        elif item == "security":
            await bot.db.execute("INSERT INTO automod_settings (guild_id) VALUES (?) ON CONFLICT(guild_id) DO NOTHING", (gid,))
            await bot.db.execute("UPDATE automod_settings SET antispam=0,antilink=0,antiinvite=0,antimention=0,anticaps=0,antiemoji=0,antiraid=0,antibot=0,antiaccount=0,antiscam=0,antinuke=0 WHERE guild_id=?", (gid,))
            await bot.db.execute("DELETE FROM trusted_members WHERE guild_id=?", (gid,)); await bot.db.execute("DELETE FROM antinuke_whitelist WHERE guild_id=?", (gid,)); core.invalidate_trusted_cache(gid)
        elif item == "logs":
            for _category in log_service.CATEGORIES:
                try:
                    await log_service.set_log_config(bot, gid, _category, channel_id=None, enabled=False)
                except Exception:
                    logger.warning("Étape non critique ignorée dans _reset_config", exc_info=True)
            for key in ("log_channel","log_messages","log_members","log_voice","log_roles","log_server","log_automod","log_moderation","ticket_log_channel"): await bot.db.set_guild_config(gid, key, None)
        elif item == "notifications": await bot.db.execute("DELETE FROM social_notifications WHERE guild_id=?", (gid,))
        elif item == "welcome":
            for key in ("welcome_channel","welcome_message","welcome_image_url"): await bot.db.set_guild_config(gid, key, None)
            await bot.db.execute("DELETE FROM welcome_presentation_v2 WHERE guild_id=?", (gid,))
            await event_backgrounds.supprimer(bot, gid, "welcome")
        elif item == "goodbye":
            for key in ("goodbye_channel","goodbye_message","goodbye_image_url"): await bot.db.set_guild_config(gid, key, None)
            await event_backgrounds.supprimer(bot, gid, "goodbye")
        elif item == "roles":
            for key in ("autorole","verify_role","verification_role","member_role","booster_role"): await bot.db.set_guild_config(gid, key, None)
            await bot.db.execute("DELETE FROM level_roles WHERE guild_id=?", (gid,))
            await welcome_autoroles.clear(bot, gid)
        elif item == "levels":
            for key in ("level_channel","level_message","level_image_url"): await bot.db.set_guild_config(gid, key, None)
            await event_backgrounds.supprimer(bot, gid, "level")
        elif item == "economy": await bot.db.execute("DELETE FROM economy_settings_v2 WHERE guild_id=?", (gid,))
        elif item == "ai":
            await bot.db.execute("DELETE FROM ai_feature_settings_v2 WHERE guild_id=?", (gid,))
            await voix_ia.regler(bot, gid, False, None)
        elif item == "moderation":
            for key in ("mod_role","mute_role","warn_role"): await bot.db.set_guild_config(gid, key, None)
    return target


# Libelles des cibles de reinitialisation. Ils remplacent une saisie libre ou il
# fallait deviner le nom exact du module : « bienvenue » passait, « accueil » non.
CIBLES_RESET = (
    ("moderation", "Modération", "Rôles staff, mute, avertissements"),
    ("security", "Sécurité", "AutoMod, anti-raid, listes de confiance"),
    ("logs", "Logs", "Toutes les catégories de journalisation"),
    ("tickets", "Tickets", "Panels, types et rôles support"),
    ("welcome", "Bienvenue", "Salon, message et image d'accueil"),
    ("goodbye", "Départs", "Salon et message de départ"),
    ("roles", "Rôles", "Autorôles, vérification, rôles de niveau"),
    ("levels", "Niveaux", "Salon d'annonce des niveaux"),
    ("economy", "Économie", "Réglages de monnaie et de boutique"),
    ("notifications", "Notifications", "YouTube, Twitch et TikTok"),
    ("ai", "IA", "Limites et permissions de l'assistant"),
    ("permissions", "Permissions", "Rôles autorisés par commande"),
    ("all", "Tout réinitialiser", "Les douze modules ci-dessus, d'un coup"),
)


class ResetConfigModal(discord.ui.Modal, title="Réinitialiser une configuration"):
    """Le module se choisissait en tapant son nom, et une faute donnait « module
    inconnu » sans dire lesquels existaient. La liste est maintenant affichee, avec
    ce que chaque reinitialisation efface reellement."""

    target = discord.ui.Label(
        text="Module à réinitialiser",
        description="Les données des membres (XP, argent, sanctions) ne sont jamais effacées.",
        component=discord.ui.Select(
            options=[
                discord.SelectOption(label=libelle, value=cle, description=detail)
                for cle, libelle, detail in CIBLES_RESET
            ],
            min_values=1,
            max_values=1,
        ),
    )
    confirm = discord.ui.Label(
        text="Confirmation",
        description="Tapez RESET en majuscules pour confirmer.",
        component=discord.ui.TextInput(placeholder="RESET", max_length=10),
    )

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    async def on_submit(self, interaction):
        if str(self.confirm.component.value).strip().upper() != "RESET":
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.warning("Rien n'a été réinitialisé. Tapez RESET en majuscules pour confirmer.", title='Confirmation incorrecte')), ephemere=True)
        choisis = list(getattr(self.target.component, "values", ()) or ())
        if not choisis:
            return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.warning('Sélectionnez le module à réinitialiser.', title='Aucun module choisi')), ephemere=True)
        target = await _reset_config(self.owner.bot, self.owner.guild, str(choisis[0]))
        libelle = next((l for c, l, _ in CIBLES_RESET if c == target), target)
        await panels.envoyer(interaction.response, panels.depuis_embed(embeds.success(f'Configuration **{libelle}** réinitialisée. Les données des membres (XP, argent, sanctions) sont conservées.', title='Réinitialisation effectuée')), ephemere=True)


async def _preview(interaction: discord.Interaction, kind: str) -> None:
    """Aperçu réel, sans notification : le même code que l'arrivée ou le départ."""
    bot = interaction.client
    if not isinstance(interaction.user, discord.Member):
        return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error("Membre Discord introuvable.")), ephemere=True)
    if kind == "welcome":
        ok, message = await _send_welcome(bot, interaction.user, test=True)
    else:
        salon = await _send_goodbye(bot, interaction.user, test=True)
        ok = salon is not None
        message = f"Test envoyé dans {salon.mention}." if ok else "Aucun salon de départ utilisable, ou Discord a refusé l'envoi."
    await panels.envoyer(interaction.response, panels.depuis_embed(embeds.success(message) if ok else embeds.error(message)), ephemere=True)


def _preview_button(kind: str) -> discord.ui.Button:
    button = discord.ui.Button(label="Aperçu", emoji="👁️", style=discord.ButtonStyle.secondary, row=1)

    async def callback(interaction: discord.Interaction):
        await _preview(interaction, kind)

    button.callback = callback
    return button


def _patch_setup_render() -> None:
    current = setup_ui.SetupView.render
    if getattr(current, "_sentrix_v2_completion", False): return
    def render_completion(self):
        current(self)
        if self.category in v2ui.MODULE_BY_CATEGORY:
            module = v2ui.MODULE_BY_CATEGORY[self.category]
            for item in self.children:
                if isinstance(item, discord.ui.Button) and item.label == "Activer / Désactiver le module":
                    async def toggle_checked(interaction, _module=module, _category=self.category):
                        enabled = await core.module_enabled(self.bot, self.guild.id, _module)
                        if not enabled:
                            errors = await _module_enable_errors(self.bot, self.guild, _category)
                            if errors: return await panels.envoyer(interaction.response, panels.depuis_embed(embeds.error('\n'.join((f'• {line}' for line in errors))[:3900], title='Impossible d’activer ce module')), ephemere=True)
                        await core.set_module_enabled(self.bot, self.guild.id, _module, not enabled, actor_id=interaction.user.id)
                        await self.audit(interaction.user.id, f"module:{_module}", "on" if not enabled else "off"); await self.refresh(interaction)
                    item.callback = toggle_checked; break
        if self.category is None:
            reset = discord.ui.Button(label="Réinitialiser configuration", style=discord.ButtonStyle.danger, row=1)
            async def reset_cb(interaction): await interaction.response.send_modal(ResetConfigModal(self))
            reset.callback = reset_cb; self.add_item(reset)
        async def welcome_settings_cb(interaction):
            conf = await self.bot.db.get_guild_config(self.guild.id); presentation = await _welcome_presentation(self.bot, self.guild.id)
            await interaction.response.send_modal(WelcomeSettingsModal(self, conf=conf, presentation=presentation))
        if self.category == "welcome":
            for item in self.children:
                if isinstance(item, discord.ui.Button) and item.label == "Texte / image de bienvenue":
                    item.callback = welcome_settings_cb; break
            self.add_item(_preview_button("welcome"))
        elif self.category == "goodbye":
            # Le message de départ se réglait depuis la page Bienvenue seulement :
            # sur sa propre page, rien ne permettait de le modifier ni de le voir.
            text = discord.ui.Button(label="Texte de départ", style=discord.ButtonStyle.secondary, row=1)
            text.callback = welcome_settings_cb
            self.add_item(text)
            self.add_item(_preview_button("goodbye"))
    render_completion._sentrix_v2_completion = True; render_completion._sentrix_previous = current; setup_ui.SetupView.render = render_completion


def _patch_setup_embed() -> None:
    current = setup_ui.SetupView.build_embed
    if getattr(current, "_sentrix_v2_completion", False): return
    async def build_embed_completion(self):
        panel = await current(self)
        if self.category == "welcome":
            p = await _welcome_presentation(self.bot, self.guild.id)
            panel.add_field(name="Affichage de bienvenue", value=f"**Titre :** {p['title']}\n**Avatar :** {'ACTIF' if p['show_avatar'] else 'INACTIF'}\n**Nombre de membres :** {'ACTIF' if p['show_member_count'] else 'INACTIF'}\n**Notification :** {'ACTIVE' if p.get('ping', False) else 'INACTIVE'}\n**Copie en message privé :** {'ACTIVE' if p.get('dm') else 'INACTIVE'}\n**Aperçu** envoie le vrai message, sans notifier personne.", inline=False)
        elif self.category == "notifications":
            row = await self.bot.db.fetchone("SELECT COUNT(*) AS n FROM social_notifications WHERE guild_id=?", (self.guild.id,)); count = int(row["n"] if row else 0)
            page = int(getattr(self, "notification_page", 0)) + 1; pages = max(1, (count + 22) // 23)
            panel.add_field(name="Navigation des sources", value=f"**{count} source(s)** • page **{min(page, pages)}/{pages}** • aucune source n’est masquée après la 25e.", inline=False)
        return panel
    build_embed_completion._sentrix_v2_completion = True; build_embed_completion._sentrix_previous = current; setup_ui.SetupView.build_embed = build_embed_completion


def _install_server_builder_minimal_profile() -> None:
    if "minimal" in server_builder.SERVER_TEMPLATES: return
    roles = [
        server_builder._role("Fondateur", discord.Color.dark_red(), server_builder.FOUNDER_PERMISSIONS, hoist=True),
        server_builder._role("Administrateur", discord.Color.orange(), server_builder.ADMIN_PERMISSIONS, hoist=True),
        server_builder._role("Modérateur", discord.Color.from_rgb(240,165,70), server_builder.MODERATOR_PERMISSIONS, hoist=True),
        server_builder._role("Support", discord.Color.teal(), server_builder.SUPPORT_PERMISSIONS, hoist=True),
        server_builder._role("Membre", discord.Color.from_rgb(120,135,160)), server_builder._role("Muet", discord.Color.dark_grey()),
    ]
    categories = [
        {"name":"ACCUEIL","privacy":"public","channels":[("annonces","readonly"),("règlement","readonly"),("bienvenue","text"),("départs","text"),("choix-des-rôles","readonly")]},
        {"name":"COMMUNAUTÉ","privacy":"public","channels":[("général","text"),("suggestions","text"),("commandes-bot","text")]},
        {"name":"SUPPORT","privacy":"public","channels":[("ouvrir-un-ticket","readonly")]},
        {"name":"TICKETS OUVERTS","privacy":"tickets","channels":[]},
        {"name":"STAFF","privacy":"staff","channels":[("staff-général","text"),("signalements","text")]},
        {"name":"LOGS","privacy":"staff","channels":[("logs-messages","readonly"),("logs-membres","readonly"),("logs-modération","readonly"),("logs-rôles","readonly"),("logs-salons","readonly"),("logs-vocaux","readonly"),("logs-tickets","readonly"),("logs-sécurité","readonly"),("logs-ressources","readonly")]},
    ]
    profile = {"label":"Essentiel / Minimal","description":"Structure propre et courte : accueil, communauté, support, staff et logs utiles.","roles":roles,"staff_role_name":"Modérateur","member_role_name":"Membre","categories":categories,"accent":discord.Color.blurple(),"announcement_title":"Serveur prêt","welcome_text":"Les salons essentiels sont prêts sans créer des dizaines de rôles ou catégories inutiles.","ticket_title":"Support","ticket_description":"Choisissez le motif de votre demande."}
    previous = dict(server_builder.SERVER_TEMPLATES); server_builder.SERVER_TEMPLATES.clear(); server_builder.SERVER_TEMPLATES["minimal"] = profile; server_builder.SERVER_TEMPLATES.update(previous)
    server_builder.TICKET_TYPES_BY_TEMPLATE["minimal"] = [
        {"name":"Support général","description":"Question ou demande d’aide.","button_style":"bleu","name_format":"support-{pseudo}","open_message":"Décrivez précisément votre demande."},
        {"name":"Signalement","description":"Signaler un membre ou un comportement.","button_style":"rouge","name_format":"signalement-{pseudo}","open_message":"Expliquez les faits et joignez les preuves utiles."},
    ]


def _install_managed_mode_command(bot) -> None:
    if bot.get_command("server-managed") is not None: return
    async def callback(ctx: commands.Context, mode: str = "status"):
        if ctx.guild is None: return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Cette commande doit être utilisée dans un serveur.')))
        normalized = str(mode or "status").casefold().strip()
        if normalized in {"status","etat","état"}:
            enabled = await managed_builder.is_managed(bot, ctx.guild.id)
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.info(f"Maintenance automatique de la structure du serveur : **{('ACTIVE' if enabled else 'INACTIVE')}**.\nINACTIVE signifie qu’aucun redémarrage de SentriX ne modifiera la structure du serveur.", title='Mode serveur géré')))
        if normalized not in {"on","off","actif","inactif","enable","disable"}: return await panels.envoyer(ctx, panels.depuis_embed(embeds.error('Utilisez `+server-managed on`, `off` ou `status`.')))
        enabled = normalized in {"on","actif","enable"}; await managed_builder.set_managed(bot, ctx.guild.id, enabled, actor_id=ctx.author.id)
        await panels.envoyer(ctx, panels.depuis_embed(embeds.success(f"Maintenance automatique : **{('ACTIVE' if enabled else 'INACTIVE')}**.\n" + ('SentriX pourra entretenir uniquement sa structure déjà créée.' if enabled else 'Aucun redémarrage ne modifiera automatiquement les salons/rôles.'))))
    callback = checks.is_owner_or_admin_for("configuration")(callback)
    bot.add_command(commands.hybrid_command(name="server-managed", description="Activer ou couper la maintenance automatique d’une structure SentriX.")(callback))


def install(bot) -> None:
    if getattr(bot, "_sentrix_setup_v2_completion", False): return
    setup_ui.NotificationSelect = PaginatedNotificationSelect
    # Le gestionnaire moderne vit dans setup_v2_ui et reçoit aussi les lignes
    # de sources. L'ancien V3 n'accepte que (owner, author_id) : l'écraser ici
    # provoquait TypeError au clic sur « Gérer les sources ».
    _patch_setup_render(); _patch_setup_embed(); _replace_welcome_listeners(bot); _install_server_builder_minimal_profile(); _install_managed_mode_command(bot)
    bot._sentrix_setup_v2_completion = True
    logger.info("Setup V2 completion installé : validation, reset, pagination, bienvenue et mode géré.")


__all__ = ["ensure_schema", "install"]
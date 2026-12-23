"""
Couche d'accès à la base de données SQLite (async, via aiosqlite).
Toutes les données du bot (sanctions, tickets, économie, niveaux, config, etc.)
sont stockées ici. Aucune adresse IP n'est jamais collectée ni stockée.
"""

import aiosqlite
import asyncio
import json
import logging
import os
import random
import sqlite3
import time

logger = logging.getLogger("bot.database")


_CONFIG_PERSISTENCE_MARKERS = (
    "guild_config",
    "module_settings",
    "automod_settings",
    "log_config",
    "welcome_presentation_v2",
    "event_backgrounds",
    "voix_ia",
    "welcome_autoroles",
    "ticket_panels_v2",
    "ticket_types_v2",
    "ticket_settings",
    "self_role_panels",
    "self_role_items",
    "reaction_role",
    "sentrix_economy_settings",
    "disabled_commands",
    "command_blocked_channels",
    "command_channel_blocks",
    "dashboard_role_access",
    "bot_managers",
    "social_notifications",
    "notification_sources",
    "automatic_verification_v4",
    "honeypot_verification",
    "sentrix_dashboard_auto_reaction",
    "sentrix_channel_message_rules",
    "starboard",
    "sticky",
    "scheduled_messages",
    "suggestion_settings",
    "invite_detection_settings",
)


#: 25/11/2026 (« chaque commande se lance en retard ») : réglages relus par
#: CHAQUE commande avant sa réponse (salons bloqués, salons autorisés, règles
#: par rôle). Ils changent rarement : lus une fois puis gardés en mémoire, et
#: oubliés dès qu'une écriture touche l'une de ces tables (ou après 60 s).
_TABLES_LUES_PAR_CHAQUE_COMMANDE = (
    "command_blocked_channels",
    "command_channel_blocks",
    "category_allowed_channels",
    "command_role_permissions",
)
_CACHE_REGLAGES_TTL = 60.0


def _table_lue_par_chaque_commande(query: str) -> bool:
    texte = str(query or "").lower()
    return any(table in texte for table in _TABLES_LUES_PAR_CHAQUE_COMMANDE)


def _is_configuration_write(query: str) -> bool:
    normalized = " ".join(str(query or "").strip().lower().split())
    if not normalized.startswith(("insert ", "update ", "delete ", "replace ")):
        return False
    return any(marker in normalized for marker in _CONFIG_PERSISTENCE_MARKERS)


def _parse_bank_amount(value: str, available: int) -> int | None:
    """Même logique que cogs/economy.py::_parse_amount, dupliquée ici pour que la
    résolution de 'all'/'tout' se fasse contre le solde lu SOUS _economy_lock (voir
    Database.move_cash_bank) plutôt que contre une lecture antérieure au verrou."""
    value = value.strip().lower()
    if value in ("all", "tout", "max"):
        return available
    try:
        return int(value)
    except ValueError:
        return None

# Créateur principal vérifié de SentriX. Ces informations sont recopiées dans la table
# bot_creators au démarrage afin que l'identité et les permissions ne dépendent pas
# uniquement de variables d'environnement éphémères.
PRIMARY_CREATOR_ID = 1355855757991481475
PRIMARY_CREATOR_DISPLAY_NAME = "Tomioka"
PRIMARY_CREATOR_USERNAME = "master132013"

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_config (
    guild_id INTEGER PRIMARY KEY,
    language TEXT DEFAULT 'fr',
    prefix TEXT DEFAULT '+',
    log_channel INTEGER,
    mod_role INTEGER,
    admin_role INTEGER,
    mute_role INTEGER,
    welcome_channel INTEGER,
    welcome_message TEXT,
    welcome_image_url TEXT,
    goodbye_image_url TEXT,
    level_image_url TEXT,
    goodbye_channel INTEGER,
    goodbye_message TEXT,
    rules_channel INTEGER,
    verification_channel INTEGER,
    verification_role INTEGER,
    verify_role INTEGER,
    verify_captcha_enabled INTEGER DEFAULT 1,
    verify_captcha_max_attempts INTEGER DEFAULT 3,
    security_level TEXT DEFAULT 'moyen',
    xp_multiplier REAL DEFAULT 1.0,
    xp_channel_disabled TEXT DEFAULT '',
    level_message TEXT,
    ticket_category INTEGER,
    ticket_log_channel INTEGER,
    autorole INTEGER,
    level_channel INTEGER,
    suggest_channel INTEGER,
    announce_channel INTEGER,
    giveaway_channel INTEGER,
    log_messages INTEGER,
    log_members INTEGER,
    log_voice INTEGER,
    log_roles INTEGER,
    log_server INTEGER,
    log_automod INTEGER,
    log_moderation INTEGER,
    warn_role INTEGER,
    warn_ban_threshold INTEGER DEFAULT 0,
    ticket_delete_delay INTEGER DEFAULT 30,
    ticket_transcript_dm INTEGER DEFAULT 1,
    ticket_rating_enabled INTEGER DEFAULT 1,
    member_role INTEGER,
    booster_role INTEGER,
    bot_commands_channel INTEGER,
    report_channel INTEGER,
    partner_channel INTEGER,
    stats_channel INTEGER,
    afk_channel INTEGER,
    error_channel INTEGER,
    stats_settings_json TEXT DEFAULT '{}',
    design_settings_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS social_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    source_url TEXT NOT NULL,
    platform TEXT NOT NULL,
    discord_channel_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    custom_text TEXT,
    image_url TEXT,
    last_item_id TEXT,
    last_item_url TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    last_checked_at INTEGER,
    UNIQUE(guild_id, source_url)
);

CREATE INDEX IF NOT EXISTS idx_social_notifications_enabled
ON social_notifications (enabled, guild_id);

-- État séparé par surface. YouTube possède plusieurs flux indépendants
-- (videos / shorts / streams) ; un seul last_item_id ne suffit pas.
CREATE TABLE IF NOT EXISTS social_notification_state (
    subscription_id INTEGER NOT NULL,
    surface TEXT NOT NULL,
    last_item_id TEXT,
    last_item_url TEXT,
    last_checked_at INTEGER,
    PRIMARY KEY (subscription_id, surface)
);

-- Déduplication des webhooks provider (Phyllo ou futur provider).
CREATE TABLE IF NOT EXISTS social_webhook_events (
    event_key TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    received_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS sanction_dm_templates (
    guild_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    message TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (guild_id, action)
);

CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    moderator_id INTEGER,
    reason TEXT,
    timestamp INTEGER
);

-- Journal unifié de TOUTES les sanctions (ban/tempban/unban/kick/mute/unmute/warn) — chaque
-- ligne correspond à une action RÉELLEMENT exécutée par le bot, avec un numéro de dossier
-- (case_number) séquentiel PAR SERVEUR (jamais partagé entre serveurs, jamais deviné).
-- Sert de "fiche de sanction" (Phase 3 de la refonte visuelle) et d'historique complet
-- d'un membre, contrairement à la table `warnings` qui ne couvrait que les avertissements.
CREATE TABLE IF NOT EXISTS sanctions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    case_number INTEGER,
    user_id INTEGER,
    moderator_id INTEGER,
    action TEXT,
    reason TEXT,
    duration_seconds INTEGER,
    created_at INTEGER
);

-- Historique immuable des modifications de raison. Modifier une raison ne doit jamais
-- effacer l'ancienne : chaque changement reste attribué au membre du staff qui l'a fait.
CREATE TABLE IF NOT EXISTS sanction_reason_edits_v1 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    sanction_id INTEGER NOT NULL,
    case_number INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    editor_id INTEGER NOT NULL,
    old_reason TEXT,
    new_reason TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tempactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    action TEXT,
    expires_at INTEGER
);

CREATE TABLE IF NOT EXISTS blacklist_words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    word TEXT
);

CREATE TABLE IF NOT EXISTS blacklist_users (
    guild_id INTEGER,
    user_id INTEGER,
    reason TEXT,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS blacklist_links (
    guild_id INTEGER NOT NULL,
    value TEXT NOT NULL,
    created_by INTEGER,
    created_at INTEGER,
    PRIMARY KEY (guild_id, value)
);

CREATE TABLE IF NOT EXISTS whitelist_domains (
    guild_id INTEGER,
    domain TEXT,
    PRIMARY KEY (guild_id, domain)
);

CREATE TABLE IF NOT EXISTS automod_settings (
    guild_id INTEGER PRIMARY KEY,
    antispam INTEGER DEFAULT 0,
    antilink INTEGER DEFAULT 0,
    antilink_strict INTEGER DEFAULT 0,
    antiinvite INTEGER DEFAULT 0,
    antimention INTEGER DEFAULT 0,
    anticaps INTEGER DEFAULT 0,
    antiemoji INTEGER DEFAULT 0,
    antiraid INTEGER DEFAULT 0,
    antibot INTEGER DEFAULT 0,
    antiaccount INTEGER DEFAULT 0,
    antiscam INTEGER DEFAULT 0,
    antinuke INTEGER DEFAULT 0,
    antiinsult INTEGER DEFAULT 0,
    security_vanity INTEGER DEFAULT 0,
    security_prune INTEGER DEFAULT 0,
    security_permissions INTEGER DEFAULT 0,
    join_gate INTEGER DEFAULT 0,
    risk_engine INTEGER DEFAULT 0,
    escalation INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS automod_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    filter_name TEXT,
    action TEXT,
    reason TEXT,
    timestamp INTEGER
);

CREATE TABLE IF NOT EXISTS automod_exempt_roles (
    guild_id INTEGER,
    role_id INTEGER,
    PRIMARY KEY (guild_id, role_id)
);

-- Périmètre dédié à l'anti-spam. Séparé des exemptions AutoMod globales :
-- un rôle peut contourner uniquement l'anti-spam sans devenir immunisé aux
-- liens, scams, insultes ou autres protections.
CREATE TABLE IF NOT EXISTS antispam_policy (
    guild_id INTEGER PRIMARY KEY,
    scope_mode TEXT NOT NULL DEFAULT 'all',
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS antispam_exempt_roles (
    guild_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, role_id)
);

CREATE TABLE IF NOT EXISTS antispam_protected_channels (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, channel_id)
);

-- Politique de contournement PAR protection de messages.
-- Les exemptions de rôle ET de membre sont limitées à une protection.
-- Les salons stricts prennent la priorité sur les deux types d'exemption.
CREATE TABLE IF NOT EXISTS security_filter_bypass_roles (
    guild_id INTEGER NOT NULL,
    filter_name TEXT NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, filter_name, role_id)
);

CREATE TABLE IF NOT EXISTS security_filter_bypass_members (
    guild_id INTEGER NOT NULL,
    filter_name TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, filter_name, user_id)
);

CREATE TABLE IF NOT EXISTS security_filter_strict_channels (
    guild_id INTEGER NOT NULL,
    filter_name TEXT NOT NULL,
    channel_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, filter_name, channel_id)
);

CREATE TABLE IF NOT EXISTS user_immunity_settings (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS antinuke_whitelist (
    guild_id INTEGER,
    user_id INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS automod_bot_allowlist (
    guild_id INTEGER NOT NULL,
    bot_id INTEGER NOT NULL,
    added_by INTEGER,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (guild_id, bot_id)
);

CREATE TABLE IF NOT EXISTS disabled_commands (
    guild_id INTEGER,
    command_name TEXT,
    PRIMARY KEY (guild_id, command_name)
);

CREATE TABLE IF NOT EXISTS ignored_channels (
    guild_id INTEGER,
    channel_id INTEGER,
    PRIMARY KEY (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS command_blocked_channels (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS command_channel_blocks (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    command_name TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (guild_id, channel_id, command_name)
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    channel_id INTEGER,
    user_id INTEGER,
    status TEXT DEFAULT 'ouvert',
    category TEXT DEFAULT 'general',
    priority TEXT DEFAULT 'normale',
    claimed_by INTEGER,
    created_at INTEGER,
    closed_at INTEGER,
    rating INTEGER,
    type_id INTEGER,
    locked INTEGER DEFAULT 0,
    last_activity_at INTEGER
);

CREATE TABLE IF NOT EXISTS ticket_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER,
    author_id INTEGER,
    note TEXT,
    timestamp INTEGER
);

CREATE TABLE IF NOT EXISTS ticket_panels (
    guild_id INTEGER,
    channel_id INTEGER,
    message_id INTEGER
);

CREATE TABLE IF NOT EXISTS economy (
    guild_id INTEGER,
    user_id INTEGER,
    cash INTEGER DEFAULT 0,
    bank INTEGER DEFAULT 0,
    last_daily INTEGER DEFAULT 0,
    last_weekly INTEGER DEFAULT 0,
    last_work INTEGER DEFAULT 0,
    last_crime INTEGER DEFAULT 0,
    last_beg INTEGER DEFAULT 0,
    last_rob INTEGER DEFAULT 0,
    protected_until INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS shop_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    name TEXT,
    price INTEGER,
    description TEXT,
    role_id INTEGER
);

CREATE TABLE IF NOT EXISTS shop_role_purchases (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    price_paid INTEGER NOT NULL,
    purchased_at INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, role_id)
);

CREATE TABLE IF NOT EXISTS shop_panels (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_by INTEGER,
    created_at INTEGER,
    PRIMARY KEY (guild_id, message_id)
);

CREATE TABLE IF NOT EXISTS inventory (
    guild_id INTEGER,
    user_id INTEGER,
    item_name TEXT,
    quantity INTEGER DEFAULT 1,
    UNIQUE (guild_id, user_id, item_name)
);

CREATE TABLE IF NOT EXISTS levels (
    guild_id INTEGER,
    user_id INTEGER,
    xp INTEGER DEFAULT 0,
    level INTEGER DEFAULT 0,
    last_message_time INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS level_roles (
    guild_id INTEGER,
    level INTEGER,
    role_id INTEGER,
    PRIMARY KEY (guild_id, level)
);

CREATE TABLE IF NOT EXISTS profiles (
    guild_id INTEGER,
    user_id INTEGER,
    bio TEXT,
    background TEXT,
    reputation INTEGER DEFAULT 0,
    last_rep INTEGER DEFAULT 0,
    birthday TEXT,
    married_to INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS giveaways (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    channel_id INTEGER,
    message_id INTEGER,
    prize TEXT,
    winners_count INTEGER DEFAULT 1,
    status TEXT DEFAULT 'actif',
    end_at INTEGER,
    winners TEXT,
    required_role_id INTEGER,
    required_level INTEGER,
    excluded_role_id INTEGER,
    bonus_role_id INTEGER,
    bonus_entries INTEGER DEFAULT 2,
    created_by INTEGER,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS giveaway_entries (
    giveaway_id INTEGER,
    user_id INTEGER,
    PRIMARY KEY (giveaway_id, user_id)
);

CREATE TABLE IF NOT EXISTS giveaway_blacklist (
    guild_id INTEGER,
    user_id INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    channel_id INTEGER,
    message_id INTEGER,
    name TEXT,
    description TEXT,
    start_at INTEGER,
    status TEXT DEFAULT 'planifie',
    created_by INTEGER,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS event_participants (
    event_id INTEGER,
    user_id INTEGER,
    PRIMARY KEY (event_id, user_id)
);

CREATE TABLE IF NOT EXISTS tournaments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    name TEXT,
    max_participants INTEGER DEFAULT 16,
    status TEXT DEFAULT 'inscriptions',
    bracket_data TEXT,
    created_by INTEGER,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS tournament_participants (
    tournament_id INTEGER,
    user_id INTEGER,
    PRIMARY KEY (tournament_id, user_id)
);

CREATE TABLE IF NOT EXISTS reaction_roles (
    guild_id INTEGER,
    channel_id INTEGER,
    message_id INTEGER,
    emoji TEXT,
    emoji_key TEXT,
    role_id INTEGER,
    label TEXT,
    created_by INTEGER
);

CREATE TABLE IF NOT EXISTS reaction_role_panels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT 'Choisissez vos rôles',
    description TEXT,
    created_by INTEGER,
    created_at INTEGER,
    UNIQUE (guild_id, message_id)
);

CREATE TABLE IF NOT EXISTS self_role_panels (
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT 'Choisissez vos rôles',
    created_by INTEGER,
    created_at INTEGER,
    PRIMARY KEY (guild_id, message_id)
);

CREATE TABLE IF NOT EXISTS self_role_items (
    guild_id INTEGER NOT NULL,
    panel_message_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, panel_message_id, role_id)
);

CREATE TABLE IF NOT EXISTS autorole (
    guild_id INTEGER,
    role_id INTEGER,
    PRIMARY KEY (guild_id, role_id)
);

CREATE TABLE IF NOT EXISTS verified_users (
    guild_id INTEGER,
    user_id INTEGER,
    verified_at INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

-- Session de CAPTCHA en cours pour un membre (cogs/verification.py). Une seule session
-- active par membre : un nouveau code écrase la précédente. locked_until fait patienter
-- un membre qui a épuisé ses tentatives sans jamais le bloquer définitivement.
CREATE TABLE IF NOT EXISTS verification_captcha_sessions (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    locked_until INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS command_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    command_name TEXT,
    timestamp INTEGER
);

CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    message_id INTEGER,
    content TEXT,
    status TEXT DEFAULT 'en_attente',
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS bug_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    content TEXT,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    channel_id INTEGER,
    guild_id INTEGER,
    text TEXT,
    trigger_at INTEGER,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS pets (
    guild_id INTEGER,
    user_id INTEGER,
    name TEXT DEFAULT 'Compagnon',
    level INTEGER DEFAULT 1,
    hunger INTEGER DEFAULT 100,
    last_fed INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    name TEXT,
    tracks TEXT
);

CREATE TABLE IF NOT EXISTS message_counts (
    guild_id INTEGER,
    user_id INTEGER,
    count INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS voice_totals (
    guild_id INTEGER,
    user_id INTEGER,
    seconds INTEGER DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS growth_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    member_count INTEGER,
    timestamp INTEGER
);

CREATE TABLE IF NOT EXISTS bot_managers (
    guild_id INTEGER,
    user_id INTEGER,
    added_by INTEGER,
    added_at INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

-- Permissions PAR CATÉGORIE d'un gestionnaire du bot (page 7 de /setup, Phase 2).
-- Une ligne = une catégorie accordée à un gestionnaire ("configuration", "tickets",
-- "moderation", "securite", "economie", ou "complete" qui vaut tout). Un gestionnaire
-- sans aucune ligne ici (ajouté via l'ancien système) est traité comme "complete" pour
-- ne rien casser de l'existant — voir Database.has_manager_permission().
CREATE TABLE IF NOT EXISTS bot_manager_permissions (
    guild_id INTEGER,
    user_id INTEGER,
    category TEXT,
    granted_by INTEGER,
    granted_at INTEGER,
    PRIMARY KEY (guild_id, user_id, category)
);

CREATE TABLE IF NOT EXISTS command_blacklist (
    user_id INTEGER PRIMARY KEY,
    reason TEXT,
    blacklisted_by INTEGER,
    blacklisted_at INTEGER
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- Identité persistante du/des créateur(s) officiel(s) de SentriX. Le contrôle des
-- permissions repose sur l'ID Discord numérique, jamais sur un pseudo modifiable.
CREATE TABLE IF NOT EXISTS bot_creators (
    user_id INTEGER PRIMARY KEY,
    display_name TEXT NOT NULL,
    username TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0,
    added_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS command_aliases (
    guild_id INTEGER,
    alias TEXT,
    command_name TEXT,
    PRIMARY KEY (guild_id, alias)
);

CREATE TABLE IF NOT EXISTS member_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    member_id INTEGER,
    inviter_id INTEGER,
    invite_code TEXT,
    joined_at INTEGER,
    left_at INTEGER,
    account_age_days INTEGER,
    fake_flags INTEGER,
    required_role_id INTEGER,
    role_confirmed INTEGER DEFAULT 0,
    pending_until INTEGER DEFAULT 0,
    quick_leave_seconds INTEGER DEFAULT 0
);

-- Configuration par serveur : une activation explicite avant de durcir le calcul.
CREATE TABLE IF NOT EXISTS invite_detection_settings (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    min_account_age_days INTEGER NOT NULL DEFAULT 7,
    block_self_invite INTEGER NOT NULL DEFAULT 1,
    require_avatar INTEGER NOT NULL DEFAULT 0,
    block_rejoins INTEGER NOT NULL DEFAULT 1,
    required_role_id INTEGER NOT NULL DEFAULT 0,
    credit_delay_hours INTEGER NOT NULL DEFAULT 0,
    quick_leave_seconds INTEGER NOT NULL DEFAULT 3600
);

-- 11/11/2026 : la mémoire des compteurs d'invitation de Discord.
-- Le nombre d'utilisations d'un lien est tenu par DISCORD, pas par le bot : il monte même
-- quand SentriX est éteint. Jusqu'ici ce compteur n'était gardé qu'en mémoire vive, et un
-- redémarrage le réécrivait sur les valeurs du moment : les arrivées survenues pendant la
-- coupure étaient avalées dans la nouvelle référence, définitivement invisibles.
-- Conservé en base, il permet de retrouver au démarrage ce qui s'est passé sans nous.
CREATE TABLE IF NOT EXISTS invite_code_meta (
    guild_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    last_seen_uses INTEGER NOT NULL DEFAULT 0,
    last_seen_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, code)
);

-- Invitations "bonus" : un ajustement manuel et traçable accordé par le staff (ex: un
-- concours, un événement) — jamais une valeur inventée par le bot, toujours une action
-- explicite d'un membre du staff, journalisée comme economy_transactions/reputation_history.
CREATE TABLE IF NOT EXISTS invite_bonuses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    amount INTEGER,
    reason TEXT,
    granted_by INTEGER,
    created_at INTEGER
);

-- ---------------------------------------------------------------------------
-- Outils de sécurité avancés : quarantaine, snapshots de rôles, sauvegarde
-- de la structure du serveur, audit des permissions (cogs/security_tools.py).
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS role_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    role_ids TEXT,
    label TEXT DEFAULT '',
    created_by INTEGER,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS quarantines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    user_id INTEGER,
    snapshot_id INTEGER,
    reason TEXT,
    moderator_id INTEGER,
    created_at INTEGER,
    expires_at INTEGER,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS server_backups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    label TEXT DEFAULT '',
    data_json TEXT,
    created_by INTEGER,
    created_at INTEGER
);

-- ---------------------------------------------------------------------------
-- Système de tickets v2 : entièrement piloté par Discord (cogs/tickets.py),
-- rien n'est écrit en dur dans le code. Un serveur peut avoir plusieurs panels,
-- chaque panel plusieurs types de tickets, chaque type son propre formulaire.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ticket_panels_v2 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    name TEXT DEFAULT 'Panel',
    title TEXT DEFAULT '🎫 Support',
    description TEXT DEFAULT 'Choisissez une option ci-dessous pour ouvrir un ticket.',
    color INTEGER,
    image_url TEXT,
    thumbnail_url TEXT,
    footer_text TEXT,
    channel_id INTEGER,
    message_id INTEGER,
    style TEXT DEFAULT 'select',
    max_per_member INTEGER DEFAULT 1,
    enabled INTEGER DEFAULT 1,
    banner_enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS ticket_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    panel_id INTEGER,
    guild_id INTEGER,
    name TEXT DEFAULT 'Support',
    description TEXT DEFAULT '',
    emoji TEXT DEFAULT '🎫',
    button_label TEXT DEFAULT '',
    button_style TEXT DEFAULT 'blurple',
    staff_role_id INTEGER,
    category_id INTEGER,
    name_format TEXT DEFAULT 'ticket-{pseudo}',
    open_message TEXT DEFAULT '',
    max_per_member INTEGER DEFAULT 1,
    autoclose_hours INTEGER DEFAULT 0,
    log_channel_id INTEGER,
    mention_staff INTEGER DEFAULT 1,
    use_form INTEGER DEFAULT 0,
    position INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ticket_form_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_type_id INTEGER,
    position INTEGER DEFAULT 0,
    label TEXT DEFAULT 'Question',
    placeholder TEXT DEFAULT '',
    style TEXT DEFAULT 'short',
    required INTEGER DEFAULT 1,
    min_length INTEGER DEFAULT 0,
    max_length INTEGER DEFAULT 500
);

CREATE TABLE IF NOT EXISTS ticket_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER,
    question_label TEXT,
    answer TEXT
);

CREATE TABLE IF NOT EXISTS ticket_button_settings (
    guild_id INTEGER PRIMARY KEY,
    config_json TEXT
);

-- Session en cours d'un assistant /setup : permet à l'assistant de survivre à un
-- redémarrage du bot (Railway redéploie très souvent pendant le développement).
-- Une ligne = un message d'assistant ouvert. "choices_json" contient tous les choix
-- pas encore définitivement enregistrés (page en cours, sélections en attente).
CREATE TABLE IF NOT EXISTS setup_sessions (
    message_id INTEGER PRIMARY KEY,
    guild_id INTEGER,
    channel_id INTEGER,
    author_id INTEGER,
    page INTEGER DEFAULT 0,
    choices_json TEXT DEFAULT '{}',
    updated_at INTEGER
);

-- Journal des modifications faites depuis /setup (refonte "centre de configuration") :
-- qui a changé quoi, quand, ancienne/nouvelle valeur. Ne contient JAMAIS de secret
-- (token, clé API) — uniquement des IDs de rôles/salons et des réglages. Consultable
-- depuis le bouton "📜 Historique" de la page d'accueil de /setup.
CREATE TABLE IF NOT EXISTS setup_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    module TEXT NOT NULL,
    action TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    created_at INTEGER NOT NULL
);

-- Historique des transactions économiques : /pay, /daily, /weekly, /work, /give-money...
-- sender_id est NULL pour une récompense (daily/weekly/work), rempli pour un transfert
-- entre deux membres (/pay) ou un ajustement staff (/give-money).
CREATE TABLE IF NOT EXISTS economy_transactions (
    transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    sender_id INTEGER,
    receiver_id INTEGER,
    transaction_type TEXT,
    amount INTEGER,
    created_at INTEGER,
    reason TEXT DEFAULT ''
);

-- Historique de réputation : qui a donné/retiré un point à qui, quand, et pourquoi.
CREATE TABLE IF NOT EXISTS reputation_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER,
    giver_id INTEGER,
    receiver_id INTEGER,
    amount INTEGER,
    reason TEXT DEFAULT '',
    created_at INTEGER
);

-- Session vocale EN COURS d'un membre (temps vocal, refonte /stats et /level).
-- Une ligne = un membre actuellement connecté à un salon vocal suivi. Permet de
-- retrouver "depuis quand" un membre est en vocal après un redémarrage du bot,
-- au lieu de perdre le suivi (l'ancien système gardait ça uniquement en mémoire).
CREATE TABLE IF NOT EXISTS voice_sessions (
    guild_id INTEGER,
    user_id INTEGER,
    channel_id INTEGER,
    joined_at INTEGER,
    PRIMARY KEY (guild_id, user_id)
);

-- Modèles d'embeds sauvegardés par +embed. Un modèle = tout ce qu'il faut pour reconstruire
-- le message (texte au-dessus, embed complet, champs, boutons-liens), séparé par guild_id :
-- deux serveurs peuvent avoir un modèle du même nom sans jamais se mélanger.
CREATE TABLE IF NOT EXISTS embed_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    content TEXT,
    title TEXT,
    description TEXT,
    colour INTEGER,
    author_name TEXT,
    author_icon_url TEXT,
    thumbnail_url TEXT,
    image_url TEXT,
    footer_text TEXT,
    footer_icon_url TEXT,
    timestamp_enabled INTEGER DEFAULT 0,
    fields_json TEXT DEFAULT '[]',
    buttons_json TEXT DEFAULT '[]',
    created_by INTEGER,
    created_at INTEGER,
    updated_at INTEGER,
    UNIQUE (guild_id, name)
);

-- Rôles supplémentaires (en plus de Gérer les messages / Gérer le serveur / gestionnaires
-- du bot) autorisés à utiliser +embed sur ce serveur — configurable via +embedconfig.
CREATE TABLE IF NOT EXISTS embed_allowed_roles (
    guild_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, role_id)
);

-- Réglages de l'IA (+aisetup), un jeu de valeurs par serveur. allowed_channel_ids et
-- allowed_role_ids sont des listes JSON d'IDs ; vides = aucune restriction (tout le monde,
-- partout, comme le comportement historique de /ask et /sentrix).
CREATE TABLE IF NOT EXISTS ai_settings (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    default_model TEXT NOT NULL DEFAULT 'terra',
    reasoning_effort TEXT NOT NULL DEFAULT 'medium',
    allowed_channel_ids TEXT NOT NULL DEFAULT '[]',
    allowed_role_ids TEXT NOT NULL DEFAULT '[]',
    cooldown_seconds INTEGER NOT NULL DEFAULT 8,
    per_minute_limit INTEGER NOT NULL DEFAULT 6,
    daily_limit INTEGER NOT NULL DEFAULT 50,
    max_question_length INTEGER NOT NULL DEFAULT 1500,
    memory_enabled INTEGER NOT NULL DEFAULT 1,
    memory_minutes INTEGER NOT NULL DEFAULT 30,
    response_style TEXT NOT NULL DEFAULT 'standard',
    language TEXT NOT NULL DEFAULT 'fr',
    logs_enabled INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER
);

-- Mémoire de conversation IA, persistante (survit à un redémarrage du bot), toujours
-- strictement séparée par guild_id + channel_id + user_id : deux utilisateurs, deux salons
-- ou deux serveurs différents ne partagent jamais la même conversation. Le champ
-- response_id permet de chaîner les tours via la Responses API (previous_response_id)
-- sans avoir à renvoyer tout l'historique à chaque appel. Purge : les lignes plus vieilles
-- que memory_minutes sont ignorées à la lecture et nettoyées périodiquement (voir
-- ai_service.py) — jamais mélangées, jamais lues au-delà de l'expiration.
CREATE TABLE IF NOT EXISTS ai_conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    response_id TEXT,
    created_at INTEGER NOT NULL
);

-- Suivi de consommation IA (cooldown / limite par minute / limite quotidienne / logs) —
-- une ligne par utilisateur par jour et par serveur. Ne contient jamais le contenu des
-- questions/réponses, uniquement des compteurs.
CREATE TABLE IF NOT EXISTS ai_usage (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    tokens_estimate INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, day)
);
"""

# Index sur les colonnes les plus interrogées : indispensable pour qu'un serveur de
# plusieurs dizaines de milliers de membres reste rapide (sans ça, chaque requête
# devient un balayage complet de table au fur et à mesure que les données grossissent).
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_warnings_guild_user ON warnings (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_tempactions_expires ON tempactions (expires_at);
CREATE INDEX IF NOT EXISTS idx_tickets_guild_status ON tickets (guild_id, status);
CREATE INDEX IF NOT EXISTS idx_tickets_channel ON tickets (channel_id);
CREATE INDEX IF NOT EXISTS idx_giveaways_status_end ON giveaways (status, end_at);
CREATE INDEX IF NOT EXISTS idx_giveaways_message ON giveaways (message_id);
CREATE INDEX IF NOT EXISTS idx_events_status_start ON events (status, start_at);
CREATE INDEX IF NOT EXISTS idx_command_logs_guild_cmd ON command_logs (guild_id, command_name);
CREATE INDEX IF NOT EXISTS idx_reminders_trigger ON reminders (trigger_at);
CREATE INDEX IF NOT EXISTS idx_reaction_roles_msg ON reaction_roles (guild_id, message_id);
CREATE INDEX IF NOT EXISTS idx_reaction_role_panels_guild ON reaction_role_panels (guild_id);
CREATE INDEX IF NOT EXISTS idx_self_role_panels_guild ON self_role_panels (guild_id);
CREATE INDEX IF NOT EXISTS idx_self_role_items_panel ON self_role_items (guild_id, panel_message_id);
CREATE INDEX IF NOT EXISTS idx_member_invites_inviter ON member_invites (guild_id, inviter_id);
CREATE INDEX IF NOT EXISTS idx_member_invites_member ON member_invites (guild_id, member_id);
CREATE INDEX IF NOT EXISTS idx_invite_bonuses_guild_user ON invite_bonuses (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_sanctions_guild_case ON sanctions (guild_id, case_number);
CREATE INDEX IF NOT EXISTS idx_sanctions_guild_user ON sanctions (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_sanction_reason_edits_case ON sanction_reason_edits_v1 (guild_id, case_number, created_at);
CREATE INDEX IF NOT EXISTS idx_levels_guild_rank ON levels (guild_id, level DESC, xp DESC);
CREATE INDEX IF NOT EXISTS idx_economy_guild_total ON economy (guild_id, (cash + bank) DESC);
CREATE INDEX IF NOT EXISTS idx_shop_role_purchases_guild_user ON shop_role_purchases (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_shop_panels_guild ON shop_panels (guild_id);
CREATE INDEX IF NOT EXISTS idx_blacklist_words_guild ON blacklist_words (guild_id);
CREATE INDEX IF NOT EXISTS idx_automod_logs_guild_time ON automod_logs (guild_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_automod_logs_guild_user ON automod_logs (guild_id, user_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_role_snapshots_guild_user ON role_snapshots (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_quarantines_active_expires ON quarantines (active, expires_at);
CREATE INDEX IF NOT EXISTS idx_quarantines_guild_user ON quarantines (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_server_backups_guild ON server_backups (guild_id);
CREATE INDEX IF NOT EXISTS idx_ticket_panels_v2_guild ON ticket_panels_v2 (guild_id);
CREATE INDEX IF NOT EXISTS idx_ticket_types_panel ON ticket_types (panel_id);
CREATE INDEX IF NOT EXISTS idx_ticket_form_questions_type ON ticket_form_questions (ticket_type_id);
CREATE INDEX IF NOT EXISTS idx_ticket_answers_ticket ON ticket_answers (ticket_id);
CREATE INDEX IF NOT EXISTS idx_setup_sessions_guild ON setup_sessions (guild_id);
CREATE INDEX IF NOT EXISTS idx_setup_history_guild_time ON setup_history (guild_id, created_at);
CREATE INDEX IF NOT EXISTS idx_bot_manager_permissions_guild_user ON bot_manager_permissions (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_voice_sessions_guild ON voice_sessions (guild_id);
CREATE INDEX IF NOT EXISTS idx_economy_transactions_guild ON economy_transactions (guild_id, created_at);
CREATE INDEX IF NOT EXISTS idx_reputation_history_guild ON reputation_history (guild_id, receiver_id);
CREATE INDEX IF NOT EXISTS idx_embed_templates_guild ON embed_templates (guild_id);
CREATE INDEX IF NOT EXISTS idx_embed_allowed_roles_guild ON embed_allowed_roles (guild_id);
CREATE INDEX IF NOT EXISTS idx_ai_conversations_lookup ON ai_conversations (guild_id, channel_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_usage_guild_user_day ON ai_usage (guild_id, user_id, day);
"""

# Valeurs par défaut du panneau +statsconfig — fusionnées avec ce qui est enregistré en
# base (guild_config.stats_settings_json) pour que toute clé absente (nouveau réglage
# ajouté plus tard, ou serveur qui n'a encore rien configuré) garde un comportement sûr.
DEFAULT_STATS_SETTINGS = {
    "color": 0x7C5CFC,
    "title_stats": "📊 Profil de {display_name}",
    "footer": "SentriX • Statistiques mises à jour à l'instant",
    "show_economy": True,
    "show_reputation": True,
    "show_voice": True,
    "show_messages": True,
    "show_join_date": True,
    "show_next_role": True,
    "bar_length": 10,
    # Barre XP violette par défaut (identité SentriX), demandé par Jayden — reste
    # personnalisable serveur par serveur via +statsconfig si besoin.
    "emoji_filled": "🟪",
    "emoji_empty": "⬛",
    "xp_cooldown": 60,
    "xp_min": 10,
    "xp_max": 25,
    "xp_disabled_on_commands": False,
    "xp_excluded_role_ids": [],
    "voice_ignored_channel_ids": [],
    "voice_ignore_solo": False,
    "buttons_visible": True,
    "allow_view_others": True,
    "economy_emoji": "🪙",
    "reputation_cooldown": 86400,
    # Annonces de niveau OFF tant que le staff ne les a pas activées explicitement.
    "level_announce_enabled": False,
    "level_announce_opt_in": False,
    "level_keep_old_roles": False,
    "level_rewards_enabled": True,
}

# Valeurs par défaut du panneau +designsetup (Phase 1 de la refonte visuelle) — fusionnées
# avec ce qui est enregistré en base (guild_config.design_settings_json). Ces réglages ne
# sont pas encore utilisés par les commandes existantes (utils/embeds.py reste la source
# tant qu'une commande n'a pas été migrée vers utils/design_system.py, Phases 2 à 5) : ils
# ne servent pour l'instant qu'à préparer la persistance, sans rien changer au comportement
# actuel du bot.
DEFAULT_DESIGN_SETTINGS = {
    "primary_color": 0x5865F2,
    "secondary_color": 0x7C5CFC,
    "success_color": 0x23A559,
    "warning_color": 0xF0B232,
    "danger_color": 0xF23F43,
    "footer": "SentriX",
    "show_avatars": True,
    "progress_length": 10,
    "progress_filled": "🟪",
    "progress_empty": "⬛",
    "compact_mode": False,
    "charts_enabled": True,
}

# Champs de la table economy dont le nom en base ("cash") diffère volontairement du nom
# affiché ("wallet") demandé par Jayden — renommer la colonne sur une base de 200 000
# membres est un risque inutile ; on ne renomme donc qu'à l'affichage (voir stats_service.py).

# Catégories de permissions disponibles pour un gestionnaire du bot (page 7 de /setup).
MANAGER_CATEGORIES = {
    "configuration": "⚙️ Configuration générale",
    "tickets": "🎫 Tickets",
    "moderation": "🛡️ Modération",
    "securite": "🔐 Sécurité / AutoMod",
    "economie": "💰 Économie",
    "embeds": "📨 Créateur d'embeds",
    "ai": "🤖 Intelligence artificielle",
    "complete": "🔑 Gestion complète",
}

# Colonnes ajoutées à guild_config après sa création initiale : CREATE TABLE IF NOT EXISTS
# ne touche pas une table déjà existante, donc sur une base déjà en place (ex: un volume
# persistant sur l'hébergeur), ces nouvelles colonnes doivent être ajoutées manuellement
# via ALTER TABLE au démarrage. Voir Database._migrate().
GUILD_CONFIG_NEW_COLUMNS = {
    "welcome_image_url": "TEXT",
    "goodbye_image_url": "TEXT",
    "level_image_url": "TEXT",
    "log_messages": "INTEGER",
    "log_members": "INTEGER",
    "log_voice": "INTEGER",
    "log_roles": "INTEGER",
    "log_server": "INTEGER",
    "log_automod": "INTEGER",
    "log_moderation": "INTEGER",
    "warn_role": "INTEGER",
    "warn_ban_threshold": "INTEGER DEFAULT 0",
    "ticket_delete_delay": "INTEGER DEFAULT 30",
    "ticket_transcript_dm": "INTEGER DEFAULT 1",
    "ticket_rating_enabled": "INTEGER DEFAULT 1",
    # Ajoutées en Phase 2 de la refonte de /setup (pages Rôles et Salons annexes).
    "member_role": "INTEGER",
    "booster_role": "INTEGER",
    "bot_commands_channel": "INTEGER",
    "report_channel": "INTEGER",
    "partner_channel": "INTEGER",
    "stats_channel": "INTEGER",
    "afk_channel": "INTEGER",
    "error_channel": "INTEGER",
    # Ajoutée pour la refonte de /stats et /level : un seul blob JSON regroupe TOUS les
    # réglages du panneau +statsconfig (couleur, textes, cooldown XP, bornes XP, rôles/
    # salons exclus, emojis de la barre, visibilité des champs...). On évite ainsi une
    # vingtaine de colonnes séparées pour un seul écran de configuration.
    "stats_settings_json": "TEXT DEFAULT '{}'",
    # Ajoutée pour la Phase 1 de la refonte visuelle (+designsetup) : mêmes principes que
    # stats_settings_json — un seul blob JSON pour tous les réglages de design.
    "design_settings_json": "TEXT DEFAULT '{}'",
    # CAPTCHA de vérification (cogs/verification.py) : le rôle configuré via verify_role
    # n'est plus donné immédiatement au clic sur "J'ai lu les règles", seulement après un
    # défi réussi. Activé par défaut : c'est l'amélioration de sécurité demandée, un
    # administrateur qui préfère l'ancien comportement instantané peut le désactiver depuis
    # /setup (section Règles).
    "verify_captcha_enabled": "INTEGER DEFAULT 1",
    "verify_captcha_max_attempts": "INTEGER DEFAULT 3",
}

# Même principe que GUILD_CONFIG_NEW_COLUMNS, mais pour automod_settings : "escalation"
# a été ajoutée après la création initiale de la table.
AUTOMOD_SETTINGS_NEW_COLUMNS = {
    # Anti-liens strict : bloque réellement tous les liens, y compris dans les salons
    # ignorés, pour le staff et sans appliquer la whitelist de domaines.
    "antilink_strict": "INTEGER DEFAULT 0",
    # 27/11/2026 : anti-liens « sauf GIFs » (Tenor, Giphy, GIF Discord) — choisi
    # dans /setup → Réglages avancés → Anti-liens. 0 = tous les liens bloqués.
    "antilink_gifs": "INTEGER DEFAULT 0",
    # Escalade automatique OFF tant qu'un administrateur ne l'a pas activée.
    "escalation": "INTEGER DEFAULT 0",
    # Filtre multilingue d'insultes : un filtre comme les autres, désactivé par défaut.
    "antiinsult": "INTEGER DEFAULT 0",
    # Protections anti-nuke avancées : séparées pour rester configurables depuis
    # commandes/dashboard sans casser les serveurs qui veulent seulement le socle.
    "security_vanity": "INTEGER DEFAULT 0",
    "security_prune": "INTEGER DEFAULT 0",
    "security_permissions": "INTEGER DEFAULT 0",
    "join_gate": "INTEGER DEFAULT 0",
    "risk_engine": "INTEGER DEFAULT 0",
}

# Même principe, pour la table tickets : "type_id" et "locked" ont été ajoutées avec
# le système de tickets v2 (panels/types/formulaires entièrement configurables).
TICKETS_NEW_COLUMNS = {
    "type_id": "INTEGER",
    "locked": "INTEGER DEFAULT 0",
    "last_activity_at": "INTEGER",
}

# Même principe, pour member_invites : "account_age_days" a été ajoutée en Phase 2 de la
# refonte visuelle pour permettre de distinguer les invitations "réelles" des "fake" à
# partir d'une donnée 100% réelle (âge du compte au moment de l'arrivée), jamais inventée.
MEMBER_INVITES_NEW_COLUMNS = {
    "account_age_days": "INTEGER",
    "fake_flags": "INTEGER",
    "required_role_id": "INTEGER",
    "role_confirmed": "INTEGER DEFAULT 0",
    "pending_until": "INTEGER DEFAULT 0",
    "quick_leave_seconds": "INTEGER DEFAULT 0",
}

INVITE_DETECTION_NEW_COLUMNS = {
    "block_self_invite": "INTEGER NOT NULL DEFAULT 1",
    "require_avatar": "INTEGER NOT NULL DEFAULT 0",
    "block_rejoins": "INTEGER NOT NULL DEFAULT 1",
    "required_role_id": "INTEGER NOT NULL DEFAULT 0",
    "credit_delay_hours": "INTEGER NOT NULL DEFAULT 0",
    "quick_leave_seconds": "INTEGER NOT NULL DEFAULT 3600",
}

# Même principe, pour giveaways : "image_url" ajoutée pour permettre une image sur
# l'embed du giveaway (demandé par Jayden), sans jamais recréer la table ni perdre
# les giveaways déjà en cours.
GIVEAWAYS_NEW_COLUMNS = {
    "image_url": "TEXT",
}

# L'ancien système de rôles-réactions ne mémorisait que le texte de l'emoji. Ces
# colonnes additives permettent les emojis personnalisés/animés (identifiés par leur
# ID), la reconstruction automatique du panneau et un libellé lisible par rôle.
REACTION_ROLES_NEW_COLUMNS = {
    "channel_id": "INTEGER",
    "emoji_key": "TEXT",
    "label": "TEXT",
    "created_by": "INTEGER",
}

# Ajoutée pour +levelcheck/+levelrepair (diagnostic du bug de réinitialisation des
# niveaux signalé par Jayden) : permet d'afficher "dernière mise à jour" sans se fier à
# last_message_time (qui ne bouge pas quand un admin utilise +add-xp/+set-xp). Colonne
# additive uniquement — ne touche à aucune donnée existante, les anciennes lignes gardent
# leur xp/level tels quels avec updated_at à 0 jusqu'à leur prochaine écriture.
LEVELS_NEW_COLUMNS = {
    "updated_at": "INTEGER DEFAULT 0",
}

# Table de log dédiée aux jeux (Partie 1 — récompenses de mini-jeux) : n'existe pas
# encore dans le schéma d'origine, créée ici de façon additive (CREATE TABLE IF NOT
# EXISTS) — aucune donnée existante n'est concernée par cette table.
GAME_TRANSACTIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS game_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    game_name TEXT NOT NULL,
    game_session_id TEXT NOT NULL,
    result TEXT NOT NULL,
    reward_amount INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    metadata_json TEXT DEFAULT '{}',
    UNIQUE (game_session_id)
);
CREATE INDEX IF NOT EXISTS idx_game_tx_guild_user ON game_transactions (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_game_tx_guild_game ON game_transactions (guild_id, game_name);

CREATE TABLE IF NOT EXISTS game_cooldowns (
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    game_name TEXT NOT NULL,
    last_used_at INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, game_name)
);

CREATE TABLE IF NOT EXISTS game_settings (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    disabled_games TEXT DEFAULT '[]',
    allowed_channel_ids TEXT DEFAULT '[]',
    blocked_channel_ids TEXT DEFAULT '[]',
    allowed_role_ids TEXT DEFAULT '[]',
    blocked_role_ids TEXT DEFAULT '[]',
    min_reward_multiplier REAL NOT NULL DEFAULT 1.0,
    max_reward_multiplier REAL NOT NULL DEFAULT 1.0,
    daily_limit INTEGER NOT NULL DEFAULT 50,
    event_multiplier REAL NOT NULL DEFAULT 1.0,
    logs_enabled INTEGER NOT NULL DEFAULT 1,
    leaderboard_enabled INTEGER NOT NULL DEFAULT 1,
    dm_results INTEGER NOT NULL DEFAULT 0,
    compact_mode INTEGER NOT NULL DEFAULT 0,
    default_difficulty TEXT NOT NULL DEFAULT 'normal',
    updated_at INTEGER
);
"""

# Journaux : ``log_config`` est l'UNIQUE source de vérité du routage.
#
# L'ancienne table ``log_settings`` n'est plus créée ici. La recréer à chaque connect()
# ressuscitait une table vide après la migration, ce qui annulait la migration au
# redémarrage suivant. Elle est désormais migrée puis archivée une seule fois par
# ``Database._migrate_logs()``.
GAME_STAKES_SCHEMA = """
CREATE TABLE IF NOT EXISTS game_stakes (
    game_id TEXT PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    game_name TEXT NOT NULL,
    amount INTEGER NOT NULL,
    -- reserved : débitée, partie pas encore affichée
    -- active   : partie affichée, aucune action du joueur
    -- committed: au moins une action significative — un redémarrage ne rend
    --            plus la mise, sinon un crash annulerait gratuitement une
    --            partie mal engagée
    -- won / lost / refunded : états terminaux
    state TEXT NOT NULL DEFAULT 'reserved',
    payout INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER,
    first_action_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL DEFAULT 0,
    settled_at INTEGER
);
-- Le balayage des mises orphelines au démarrage lit sur (state, created_at) :
-- sans cet index, il parcourrait toute la table à chaque boot.
CREATE INDEX IF NOT EXISTS idx_game_stakes_ouvertes ON game_stakes (state, created_at);
CREATE INDEX IF NOT EXISTS idx_game_stakes_joueur ON game_stakes (guild_id, user_id);
"""


TICKET_EVENTS_SCHEMA = """
-- Journal d'audit des tickets. Sa raison d'être première est l'identifiant
-- d'incident : `id` est la seule source d'un numéro stable, unique et
-- reproductible. Un identifiant tiré au hasard à l'envoi ne serait
-- retrouvable nulle part une fois le message du salon supprimé — et le salon
-- d'un ticket EST supprimé, automatiquement, quelques secondes après la
-- fermeture.
--
-- La table survit donc au salon : « TK-0042-317 » reste consultable en base
-- longtemps après la disparition du ticket 42.
CREATE TABLE IF NOT EXISTS ticket_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    ticket_id INTEGER,
    channel_id INTEGER,
    event TEXT NOT NULL,
    actor_id INTEGER,
    target_id INTEGER,
    details TEXT,
    created_at INTEGER NOT NULL
);
-- Consultation par ticket (reconstituer son histoire) et par serveur
-- (dernière activité tickets). Sans ces index, les deux parcourent tout.
CREATE INDEX IF NOT EXISTS idx_ticket_events_ticket
    ON ticket_events (ticket_id, id);
CREATE INDEX IF NOT EXISTS idx_ticket_events_guild
    ON ticket_events (guild_id, created_at DESC);
"""


AUTO_DROP_SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_drop_config (
    guild_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 0,
    channel_id INTEGER,
    min_amount INTEGER NOT NULL DEFAULT 100,
    max_amount INTEGER NOT NULL DEFAULT 500,
    interval_minutes INTEGER NOT NULL DEFAULT 60,
    last_drop_at INTEGER NOT NULL DEFAULT 0,
    updated_by INTEGER,
    updated_at INTEGER NOT NULL DEFAULT 0
);
"""


LOG_CONFIG_SCHEMA = """
CREATE TABLE IF NOT EXISTS log_config (
    guild_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    channel_id INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, category)
);
CREATE INDEX IF NOT EXISTS idx_log_config_guild ON log_config (guild_id);
"""

LOG_CATEGORIES: tuple[str, ...] = (
    "moderation", "messages", "members", "channels", "roles", "voice",
    "server", "tickets", "automod", "spam", "raid", "resources", "files", "soundboard",
)
DEFAULT_LOG_CATEGORY = "server"

# Mapping legacy EXPLICITE des valeurs rencontrées dans log_settings.log_type.
# Volontairement autonome : la migration tourne pendant connect(), avant le chargement
# des cogs, et ne doit dépendre d'aucun module qui importe config/Pillow.
LEGACY_LOG_TYPE_TO_CATEGORY: dict[str, str] = {
    **{key: key for key in LOG_CATEGORIES},
    # Anciennes clés préfixées écrites par les versions successives du +setup.
    "log_soundboard": "soundboard",
    "soundboard_create": "soundboard", "soundboard_update": "soundboard",
    "soundboard_delete": "soundboard", "soundboard_play": "soundboard",
    "log_moderation": "moderation",
    "log_messages": "messages",
    "log_members": "members",
    "log_channels": "channels",
    "log_roles": "roles",
    "log_voice": "voice",
    "log_server": "server",
    "log_channel": "server",
    "log_tickets": "tickets",
    "ticket_log_channel": "tickets",
    "log_automod": "automod",
    "log_spam": "spam",
    "log_raid": "raid",
    "log_resources": "resources",
    "log_dossiers": "resources",
    "log_files": "files",
    "log_protection": "automod",
    # Synonymes historiques.
    "protection": "automod",
    "system": "server",
    "dossiers": "resources",
    "guild": "server",
    "channel": "channels",
    "salon": "channels",
    "salons": "channels",
    "role": "roles",
    "membre": "members",
    "membres": "members",
    "vocal": "voice",
    "fichiers": "files",
    # Types d'événements écrits par erreur comme clé de configuration.
    "message_delete": "messages", "message_edit": "messages", "message_bulk": "messages",
    "member_join": "members", "member_leave": "members", "member_remove": "members",
    "member_update": "members", "member_roles": "members",
    "member_ban": "moderation", "member_unban": "moderation", "member_kick": "moderation",
    "member_timeout": "moderation", "member_untimeout": "moderation",
    "member_warn": "moderation", "member_clear": "moderation",
    "channel_create": "channels", "channel_delete": "channels", "channel_update": "channels",
    "role_create": "roles", "role_delete": "roles", "role_update": "roles",
    "voice_join": "voice", "voice_leave": "voice", "voice_move": "voice",
    "ticket_open": "tickets", "ticket_close": "tickets", "ticket_claim": "tickets",
    "ticket_unclaim": "tickets", "ticket_member_add": "tickets",
    "ticket_member_remove": "tickets", "ticket_rename": "tickets",
    "ticket_transfer": "tickets", "ticket_reopen": "tickets",
    "ticket_delete": "tickets", "ticket_rating": "tickets",
    "ticket_autoclose": "tickets", "ticket_note": "tickets",
    "ticket_bump": "tickets",
    "guild_update": "server",
}


def legacy_log_category(value: object) -> str | None:
    """Résout une valeur log_type historique. None = non résolue (routée vers server)."""
    key = str(value or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if not key:
        return None
    if key in LEGACY_LOG_TYPE_TO_CATEGORY:
        return LEGACY_LOG_TYPE_TO_CATEGORY[key]
    if key.startswith("log_"):
        return LEGACY_LOG_TYPE_TO_CATEGORY.get(key[4:])
    return None


# Colonnes historiques de guild_config -> catégorie canonique. Mapping figé : il décrit
# ce que la production a réellement écrit, pas ce qui serait logique aujourd'hui.
LEGACY_GUILD_CONFIG_LOG_COLUMNS: dict[str, str] = {
    "log_moderation": "moderation",
    "log_messages": "messages",
    "log_members": "members",
    "log_server": "channels",
    "log_roles": "roles",
    "log_voice": "voice",
    "log_channel": "server",
    "ticket_log_channel": "tickets",
    "log_automod": "automod",
}

# Seuil (en jours) en dessous duquel un compte est considéré "fake" pour le classement
# d'invitations — mêmes valeur et logique que l'heuristique "comptes suspects" déjà
# utilisée par cogs/invites.py (SUSPECT_ACCOUNT_AGE_DAYS), pour rester cohérent.
FAKE_INVITE_ACCOUNT_AGE_DAYS = 3
# Une invitation dont le membre repart moins de 1h après son arrivée est elle aussi
# comptée comme "fake" (test de bot/alt), même si le compte n'était pas tout jeune.
FAKE_INVITE_QUICK_LEAVE_SECONDS = 3600



#: La base principale ouverte par le bot (pour les modules qui gardaient leur
#: propre connexion au fichier SQLite, comme l'historique de utils/wide_logs).
ACTIVE: "Database | None" = None


def _postgres_schema(path: str | None = None) -> str:
    """Schéma Postgres de CETTE instance : deux bots branchés par erreur sur le même
    Postgres (SentriX et Bot'Odboug) ne partagent jamais leurs tables."""
    if path and os.getenv("SENTRIX_PG_SCHEMA_FROM_PATH", "").strip() == "1":
        # Tests uniquement : chaque fichier de base (un par test) a son propre schéma,
        # comme chaque fichier SQLite est une base vierge.
        import hashlib
        import uuid

        if str(path) == ":memory:":
            return "t_mem_" + uuid.uuid4().hex[:12]  # comme SQLite : une base vierge à chaque fois
        return "t_" + hashlib.sha1(str(path).encode()).hexdigest()[:16]
    explicit = os.getenv("SENTRIX_PG_SCHEMA", "").strip()
    if explicit:
        return explicit
    try:
        from utils.instance_identity import instance_key

        key = instance_key()
    except Exception:
        key = "sentrix"
    import re as _re

    return _re.sub(r"[^a-z0-9_]", "_", str(key).lower())[:50] or "sentrix"


def _postgres_url() -> str:
    """URL Postgres de la base principale (SENTRIX_POSTGRES_URL, sinon DATABASE_URL)."""
    return (
        os.getenv("SENTRIX_POSTGRES_URL") or os.getenv("POSTGRES_URL") or os.getenv("DATABASE_URL") or ""
    ).strip()


class _SharedConnection:
    """« async with » sur une connexion qu'on ne doit pas fermer en sortant."""

    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False

# 29/11/2026 : SQLite n'a qu'un écrivain à la fois, et le bot ouvre plusieurs
# connexions sur le même fichier (principale, transactions dédiées, historique
# des logs). Les 5 s par défaut d'aiosqlite donnaient « database is locked » sous
# charge ; 30 s, comme les connexions de sauvegarde.
_ATTENTE_VERROU_SQLITE = 30.0


class Database:
    """Petit wrapper async autour d'aiosqlite, partagé par tous les cogs."""

    def __init__(self, path: str):
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        # guild_config est lu à peu près à CHAQUE message/arrivée/départ/log sur TOUT le bot
        # (welcome, autorole, salons de logs, préfixe...). Sur un serveur de plusieurs dizaines
        # ou centaines de milliers de membres, ça représente un très gros volume d'événements :
        # sans cache, chacun ferait un aller-retour SQLite pour une ligne qui ne change presque
        # jamais. On garde donc la config de chaque serveur en mémoire, invalidée uniquement
        # quand elle est explicitement modifiée (set_guild_config / reset).
        self._guild_config_cache: dict[int, "aiosqlite.Row"] = {}
        # HA : une modification de configuration déclenche un snapshot durable
        # rapproché afin qu'un rolling deploy ne puisse pas restaurer une config ancienne.
        self._config_snapshot_callback = None
        self._config_snapshot_task: asyncio.Task | None = None
        self._config_snapshot_dirty = False
        self._config_snapshot_delay = 0.8
        # Protège toute opération économique qui fait "vérifier le solde/cooldown PUIS
        # écrire" (paiement, daily, weekly, work, réputation) contre une double exécution
        # simultanée (deux clics rapides, ou /daily lancé deux fois avant la première
        # écriture) qui contournerait sinon la vérification — c'est ce qui garantit
        # "empêcher les doubles récompenses" et l'absence de double dépense sur /pay.
        self._economy_lock = asyncio.Lock()
        # Protège l'attribution du numéro de dossier (case_number) : deux sanctions prises
        # au même moment sur le même serveur (deux modérateurs qui agissent en même temps)
        # ne doivent jamais recevoir le même numéro.
        self._sanctions_lock = asyncio.Lock()
        self._cache_reglages: dict = {}
        # Revue Codex (PR #728) : une lecture partie AVANT une écriture ne doit
        # pas republier l'ancien résultat après coup.
        self._generation_reglages = 0
        self._invite_join_lock = asyncio.Lock()

    @property
    def backend(self) -> str:
        """« postgres » si SENTRIX_DB_BACKEND=postgres et une URL Postgres est fournie."""
        wanted = os.getenv("SENTRIX_DB_BACKEND", "sqlite").strip().lower()
        if wanted in {"postgres", "postgresql", "pg"} and _postgres_url():
            return "postgres"
        return "sqlite"

    def _isolated_connection(self):
        """Une connexion pour une transaction dédiée (SQLite : un second fichier
        ouvert ; Postgres : la connexion principale, déjà sérialisée)."""
        if self.backend == "postgres":
            return _SharedConnection(self._conn)
        return aiosqlite.connect(self.path, timeout=_ATTENTE_VERROU_SQLITE)

    async def connect(self):
        global ACTIVE
        ACTIVE = self
        if self.backend == "postgres":
            from database.pg_backend import PgConnection

            # Même code SQL que SQLite, traduit à la volée (database/pg_dialect.py).
            self._conn = await PgConnection.connect(
                _postgres_url(),
                schema=_postgres_schema(self.path),
                pool_size=int(os.getenv("SENTRIX_PG_POOL", "8") or 8),
            )
        else:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            self._conn = await aiosqlite.connect(self.path, timeout=_ATTENTE_VERROU_SQLITE)
        self._conn.row_factory = aiosqlite.Row
        # WAL = lectures/écritures concurrentes sans se bloquer mutuellement.
        # synchronous=NORMAL = bon compromis vitesse/sécurité, recommandé avec WAL.
        # Ces deux réglages sont ce qui permet à SQLite de tenir la charge sur un
        # gros serveur (plusieurs milliers de membres actifs en même temps).
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.executescript(SCHEMA)
        await self._conn.executescript(INDEXES)
        # Nouvelles tables additives (jeux + logs indépendants) : CREATE TABLE IF NOT
        # EXISTS, ne touche à aucune table/donnée déjà existante.
        await self._conn.executescript(GAME_TRANSACTIONS_SCHEMA)
        await self._conn.executescript(LOG_CONFIG_SCHEMA)
        await self._conn.executescript(AUTO_DROP_SCHEMA)
        await self._conn.executescript(GAME_STAKES_SCHEMA)
        await self._conn.executescript(TICKET_EVENTS_SCHEMA)
        await self._migrate()
        await self._conn.execute(
            "INSERT INTO bot_creators (user_id, display_name, username, is_primary, added_at) "
            "VALUES (?, ?, ?, 1, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "display_name = excluded.display_name, username = excluded.username, is_primary = 1",
            (
                PRIMARY_CREATOR_ID,
                PRIMARY_CREATOR_DISPLAY_NAME,
                PRIMARY_CREATOR_USERNAME,
                now(),
            ),
        )
        await self._conn.commit()

    async def _migrate(self):
        """Ajoute les colonnes manquantes si les tables existaient déjà avant leur
        introduction (utile si la base survit aux redéploiements, ex: volume persistant)."""

        # Migration rétrocompatible du premier périmètre anti-spam (V1) vers la
        # politique générique. Les anciens "salons protégés" correspondaient en
        # réalité au besoin exprimé de salons STRICTS : on les conserve donc comme
        # tels, puis l'anti-spam revient à son comportement historique sur tout le
        # serveur. L'opération est idempotente et ne supprime aucune donnée.
        await self._conn.execute(
            "INSERT OR IGNORE INTO security_filter_bypass_roles (guild_id,filter_name,role_id) "
            "SELECT guild_id,'antispam',role_id FROM antispam_exempt_roles"
        )
        await self._conn.execute(
            "INSERT OR IGNORE INTO security_filter_strict_channels (guild_id,filter_name,channel_id) "
            "SELECT guild_id,'antispam',channel_id FROM antispam_protected_channels"
        )
        await self._conn.execute(
            "UPDATE antispam_policy SET scope_mode='all' WHERE scope_mode <> 'all'"
        )
        cur = await self._conn.execute("PRAGMA table_info(guild_config)")
        existing = {row[1] for row in await cur.fetchall()}
        for column, col_type in GUILD_CONFIG_NEW_COLUMNS.items():
            if column not in existing:
                await self._conn.execute(f"ALTER TABLE guild_config ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(levels)")
        existing_levels = {row[1] for row in await cur.fetchall()}
        for column, col_type in LEVELS_NEW_COLUMNS.items():
            if column not in existing_levels:
                await self._conn.execute(f"ALTER TABLE levels ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(automod_settings)")
        existing_automod = {row[1] for row in await cur.fetchall()}
        for column, col_type in AUTOMOD_SETTINGS_NEW_COLUMNS.items():
            if column not in existing_automod:
                await self._conn.execute(f"ALTER TABLE automod_settings ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(tickets)")
        existing_tickets = {row[1] for row in await cur.fetchall()}
        for column, col_type in TICKETS_NEW_COLUMNS.items():
            if column not in existing_tickets:
                await self._conn.execute(f"ALTER TABLE tickets ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(member_invites)")
        existing_invites = {row[1] for row in await cur.fetchall()}
        for column, col_type in MEMBER_INVITES_NEW_COLUMNS.items():
            if column not in existing_invites:
                await self._conn.execute(f"ALTER TABLE member_invites ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(invite_detection_settings)")
        existing_detection = {row[1] for row in await cur.fetchall()}
        for column, col_type in INVITE_DETECTION_NEW_COLUMNS.items():
            if column not in existing_detection:
                await self._conn.execute(f"ALTER TABLE invite_detection_settings ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(giveaways)")
        existing_giveaways = {row[1] for row in await cur.fetchall()}
        for column, col_type in GIVEAWAYS_NEW_COLUMNS.items():
            if column not in existing_giveaways:
                await self._conn.execute(f"ALTER TABLE giveaways ADD COLUMN {column} {col_type}")

        cur = await self._conn.execute("PRAGMA table_info(reaction_roles)")
        existing_reaction_roles = {row[1] for row in await cur.fetchall()}
        for column, col_type in REACTION_ROLES_NEW_COLUMNS.items():
            if column not in existing_reaction_roles:
                await self._conn.execute(f"ALTER TABLE reaction_roles ADD COLUMN {column} {col_type}")

        # Paramètre visuel ADDITIF des anciens panneaux. Aucun champ existant supprimé.
        ticket_panel_columns = await self._table_columns("ticket_panels_v2")
        if "banner_enabled" not in ticket_panel_columns:
            await self._conn.execute(
                "ALTER TABLE ticket_panels_v2 ADD COLUMN banner_enabled INTEGER NOT NULL DEFAULT 1"
            )

        # Titre du formulaire d'ouverture (23/12/2026). Vide : le nom du type, comme avant.
        if "form_title" not in await self._table_columns("ticket_types"):
            await self._conn.execute("ALTER TABLE ticket_types ADD COLUMN form_title TEXT NOT NULL DEFAULT ''")

        await self._migrate_logs()

    async def _table_columns(self, table: str) -> set[str]:
        cur = await self._conn.execute(f"PRAGMA table_info({table})")
        return {str(row[1]) for row in await cur.fetchall()}

    async def _migrate_logs(self) -> None:
        """Migre une fois pour toutes le routage des logs vers ``log_config``.

        Deux sources historiques sont reprises : la table ``log_settings`` et les
        anciennes colonnes ``log_*`` de ``guild_config``. Une valeur qui ne se résout
        pas est routée vers ``server`` et tracée — jamais perdue.

        Arbitrage à l'intérieur d'une même catégorie, dans cet ordre :
        1. une ligne avec salon bat une ligne sans salon ;
        2. activée bat désactivée ;
        3. la plus récente gagne.

        Idempotent : ``log_settings`` est archivée à la fin, donc un second passage ne
        trouve plus rien à migrer.
        """
        now_ts = now()
        # (rang_salon, rang_actif, updated_at) -> (channel_id, enabled)
        candidates: dict[tuple[int, str], tuple[tuple[int, int, int], int | None, int]] = {}
        unresolved: list[str] = []

        def offer(guild_id: int, category: str, channel_id, enabled, updated_at: int) -> None:
            channel = int(channel_id) if channel_id else None
            flag = 1 if enabled else 0
            rank = (1 if channel else 0, flag, int(updated_at or 0))
            key = (int(guild_id), category)
            current = candidates.get(key)
            if current is None or rank > current[0]:
                candidates[key] = (rank, channel, flag)

        # --- Source 1 : table log_settings ---------------------------------------
        columns = await self._table_columns("log_settings")
        if {"guild_id", "log_type", "channel_id"}.issubset(columns):
            select = "guild_id, log_type, channel_id"
            select += ", enabled" if "enabled" in columns else ", 1 AS enabled"
            select += ", updated_at" if "updated_at" in columns else ", 0 AS updated_at"
            cur = await self._conn.execute(f"SELECT {select} FROM log_settings")
            for row in await cur.fetchall():
                raw = str(row[1] or "")
                category = legacy_log_category(raw)
                if category not in LOG_CATEGORIES:
                    unresolved.append(raw)
                    category = DEFAULT_LOG_CATEGORY
                offer(row[0], category, row[2], row[3], row[4])

        # --- Source 2 : colonnes log_* de guild_config ----------------------------
        guild_columns = await self._table_columns("guild_config")
        usable = {
            column: category
            for column, category in LEGACY_GUILD_CONFIG_LOG_COLUMNS.items()
            if column in guild_columns
        }
        if usable and "guild_id" in guild_columns:
            names = ", ".join(usable)
            cur = await self._conn.execute(f"SELECT guild_id, {names} FROM guild_config")
            ordered = list(usable.items())
            for row in await cur.fetchall():
                for index, (_column, category) in enumerate(ordered, start=1):
                    value = row[index]
                    if value:
                        # updated_at=0 : une colonne guild_config perd toujours contre une
                        # ligne log_settings horodatée, mais remplit une catégorie vide.
                        offer(row[0], category, value, 1, 0)

        # --- Écriture canonique ---------------------------------------------------
        written = 0
        for (guild_id, category), (_rank, channel_id, enabled) in candidates.items():
            await self._conn.execute(
                "INSERT INTO log_config (guild_id, category, channel_id, enabled, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(guild_id, category) DO UPDATE SET "
                "channel_id = COALESCE(log_config.channel_id, excluded.channel_id), "
                "enabled = CASE WHEN log_config.channel_id IS NULL "
                "THEN excluded.enabled ELSE log_config.enabled END, "
                "updated_at = MAX(log_config.updated_at, excluded.updated_at)",
                (guild_id, category, channel_id, enabled, now_ts),
            )
            written += 1

        if unresolved:
            logger.warning(
                "MIGRATION LOGS %s valeurs log_type non résolues routées vers '%s' : %s",
                len(unresolved), DEFAULT_LOG_CATEGORY, sorted(set(unresolved)),
            )

        # Les premières migrations ignoraient Soundboard et l'envoyaient vers
        # server. Restaurer uniquement sa route explicite depuis les archives,
        # sans écraser une catégorie déjà reconfigurée ou désactivée.
        backups = await self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND (name='log_settings_backup' OR name LIKE 'log_settings_backup_%') ORDER BY name DESC"
        )
        for backup_row in await backups.fetchall():
            table = str(backup_row[0])
            if table != "log_settings_backup" and not (
                table.startswith("log_settings_backup_")
                and table[len("log_settings_backup_"):].isdigit()
            ):
                continue
            if not all(char.isalnum() or char == "_" for char in table):
                continue
            backup_columns = await self._table_columns(table)
            if not {"guild_id", "log_type", "channel_id"}.issubset(backup_columns):
                continue
            enabled_column = "enabled" if "enabled" in backup_columns else "1"
            updated_column = "updated_at" if "updated_at" in backup_columns else "0"
            await self._conn.execute(
                f"INSERT OR IGNORE INTO log_config (guild_id,category,channel_id,enabled,updated_at) "
                f"SELECT guild_id, 'soundboard', channel_id, {enabled_column}, {updated_column} "
                f"FROM {table} WHERE log_type IN ('soundboard','log_soundboard',"
                "'soundboard_create','soundboard_update','soundboard_delete','soundboard_play') "
                f"ORDER BY {updated_column if updated_column != '0' else 'guild_id'} DESC"
            )

        # --- Archivage de log_settings -------------------------------------------
        if columns:
            backup = "log_settings_backup"
            cur = await self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (backup,)
            )
            if await cur.fetchone() is not None:
                backup = f"log_settings_backup_{now_ts}"
            # Les triggers des anciennes couches pointent vers log_settings : ils
            # disparaissent avec le renommage, mais on les retire explicitement pour
            # qu'aucun ne survive sur la table archivée.
            for trigger in (
                "sentrix_log_settings_insert",
                "sentrix_log_settings_update",
                "sentrix_log_settings_to_config_insert",
                "sentrix_log_settings_to_config_update",
            ):
                await self._conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            await self._conn.execute(f"ALTER TABLE log_settings RENAME TO {backup}")
            logger.warning(
                "MIGRATION LOGS terminée : %s routes dans log_config, log_settings archivée en %s.",
                written, backup,
            )

    def set_config_snapshot_callback(self, callback, *, delay: float = 0.8) -> None:
        self._config_snapshot_callback = callback
        self._config_snapshot_delay = max(0.1, min(float(delay), 5.0))

    def _schedule_config_snapshot(self) -> None:
        if self._config_snapshot_callback is None:
            return
        self._config_snapshot_dirty = True
        task = self._config_snapshot_task
        if task is not None and not task.done():
            return

        async def runner():
            try:
                while self._config_snapshot_dirty:
                    await asyncio.sleep(self._config_snapshot_delay)
                    self._config_snapshot_dirty = False
                    result = await self._config_snapshot_callback(
                        reason="config_change",
                        clean_shutdown=False,
                    )
                    if not result.get("stored"):
                        logger.warning("Snapshot config durable non stocké: %s", result)
                    else:
                        logger.info(
                            "Snapshot config durable stocké id=%s.",
                            result.get("snapshot_id"),
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Snapshot config durable impossible.")

        self._config_snapshot_task = asyncio.create_task(
            runner(),
            name="sentrix-config-durable-snapshot",
        )

    async def close(self):
        task = self._config_snapshot_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=30)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                logger.warning("Snapshot config encore en cours pendant la fermeture.")
            except Exception:
                logger.warning("Fin du snapshot config impossible.", exc_info=True)
        if self._conn:
            await self._conn.close()

    async def execute(self, query: str, params: tuple = ()):
        ecrit_reglages = _table_lue_par_chaque_commande(query) and not str(query).lstrip().lower().startswith(
            ("select", "create table if not exists", "create index if not exists", "create unique index if not exists")
        )
        if ecrit_reglages:
            self._generation_reglages += 1
            self._cache_reglages.clear()
        try:
            fast = getattr(self._conn, "execute_and_commit", None)
            if fast is not None:
                cur = await fast(query, params)
            else:
                cur = await self._conn.execute(query, params)
                await self._conn.commit()
        finally:
            if ecrit_reglages:
                self._generation_reglages += 1
                self._cache_reglages.clear()
        if cur.rowcount != 0 and _is_configuration_write(query):
            self._schedule_config_snapshot()
        return cur

    async def fetchone(self, query: str, params: tuple = ()):
        cle = self._cle_reglages("one", query, params)
        if cle is not None:
            trouve = self._cache_reglages.get(cle)
            if trouve is not None and time.monotonic() - trouve[0] < _CACHE_REGLAGES_TTL:
                return trouve[1]
        generation = self._generation_reglages
        cur = await self._conn.execute(query, params)
        row = await cur.fetchone()
        await cur.close()
        if cle is not None and generation == self._generation_reglages:
            self._cache_reglages[cle] = (time.monotonic(), row)
        return row

    async def fetchall(self, query: str, params: tuple = ()):
        cle = self._cle_reglages("all", query, params)
        if cle is not None:
            trouve = self._cache_reglages.get(cle)
            if trouve is not None and time.monotonic() - trouve[0] < _CACHE_REGLAGES_TTL:
                return list(trouve[1])
        generation = self._generation_reglages
        cur = await self._conn.execute(query, params)
        rows = await cur.fetchall()
        await cur.close()
        if cle is not None and generation == self._generation_reglages:
            self._cache_reglages[cle] = (time.monotonic(), list(rows))
        return rows

    def _cle_reglages(self, sorte: str, query: str, params) -> tuple | None:
        """Clé de cache pour une LECTURE des réglages relus par chaque commande."""
        if not _table_lue_par_chaque_commande(query):
            return None
        if not str(query).lstrip().lower().startswith("select"):
            return None
        if len(self._cache_reglages) > 5000:
            self._cache_reglages.clear()
        try:
            return (sorte, query, tuple(params or ()))
        except TypeError:
            return None

    # ---------- Créateur(s) officiel(s) du bot ----------

    async def is_bot_creator(self, user_id: int) -> bool:
        """Vérifie l'identité avec l'ID Discord numérique stocké en base."""
        row = await self.fetchone(
            "SELECT 1 FROM bot_creators WHERE user_id = ?",
            (user_id,),
        )
        return row is not None

    async def get_primary_bot_creator(self):
        return await self.fetchone(
            "SELECT user_id, display_name, username FROM bot_creators "
            "ORDER BY is_primary DESC, added_at ASC LIMIT 1"
        )

    async def list_bot_creator_ids(self) -> list[int]:
        rows = await self.fetchall("SELECT user_id FROM bot_creators")
        return [int(row["user_id"]) for row in rows]

    # ---------- Helpers "config de guilde" utilisés partout ----------

    async def ensure_guild(self, guild_id: int):
        await self.execute(
            "INSERT OR IGNORE INTO guild_config (guild_id) VALUES (?)", (guild_id,)
        )
        # Aucun filtre automatique sur un nouveau serveur sans consentement admin.
        await self.execute(
            "INSERT OR IGNORE INTO automod_settings (guild_id) VALUES (?)",
            (guild_id,),
        )

    async def get_guild_config(self, guild_id: int):
        cached = self._guild_config_cache.get(guild_id)
        if cached is not None:
            return cached
        await self.ensure_guild(guild_id)
        row = await self.fetchone(
            "SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)
        )
        if row is not None:
            self._guild_config_cache[guild_id] = row
        return row

    async def set_guild_config(self, guild_id: int, field: str, value):
        await self.ensure_guild(guild_id)
        # Valeur d'AVANT, pour le journal des réglages (utils/config_journal.py) :
        # toutes les écritures — /setup, dashboard, commandes — passent ici.
        try:
            before_row = await self.get_guild_config(guild_id)
            before = before_row[field] if before_row is not None else None
        except (KeyError, IndexError, TypeError):
            before = None
        await self.execute(
            f"UPDATE guild_config SET {field} = ? WHERE guild_id = ?", (value, guild_id)
        )
        # Invalide le cache : la prochaine lecture ira chercher la ligne à jour.
        self._guild_config_cache.pop(guild_id, None)
        try:
            from utils import config_journal

            await config_journal.record(self, int(guild_id), field, before, value)
        except Exception:
            logging.getLogger("bot.database").warning("Journal des réglages indisponible pour %s", field, exc_info=True)
        # Poser une ressource (salon de bienvenue, autorôle...) active le module
        # correspondant s'il n'était pas encore configuré — même règle pour /setup, le
        # Dashboard et les commandes. Import paresseux : database ne dépend pas de cogs.
        try:
            from types import SimpleNamespace

            from cogs.setup_v2_core import GUILD_CONFIG_FIELD_MODULE, note_guild_config_change

            if field in GUILD_CONFIG_FIELD_MODULE:
                holder = getattr(self, "_sentrix_module_holder", None) or SimpleNamespace(
                    db=self, get_guild=lambda _id: None
                )
                self._sentrix_module_holder = holder
                await note_guild_config_change(holder, int(guild_id), field, value)
        except Exception:
            logging.getLogger("bot.database").warning(
                "Activation implicite du module liée à %s impossible", field, exc_info=True
            )

    def invalidate_guild_config(self, guild_id: int):
        """À appeler après toute modification de guild_config qui ne passe pas par
        set_guild_config (ex: /config-reset qui fait un DELETE direct)."""
        self._guild_config_cache.pop(guild_id, None)

    async def get_automod(self, guild_id: int):
        await self.ensure_guild(guild_id)
        return await self.fetchone(
            "SELECT * FROM automod_settings WHERE guild_id = ?", (guild_id,)
        )

    async def set_automod(self, guild_id: int, field: str, value: int):
        await self.ensure_guild(guild_id)
        value = 1 if int(value) else 0

        # Depuis V2026.09, "anti-liens" est strict par définition : activer le filtre
        # bloque tous les liens. L'ancien interrupteur antilink_strict reste accepté
        # pour compatibilité, mais les deux valeurs sont toujours synchronisées.
        if field in {"antilink", "antilink_strict"}:
            await self.execute(
                "UPDATE automod_settings SET antilink = ?, antilink_strict = ? WHERE guild_id = ?",
                (value, value, guild_id),
            )
        else:
            await self.execute(
                f"UPDATE automod_settings SET {field} = ? WHERE guild_id = ?",
                (value, guild_id),
            )

        # Le cog AutoMod installe ce hook à chaud : toute écriture, y compris Dashboard
        # ou IA naturelle, invalide le cache et resynchronise la règle AutoMod native.
        hook = getattr(self, "_sentrix_automod_change_hook", None)
        if callable(hook):
            try:
                await hook(int(guild_id), str(field), value)
            except Exception:
                logger.warning(
                    "Hook AutoMod après set_automod impossible guild=%s field=%s",
                    guild_id,
                    field,
                    exc_info=True,
                )

    # ---------- Historique AutoMod (audit + statistiques) ----------

    async def log_automod_action(self, guild_id: int, user_id: int | None, filter_name: str, action: str, reason: str):
        await self.execute(
            "INSERT INTO automod_logs (guild_id, user_id, filter_name, action, reason, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, filter_name, action, reason, now()),
        )

    async def automod_stats_since(self, guild_id: int, since_ts: int):
        """Nombre de déclenchements par filtre, pour /automod-status."""
        return await self.fetchall(
            "SELECT filter_name, COUNT(*) as c FROM automod_logs WHERE guild_id = ? AND timestamp >= ? "
            "GROUP BY filter_name ORDER BY c DESC",
            (guild_id, since_ts),
        )

    async def automod_history_for_user(self, guild_id: int, user_id: int, limit: int = 10):
        return await self.fetchall(
            "SELECT * FROM automod_logs WHERE guild_id = ? AND user_id = ? ORDER BY timestamp DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    async def automod_recent(self, guild_id: int, limit: int = 10):
        return await self.fetchall(
            "SELECT * FROM automod_logs WHERE guild_id = ? ORDER BY timestamp DESC LIMIT ?",
            (guild_id, limit),
        )

    async def automod_infraction_count_since(self, guild_id: int, user_id: int, since_ts: int) -> int:
        row = await self.fetchone(
            "SELECT COUNT(*) c FROM automod_logs WHERE guild_id = ? AND user_id = ? AND timestamp >= ?",
            (guild_id, user_id, since_ts),
        )
        return row["c"] if row else 0

    # ---------- Rôles exemptés d'AutoMod (staff qui ne doit jamais être filtré) ----------

    async def add_automod_exempt_role(self, guild_id: int, role_id: int):
        await self.execute(
            "INSERT OR IGNORE INTO automod_exempt_roles (guild_id, role_id) VALUES (?, ?)", (guild_id, role_id)
        )

    async def remove_automod_exempt_role(self, guild_id: int, role_id: int):
        await self.execute(
            "DELETE FROM automod_exempt_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id)
        )

    async def list_automod_exempt_roles(self, guild_id: int):
        return await self.fetchall("SELECT role_id FROM automod_exempt_roles WHERE guild_id = ?", (guild_id,))

    # ---------- Exceptions par protection AutoMod ----------

    async def get_security_filter_policy(self, guild_id: int, filter_name: str) -> dict[str, list[int]]:
        roles = await self.fetchall(
            "SELECT role_id FROM security_filter_bypass_roles "
            "WHERE guild_id = ? AND filter_name = ? ORDER BY role_id",
            (guild_id, filter_name),
        )
        members = await self.fetchall(
            "SELECT user_id FROM security_filter_bypass_members "
            "WHERE guild_id = ? AND filter_name = ? ORDER BY user_id",
            (guild_id, filter_name),
        )
        strict_channels = await self.fetchall(
            "SELECT channel_id FROM security_filter_strict_channels "
            "WHERE guild_id = ? AND filter_name = ? ORDER BY channel_id",
            (guild_id, filter_name),
        )
        return {
            "role_ids": [int(row["role_id"]) for row in roles],
            "member_ids": [int(row["user_id"]) for row in members],
            "strict_channel_ids": [int(row["channel_id"]) for row in strict_channels],
        }

    async def set_security_filter_policy(
        self,
        guild_id: int,
        filter_name: str,
        *,
        role_ids: list[int] | tuple[int, ...] = (),
        member_ids: list[int] | tuple[int, ...] | None = None,
        strict_channel_ids: list[int] | tuple[int, ...] = (),
    ) -> None:
        """Remplace atomiquement la politique d'un filtre.

        SQLite sérialise les écritures sur la connexion unique. Les suppressions puis
        insertions restent volontairement simples : les sélecteurs Discord/dashboard
        sont bornés à 25 valeurs chacun.
        """
        await self.execute(
            "DELETE FROM security_filter_bypass_roles WHERE guild_id = ? AND filter_name = ?",
            (guild_id, filter_name),
        )
        for role_id in dict.fromkeys(int(value) for value in role_ids):
            await self.execute(
                "INSERT OR IGNORE INTO security_filter_bypass_roles "
                "(guild_id,filter_name,role_id) VALUES (?,?,?)",
                (guild_id, filter_name, role_id),
            )

        # None = ancien appelant : conserver les bypass individuels existants.
        # [] = administrateur qui souhaite supprimer toutes ces exemptions.
        if member_ids is not None:
            await self.execute(
                "DELETE FROM security_filter_bypass_members WHERE guild_id = ? AND filter_name = ?",
                (guild_id, filter_name),
            )
            for user_id in dict.fromkeys(int(value) for value in member_ids):
                await self.execute(
                    "INSERT OR IGNORE INTO security_filter_bypass_members "
                    "(guild_id,filter_name,user_id) VALUES (?,?,?)",
                    (guild_id, filter_name, user_id),
                )

        await self.execute(
            "DELETE FROM security_filter_strict_channels WHERE guild_id = ? AND filter_name = ?",
            (guild_id, filter_name),
        )
        for channel_id in dict.fromkeys(int(value) for value in strict_channel_ids):
            await self.execute(
                "INSERT OR IGNORE INTO security_filter_strict_channels "
                "(guild_id,filter_name,channel_id) VALUES (?,?,?)",
                (guild_id, filter_name, channel_id),
            )

        # Tables V1 maintenues pour les vieux runtimes pendant un rolling deploy.
        if filter_name == "antispam":
            await self.execute("DELETE FROM antispam_exempt_roles WHERE guild_id = ?", (guild_id,))
            for role_id in dict.fromkeys(int(value) for value in role_ids):
                await self.execute(
                    "INSERT OR IGNORE INTO antispam_exempt_roles (guild_id,role_id) VALUES (?,?)",
                    (guild_id, role_id),
                )
            await self.execute("DELETE FROM antispam_protected_channels WHERE guild_id = ?", (guild_id,))
            for channel_id in dict.fromkeys(int(value) for value in strict_channel_ids):
                await self.execute(
                    "INSERT OR IGNORE INTO antispam_protected_channels (guild_id,channel_id) VALUES (?,?)",
                    (guild_id, channel_id),
                )
            await self.execute(
                "INSERT INTO antispam_policy (guild_id,scope_mode,updated_at) "
                "VALUES (?,'all',?) ON CONFLICT(guild_id) DO UPDATE SET "
                "scope_mode='all',updated_at=excluded.updated_at",
                (guild_id, now()),
            )

    # ---------- Gestionnaires du bot (membres autorisés à le configurer) ----------

    async def add_bot_manager(self, guild_id: int, user_id: int, added_by: int):
        await self.execute(
            "INSERT OR IGNORE INTO bot_managers (guild_id, user_id, added_by, added_at) VALUES (?, ?, ?, ?)",
            (guild_id, user_id, added_by, now()),
        )

    async def remove_bot_manager(self, guild_id: int, user_id: int):
        await self.execute(
            "DELETE FROM bot_managers WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        await self.execute(
            "DELETE FROM bot_manager_permissions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )

    async def is_bot_manager(self, guild_id: int, user_id: int) -> bool:
        row = await self.fetchone(
            "SELECT 1 FROM bot_managers WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        return row is not None

    async def list_bot_managers(self, guild_id: int):
        return await self.fetchall(
            "SELECT user_id FROM bot_managers WHERE guild_id = ?", (guild_id,)
        )

    # ---------- Permissions par catégorie des gestionnaires du bot (page 7 de /setup) ----------

    async def set_manager_categories(self, guild_id: int, user_id: int, categories: list[str], granted_by: int):
        """Remplace entièrement les catégories accordées à ce gestionnaire par la liste
        donnée. Un gestionnaire ne peut jamais s'accorder LUI-MÊME de nouvelles catégories :
        ce contrôle est fait côté cog (SetupView), pas ici — cette méthode se contente
        d'écrire ce qu'on lui donne."""
        await self.execute("DELETE FROM bot_manager_permissions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        for category in categories:
            await self.execute(
                "INSERT OR IGNORE INTO bot_manager_permissions (guild_id, user_id, category, granted_by, granted_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, user_id, category, granted_by, now()),
            )

    async def get_manager_categories(self, guild_id: int, user_id: int) -> list[str]:
        rows = await self.fetchall(
            "SELECT category FROM bot_manager_permissions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        return [r["category"] for r in rows]

    async def has_manager_permission(self, guild_id: int, user_id: int, category: str) -> bool:
        """True si ce gestionnaire a la catégorie demandée, OU la gestion complète, OU s'il
        n'a AUCUNE ligne de permission enregistrée (= géré à l'ancienne, avant la Phase 2 :
        on lui laisse un accès complet pour ne rien casser de ce qui existait avant)."""
        rows = await self.get_manager_categories(guild_id, user_id)
        if not rows:
            return True
        return "complete" in rows or category in rows

    # ---------- Sessions /setup (survie de l'assistant à un redémarrage du bot) ----------

    async def save_setup_session(self, message_id: int, guild_id: int, channel_id: int, author_id: int, page: int, choices_json: str):
        await self.execute(
            "INSERT INTO setup_sessions (message_id, guild_id, channel_id, author_id, page, choices_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(message_id) DO UPDATE SET page = excluded.page, choices_json = excluded.choices_json, updated_at = excluded.updated_at",
            (message_id, guild_id, channel_id, author_id, page, choices_json, now()),
        )

    async def get_setup_session(self, message_id: int):
        return await self.fetchone("SELECT * FROM setup_sessions WHERE message_id = ?", (message_id,))

    async def delete_setup_session(self, message_id: int):
        await self.execute("DELETE FROM setup_sessions WHERE message_id = ?", (message_id,))

    # ---------- Historique des modifications /setup ----------

    async def log_setup_history(self, guild_id: int, user_id: int, module: str, action: str,
                                 old_value: str = None, new_value: str = None):
        """Enregistre une entrée d'historique. Ne doit JAMAIS recevoir de secret (token,
        clé API) dans old_value/new_value — uniquement des IDs, noms de réglages ou
        libellés lisibles. Un échec ici ne doit jamais faire planter /setup."""
        try:
            await self.execute(
                "INSERT INTO setup_history (guild_id, user_id, module, action, old_value, new_value, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild_id, user_id, module, action, old_value, new_value, now()),
            )
        except Exception:
            pass

    async def list_setup_history(self, guild_id: int, limit: int = 15):
        return await self.fetchall(
            "SELECT * FROM setup_history WHERE guild_id = ? ORDER BY created_at DESC LIMIT ?",
            (guild_id, limit),
        )

    # ---------- Liste noire GLOBALE d'utilisation du bot (toutes commandes, tous serveurs) ----------
    # Différente de "blacklist_users" (utils/automod.py) qui ne bloque que le contenu sur UN serveur :
    # ici, un utilisateur blacklisté ne peut plus utiliser AUCUNE commande du bot, nulle part.

    async def blacklist_add(self, user_id: int, reason: str, by_id: int):
        await self.execute(
            "INSERT INTO command_blacklist (user_id, reason, blacklisted_by, blacklisted_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET reason = excluded.reason, blacklisted_by = excluded.blacklisted_by, blacklisted_at = excluded.blacklisted_at",
            (user_id, reason, by_id, now()),
        )

    async def blacklist_remove(self, user_id: int):
        await self.execute("DELETE FROM command_blacklist WHERE user_id = ?", (user_id,))

    async def blacklist_get(self, user_id: int):
        return await self.fetchone("SELECT * FROM command_blacklist WHERE user_id = ?", (user_id,))

    async def blacklist_list(self):
        return await self.fetchall("SELECT * FROM command_blacklist ORDER BY blacklisted_at DESC")

    # ---------- Réglages globaux du bot (footer, couleur, présence rotative...) ----------

    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = await self.fetchone("SELECT value FROM bot_settings WHERE key = ?", (key,))
        return row["value"] if row else default

    async def set_setting(self, key: str, value: str):
        await self.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # ---------- Alias de commandes (préfixe uniquement, par serveur) ----------

    async def add_alias(self, guild_id: int, alias: str, command_name: str):
        await self.execute(
            "INSERT INTO command_aliases (guild_id, alias, command_name) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, alias) DO UPDATE SET command_name = excluded.command_name",
            (guild_id, alias, command_name),
        )

    async def remove_alias(self, guild_id: int, alias: str):
        await self.execute("DELETE FROM command_aliases WHERE guild_id = ? AND alias = ?", (guild_id, alias))

    async def get_alias(self, guild_id: int, alias: str):
        return await self.fetchone(
            "SELECT command_name FROM command_aliases WHERE guild_id = ? AND alias = ?", (guild_id, alias)
        )

    async def list_aliases(self, guild_id: int):
        return await self.fetchall("SELECT alias, command_name FROM command_aliases WHERE guild_id = ?", (guild_id,))

    # ---------- Suivi des invitations ----------

    async def has_invite_join_history(self, guild_id: int, member_id: int) -> bool:
        """Historique observé : ne prétend pas connaître les arrivées avant SentriX."""
        return await self.fetchone(
            "SELECT 1 FROM member_invites WHERE guild_id=? AND member_id=? LIMIT 1",
            (guild_id, member_id),
        ) is not None

    async def record_invite_join(
        self, guild_id: int, member_id: int, inviter_id: int | None, invite_code: str | None,
        account_age_days: int | None = None, *, fake_flags: int | None = None,
        required_role_id: int = 0, role_confirmed: bool = False,
        pending_until: int = 0, quick_leave_seconds: int = 0,
        joined_at: int | None = None,
    ):
        # Un événement d'arrivée répété ne peut attribuer un crédit supplémentaire.
        async with self._invite_join_lock:
            existing = await self.fetchone(
                "SELECT id FROM member_invites WHERE guild_id=? AND member_id=? "
                "AND left_at IS NULL LIMIT 1",
                (guild_id, member_id),
            )
            if existing is not None:
                return
            await self.execute(
                "INSERT INTO member_invites "
                "(guild_id, member_id, inviter_id, invite_code, joined_at, account_age_days, "
                "fake_flags, required_role_id, role_confirmed, pending_until, quick_leave_seconds) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (guild_id, member_id, inviter_id, invite_code,
                 int(joined_at) if joined_at else now(), account_age_days,
                 fake_flags, required_role_id, int(bool(role_confirmed)), pending_until,
                 quick_leave_seconds),
            )

    async def record_invite_arrivee_rattrapee(
        self, guild_id: int, inviter_id: int, invite_code: str | None, *, parti: bool,
        joined_at: int | None = None,
    ) -> None:
        """Une arrivée que Discord a comptée mais que SentriX n'a pas vue passer.

        Le compteur du lien a monté pendant que le bot était hors ligne : l'arrivée est
        certaine, seul le membre est inconnu. La ligne est donc enregistrée sans
        member_id — jamais avec un identifiant inventé. ``parti`` est vrai quand le
        membre n'est plus là : la ligne compte alors dans « Reparties » et ne crédite rien.
        """
        instant = int(joined_at) if joined_at else now()
        await self.execute(
            "INSERT INTO member_invites "
            "(guild_id, member_id, inviter_id, invite_code, joined_at, left_at, "
            "account_age_days, fake_flags, required_role_id, role_confirmed, "
            "pending_until, quick_leave_seconds) "
            "VALUES (?,NULL,?,?,?,?,NULL,0,0,0,0,0)",
            (guild_id, inviter_id, invite_code, instant, instant if parti else None),
        )

    async def get_invite_code_counters(self, guild_id: int) -> dict[str, dict]:
        """Le dernier compteur connu de chaque lien, et la date où on l'a lu."""
        rows = await self.fetchall(
            "SELECT code,last_seen_uses,last_seen_at FROM invite_code_meta WHERE guild_id=?",
            (guild_id,),
        )
        return {
            str(r["code"]): {
                "uses": int(r["last_seen_uses"] or 0),
                "at": int(r["last_seen_at"] or 0),
            }
            for r in rows
        }

    async def save_invite_code_counters(self, guild_id: int, compteurs: dict[str, int]) -> None:
        """Écrit la référence. Le libellé éventuel du lien est conservé."""
        instant = now()
        for code, uses in compteurs.items():
            await self.execute(
                "INSERT INTO invite_code_meta(guild_id,code,label,last_seen_uses,last_seen_at) "
                "VALUES(?,?,COALESCE((SELECT label FROM invite_code_meta WHERE guild_id=? AND code=?),''),?,?) "
                "ON CONFLICT(guild_id,code) DO UPDATE SET "
                "last_seen_uses=excluded.last_seen_uses,last_seen_at=excluded.last_seen_at",
                (guild_id, str(code), guild_id, str(code), int(uses), instant),
            )

    async def membres_sans_arrivee_connue(self, guild_id: int, member_ids: list[int]) -> set[int]:
        """Parmi ces membres, ceux dont SentriX n'a aucune ligne d'arrivée."""
        connus: set[int] = set()
        for debut in range(0, len(member_ids), 400):
            lot = member_ids[debut:debut + 400]
            marques = ",".join("?" for _ in lot)
            rows = await self.fetchall(
                f"SELECT DISTINCT member_id FROM member_invites "
                f"WHERE guild_id=? AND member_id IN ({marques})",
                (guild_id, *lot),
            )
            connus.update(int(r["member_id"]) for r in rows if r["member_id"] is not None)
        return {int(m) for m in member_ids} - connus

    async def mark_invite_left(self, guild_id: int, member_id: int):
        await self.execute(
            "UPDATE member_invites SET left_at = ? WHERE guild_id = ? AND member_id = ? AND left_at IS NULL",
            (now(), guild_id, member_id),
        )

    async def mark_invite_role_confirmed(self, guild_id: int, member_id: int, role_id: int):
        """Un rôle obtenu confirme la dernière arrivée en attente, sans toucher au passé."""
        await self.execute(
            "UPDATE member_invites SET role_confirmed=1 WHERE id=("
            "SELECT id FROM member_invites WHERE guild_id=? AND member_id=? "
            "ORDER BY joined_at DESC,id DESC LIMIT 1) "
            "AND required_role_id=? AND left_at IS NULL",
            (guild_id, member_id, role_id),
        )

    async def get_invite_stats(self, guild_id: int, inviter_id: int):
        total = await self.fetchone(
            "SELECT COUNT(*) as c FROM member_invites WHERE guild_id = ? AND inviter_id = ?",
            (guild_id, inviter_id),
        )
        left = await self.fetchone(
            "SELECT COUNT(*) as c FROM member_invites WHERE guild_id = ? AND inviter_id = ? AND left_at IS NOT NULL",
            (guild_id, inviter_id),
        )
        total_n = total["c"] if total else 0
        left_n = left["c"] if left else 0
        return {"total": total_n, "left": left_n, "active": total_n - left_n}

    async def get_invite_detection_settings(self, guild_id: int) -> dict:
        """Règles propres au serveur : optionnelles, et figées pour les prochains joins."""
        row = await self.fetchone(
            "SELECT enabled,min_account_age_days,block_self_invite,require_avatar,"
            "block_rejoins,required_role_id,credit_delay_hours,quick_leave_seconds "
            "FROM invite_detection_settings WHERE guild_id=?",
            (guild_id,),
        )
        # 11/11/2026 : le seuil par défaut passe de 7 à 3 jours. À 7 jours, SentriX
        # marquait « fake » des comptes qu'InviteLogger comptait normalement, et
        # chaque faux positif retirait une invitation réellement faite à son auteur.
        # Trois jours, c'est le seuil historique de SentriX, et ce qu'un humain
        # appelle un compte jetable. Un serveur qui veut plus sévère le règle.
        defaults = {
            "enabled": True,
            "min_account_age_days": FAKE_INVITE_ACCOUNT_AGE_DAYS,
            "block_self_invite": True,
            "require_avatar": False,
            "block_rejoins": True,
            "required_role_id": 0,
            "credit_delay_hours": 0,
            "quick_leave_seconds": 3600,
        }
        if row is None:
            return defaults
        return {
            "enabled": bool(row["enabled"]),
            "min_account_age_days": min(
                30, max(1, int(row["min_account_age_days"] or FAKE_INVITE_ACCOUNT_AGE_DAYS))
            ),
            "block_self_invite": bool(row["block_self_invite"]),
            "require_avatar": bool(row["require_avatar"]),
            "block_rejoins": bool(row["block_rejoins"]),
            "required_role_id": max(0, int(row["required_role_id"] or 0)),
            "credit_delay_hours": min(168, max(0, int(row["credit_delay_hours"] or 0))),
            "quick_leave_seconds": min(86400, max(0, int(row["quick_leave_seconds"] or 0))),
        }

    async def set_invite_detection_enabled(self, guild_id: int, enabled: bool) -> None:
        await self.execute(
            "INSERT INTO invite_detection_settings(guild_id,enabled,min_account_age_days) "
            "VALUES(?,?,7) ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled",
            (guild_id, int(bool(enabled))),
        )

    async def set_invite_detection_rule(self, guild_id: int, key: str, value: int) -> None:
        """Colonnes autorisées explicitement : aucun fragment SQL fourni par un membre."""
        allowed = {
            "min_account_age_days": (1, 30),
            "block_self_invite": (0, 1),
            "require_avatar": (0, 1),
            "block_rejoins": (0, 1),
            "required_role_id": (0, 9223372036854775807),
            "credit_delay_hours": (0, 168),
            "quick_leave_seconds": (0, 86400),
        }
        if key not in allowed or not allowed[key][0] <= int(value) <= allowed[key][1]:
            raise ValueError("Règle ou valeur anti-fake invalide")
        await self.execute(
            "INSERT INTO invite_detection_settings(guild_id) VALUES(?) "
            "ON CONFLICT(guild_id) DO NOTHING",
            (guild_id,),
        )
        await self.execute(
            f"UPDATE invite_detection_settings SET {key}=? WHERE guild_id=?",
            (int(value), guild_id),
        )

    @staticmethod
    def _invite_row_assessment(row, *, seuil_age: int, timestamp: int) -> dict:
        """Évalue une arrivée sans confondre soupçon d'alt, retour et départ.

        Comme InviteLogger, l'âge pris en compte est celui du compte AU MOMENT de
        l'arrivée — il est enregistré avec la ligne et ne bouge plus. Le seuil, lui,
        est celui du serveur aujourd'hui : corriger le seuil corrige l'historique.
        Le manque d'avatar et un retour ne prouvent pas un faux compte.
        """
        left_at = row["left_at"]
        age = row["account_age_days"]
        flags = row["fake_flags"]
        reasons: list[str] = []
        rejoined = False
        role_pending = False

        # 11/11/2026 : l'âge est réévalué ICI, sur l'âge enregistré à l'arrivée,
        # au lieu de croire le bit figé dans fake_flags. Ce bit avait été posé avec
        # un seuil de 7 jours que personne n'avait choisi : un serveur qui corrige
        # son seuil restait accusé par son propre historique. L'âge enregistré, lui,
        # ne change pas — seule la règle qu'on lui applique change.
        if age is not None and 0 <= int(age) < seuil_age:
            reasons.append(f"Compte de moins de {seuil_age} jour(s) à l'arrivée")
        if flags is not None:
            flags = int(flags)
            if flags & 2:
                reasons.append("Auto-invitation")
            # Bit 4 (avatar par défaut) est informatif : jamais une preuve de fake.
            # Bit 8 (retour) ne crédite pas de NOUVELLE invitation, sans accuser
            # le membre d'utiliser un faux compte.
            rejoined = bool(flags & 8)
            role_pending = bool(
                int(row["required_role_id"] or 0)
                and not int(row["role_confirmed"] or 0)
            )

        # Un départ, même rapide, relève de « Reparties », jamais de « Fakes ».
        # Une vérification par rôle non terminée relève de l'attente, pas du fake.
        pending_until = int(row["pending_until"] or 0)
        pending = (
            left_at is None
            and not reasons
            and not rejoined
            and (role_pending or pending_until > timestamp)
        )
        # Compteurs exclusifs : une invitation déjà partie relève uniquement de
        # « Reparties », même si elle était suspecte à son arrivée. Sinon le
        # même membre apparaît à la fois dans Reparties et Fakes.
        # 11/11/2026 : « rejoined » servait de filtre à « real » mais n'était compté
        # nulle part. Un membre revenu disparaissait donc du détail : total ≠ réelles
        # + reparties + fakes + attente, et la fiche /invites ne tombait jamais juste.
        # Les cinq compteurs sont désormais exclusifs ET exhaustifs.
        return {
            "reasons": reasons,
            "fake": left_at is None and bool(reasons),
            "pending": pending,
            "left": left_at is not None,
            "rejoined": left_at is None and not reasons and not pending and rejoined,
            "real": left_at is None and not reasons and not pending and not rejoined,
        }

    async def get_invite_breakdown(self, guild_id: int, inviter_id: int) -> dict:
        settings = await self.get_invite_detection_settings(guild_id)
        # Le seuil appliqué est celui du serveur AUJOURD'HUI (3 jours par défaut),
        # pas celui qui traînait dans les flags d'une arrivée d'il y a six mois.
        seuil_age = int(settings.get("min_account_age_days") or FAKE_INVITE_ACCOUNT_AGE_DAYS)
        rows = await self.fetchall(
            "SELECT id,member_id,joined_at,left_at,account_age_days,fake_flags,"
            "required_role_id,role_confirmed,pending_until,quick_leave_seconds "
            "FROM member_invites WHERE guild_id=? AND inviter_id=? "
            "ORDER BY joined_at DESC,id DESC",
            (guild_id, inviter_id),
        )
        unique_members: set[int] = set()
        total = left = fake = real = pending = rejoined = 0
        instant = now()
        for row in rows:
            member_id = row["member_id"]
            unique_id = int(member_id) if member_id is not None else -int(row["id"])
            if unique_id in unique_members:
                continue
            unique_members.add(unique_id)
            detail = self._invite_row_assessment(row, seuil_age=seuil_age, timestamp=instant)
            total += 1
            left += int(detail["left"])
            fake += int(detail["fake"])
            pending += int(detail["pending"])
            rejoined += int(detail["rejoined"])
            real += int(detail["real"])
        bonus_row = await self.fetchone(
            "SELECT COALESCE(SUM(amount),0) as s FROM invite_bonuses WHERE guild_id=? AND user_id=?",
            (guild_id, inviter_id),
        )
        bonus = int(bonus_row["s"]) if bonus_row else 0
        # Le calcul d'InviteLogger : les arrivées, moins les reparties, moins les
        # suspectes, plus le bonus du staff. Les arrivées en attente d'un délai ou
        # d'un rôle demandé par le serveur ne comptent pas encore.
        return {
            "total": total, "left": left, "fake": fake, "real": real,
            "pending": pending, "rejoined": rejoined, "bonus": bonus,
            "credited": total - left - fake - pending + bonus,
        }

    async def get_invite_member_assessment(self, guild_id: int, member_id: int) -> dict | None:
        row = await self.fetchone(
            "SELECT * FROM member_invites WHERE guild_id=? AND member_id=? "
            "ORDER BY joined_at DESC,id DESC LIMIT 1",
            (guild_id, member_id),
        )
        if row is None:
            return None
        settings = await self.get_invite_detection_settings(guild_id)
        seuil_age = int(settings.get("min_account_age_days") or FAKE_INVITE_ACCOUNT_AGE_DAYS)
        data = self._invite_row_assessment(row, seuil_age=seuil_age, timestamp=now())
        return {
            **data,
            "inviter_id": row["inviter_id"],
            "joined_at": row["joined_at"],
            "pending_until": row["pending_until"],
        }

    async def grant_invite_bonus(self, guild_id: int, user_id: int, amount: int, granted_by: int, reason: str = ""):
        """Ajustement manuel — TOUJOURS une action explicite du staff, jamais générée
        automatiquement par le bot. `amount` peut être négatif (retirer un bonus déjà
        accordé), ce qui reste traçable via la ligne elle-même plutôt qu'en supprimant
        l'historique."""
        await self.execute(
            "INSERT INTO invite_bonuses (guild_id, user_id, amount, reason, granted_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, amount, reason, granted_by, now()),
        )

    async def get_invite_bonus_history(self, guild_id: int, user_id: int, limit: int = 10):
        return await self.fetchall(
            "SELECT * FROM invite_bonuses WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    async def get_invite_leaderboard_credited(self, guild_id: int, limit: int = 10):
        """Classement basé sur les invitations CRÉDITÉES, pas sur le total brut :
        un membre qui amène des comptes qui repartent aussitôt ne doit pas remonter
        artificiellement. Ce que « crédité » recouvre est décidé par
        get_invite_breakdown, et suit donc le réglage du serveur."""
        rows = await self.fetchall(
            "SELECT DISTINCT inviter_id FROM member_invites WHERE guild_id = ? AND inviter_id IS NOT NULL "
            "UNION SELECT DISTINCT user_id FROM invite_bonuses WHERE guild_id = ?",
            (guild_id, guild_id),
        )
        breakdown = []
        for r in rows:
            inviter_id = r["inviter_id"]
            b = await self.get_invite_breakdown(guild_id, inviter_id)
            if b["credited"] > 0 or b["total"] > 0:
                breakdown.append((inviter_id, b))
        breakdown.sort(key=lambda item: item[1]["credited"], reverse=True)
        return breakdown[:limit]

    async def get_invite_leaderboard(self, guild_id: int, limit: int = 10):
        return await self.fetchall(
            "SELECT inviter_id, COUNT(*) as total, "
            "SUM(CASE WHEN left_at IS NULL THEN 1 ELSE 0 END) as active "
            "FROM member_invites WHERE guild_id = ? AND inviter_id IS NOT NULL "
            "GROUP BY inviter_id ORDER BY active DESC LIMIT ?",
            (guild_id, limit),
        )

    async def get_invited_by(self, guild_id: int, member_id: int):
        return await self.fetchone(
            "SELECT * FROM member_invites WHERE guild_id = ? AND member_id = ? ORDER BY joined_at DESC LIMIT 1",
            (guild_id, member_id),
        )

    # ---------- Modération : journal unifié des sanctions (fiches, Phase 3) ----------

    async def record_sanction(
        self, guild_id: int, user_id: int, moderator_id: int, action: str, reason: str, duration_seconds: int | None = None
    ) -> int:
        """Enregistre une sanction RÉELLEMENT exécutée par le bot et lui attribue un
        numéro de dossier séquentiel PROPRE À CE SERVEUR (jamais partagé entre serveurs).
        Protégé par un verrou pour qu'un double-clic ou deux modérateurs simultanés ne
        puissent jamais recevoir le même numéro. Retourne le numéro de dossier attribué."""
        async with self._sanctions_lock:
            row = await self.fetchone("SELECT COALESCE(MAX(case_number), 0) as m FROM sanctions WHERE guild_id = ?", (guild_id,))
            case_number = (row["m"] if row else 0) + 1
            await self.execute(
                "INSERT INTO sanctions (guild_id, case_number, user_id, moderator_id, action, reason, duration_seconds, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (guild_id, case_number, user_id, moderator_id, action, reason, duration_seconds, now()),
            )
            return case_number

    async def get_sanction_by_case(self, guild_id: int, case_number: int):
        return await self.fetchone(
            "SELECT * FROM sanctions WHERE guild_id = ? AND case_number = ?", (guild_id, case_number)
        )

    async def get_sanction_history(self, guild_id: int, user_id: int, limit: int = 10):
        return await self.fetchall(
            "SELECT * FROM sanctions WHERE guild_id = ? AND user_id = ? ORDER BY case_number DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    async def get_sanction_count(self, guild_id: int, user_id: int) -> int:
        row = await self.fetchone("SELECT COUNT(*) as c FROM sanctions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return row["c"] if row else 0

    async def update_sanction_reason(
        self,
        guild_id: int,
        case_number: int,
        editor_id: int,
        new_reason: str,
    ):
        """Modifie la raison d'un dossier sans perdre l'ancienne valeur.

        Une connexion SQLite dédiée rend l'INSERT d'audit + l'UPDATE atomiques sans
        ouvrir de transaction sur la connexion partagée du bot (qui sert en parallèle
        aux tickets, logs, économie, etc.).
        """
        reason = str(new_reason or "").strip()
        if not reason:
            raise ValueError("La raison ne peut pas être vide.")
        if len(reason) > 500:
            raise ValueError("La raison ne peut pas dépasser 500 caractères.")

        async with self._sanctions_lock:
            async with self._isolated_connection() as conn:
                conn.row_factory = aiosqlite.Row
                await conn.execute("PRAGMA foreign_keys=ON;")
                await conn.execute("BEGIN IMMEDIATE")
                try:
                    cursor = await conn.execute(
                        "SELECT * FROM sanctions WHERE guild_id = ? AND case_number = ?",
                        (int(guild_id), int(case_number)),
                    )
                    row = await cursor.fetchone()
                    if row is None:
                        await conn.rollback()
                        return None

                    old_reason = str(row["reason"] or "")
                    if old_reason == reason:
                        await conn.rollback()
                        return row

                    await conn.execute(
                        "INSERT INTO sanction_reason_edits_v1 "
                        "(guild_id,sanction_id,case_number,user_id,editor_id,old_reason,new_reason,created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (
                            int(guild_id),
                            int(row["id"]),
                            int(row["case_number"]),
                            int(row["user_id"]),
                            int(editor_id),
                            old_reason,
                            reason,
                            now(),
                        ),
                    )
                    await conn.execute(
                        "UPDATE sanctions SET reason = ? WHERE id = ? AND guild_id = ?",
                        (reason, int(row["id"]), int(guild_id)),
                    )
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise

        return await self.get_sanction_by_case(guild_id, case_number)

    async def get_sanction_reason_edits(self, guild_id: int, case_number: int, limit: int = 10):
        return await self.fetchall(
            "SELECT * FROM sanction_reason_edits_v1 "
            "WHERE guild_id = ? AND case_number = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(guild_id), int(case_number), max(1, min(int(limit), 50))),
        )

    # ---------- Économie ----------

    async def ensure_economy(self, guild_id: int, user_id: int):
        await self.execute(
            "INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)",
            (guild_id, user_id),
        )

    async def get_balance(self, guild_id: int, user_id: int):
        await self.ensure_economy(guild_id, user_id)
        return await self.fetchone(
            "SELECT * FROM economy WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )

    async def add_balance(self, guild_id: int, user_id: int, amount: int):
        await self.ensure_economy(guild_id, user_id)
        await self.execute(
            "UPDATE economy SET cash = cash + ? WHERE guild_id = ? AND user_id = ?",
            (amount, guild_id, user_id),
        )

    async def log_transaction(self, guild_id: int, sender_id: int | None, receiver_id: int, transaction_type: str, amount: int, reason: str = ""):
        await self.execute(
            "INSERT INTO economy_transactions (guild_id, sender_id, receiver_id, transaction_type, amount, created_at, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (guild_id, sender_id, receiver_id, transaction_type, amount, now(), reason),
        )

    async def purchase_shop_item(self, guild_id: int, user_id: int, item_id: int):
        """Débite un article de manière atomique.

        Retourne (statut, article), où statut vaut ``ok``, ``not_found`` ou
        ``insufficient_funds`` ou ``already_owned``. Le verrou partagé avec /pay
        empêche deux achats lancés en même temps de dépenser deux fois le même
        portefeuille ou de facturer deux fois le même rôle.
        """
        async with self._economy_lock:
            item = await self.fetchone(
                "SELECT * FROM shop_items WHERE guild_id = ? AND id = ?",
                (guild_id, item_id),
            )
            if not item:
                return "not_found", None
            price = int(item["price"] or 0)
            if price <= 0:
                return "not_found", None
            # 25/11/2026 : stock et promotion (venaient de +shopstock/+shoppromo,
            # jamais chargés en production depuis août), réglés dans /setup → Économie.
            regle = await self.regle_boutique(guild_id, item_id)
            if regle is not None:
                if regle["prix_promo"]:
                    item = dict(item)
                    item["price"] = price = min(price, regle["prix_promo"])
            role_id = item["role_id"]
            if role_id:
                reservation = await self._conn.execute(
                    "INSERT OR IGNORE INTO shop_role_purchases "
                    "(guild_id, user_id, role_id, item_id, price_paid, purchased_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (guild_id, user_id, role_id, item_id, price, now()),
                )
                if reservation.rowcount < 1:
                    return "already_owned", item
            # Rupture vérifiée APRÈS « déjà acheté » : un rôle payé se restaure
            # même stock épuisé (revue Codex, PR #728).
            if regle is not None and regle["stock"] == 0:
                if role_id:
                    await self._conn.execute(
                        "DELETE FROM shop_role_purchases WHERE guild_id = ? AND user_id = ? AND role_id = ?",
                        (guild_id, user_id, role_id),
                    )
                    await self._conn.commit()
                return "out_of_stock", item
            await self._conn.execute(
                "INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)",
                (guild_id, user_id),
            )
            balance = await self.fetchone(
                "SELECT cash FROM economy WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            if not balance or balance["cash"] < price:
                if role_id:
                    await self._conn.execute(
                        "DELETE FROM shop_role_purchases WHERE guild_id = ? AND user_id = ? AND role_id = ?",
                        (guild_id, user_id, role_id),
                    )
                await self._conn.commit()
                return "insufficient_funds", item
            await self._conn.execute(
                "UPDATE economy SET cash = cash - ? WHERE guild_id = ? AND user_id = ?",
                (price, guild_id, user_id),
            )
            await self._conn.execute(
                "INSERT INTO economy_transactions "
                "(guild_id, sender_id, receiver_id, transaction_type, amount, created_at, reason) "
                "VALUES (?, ?, NULL, 'buy', ?, ?, ?)",
                (guild_id, user_id, price, now(), f"Achat : {item['name']}"),
            )
            if regle is not None and regle["stock"] > 0:
                await self._conn.execute(
                    "UPDATE v17_shop_rules SET stock = stock - 1, updated_at = ? "
                    "WHERE guild_id = ? AND item_id = ? AND stock > 0",
                    (now(), guild_id, item_id),
                )
            await self._conn.commit()
            return "ok", item

    SCHEMA_REGLES_BOUTIQUE = (
        "CREATE TABLE IF NOT EXISTS v17_shop_rules (guild_id INTEGER NOT NULL, item_id INTEGER NOT NULL, "
        "stock INTEGER NOT NULL DEFAULT -1, sale_price INTEGER, sale_ends_at INTEGER, "
        "available_from INTEGER, available_until INTEGER, updated_at INTEGER, PRIMARY KEY (guild_id, item_id))"
    )

    async def regle_boutique(self, guild_id: int, item_id: int) -> dict | None:
        """Stock (-1 = illimité) et prix promo en cours d'un article, ou None."""
        try:
            row = await self.fetchone(
                "SELECT stock, sale_price, sale_ends_at FROM v17_shop_rules WHERE guild_id = ? AND item_id = ?",
                (guild_id, item_id),
            )
        except Exception:  # table absente : aucune règle
            return None
        if not row:
            return None
        promo = int(row["sale_price"] or 0)
        fin = int(row["sale_ends_at"] or 0)
        if promo and fin and fin < now():
            promo = 0
        return {"stock": int(row["stock"] if row["stock"] is not None else -1), "prix_promo": promo, "fin_promo": fin}

    async def regler_boutique(self, guild_id: int, item_id: int, *, stock: int | None = None,
                              prix_promo: int | None = None, fin_promo: int | None = None) -> None:
        await self.execute(self.SCHEMA_REGLES_BOUTIQUE)
        await self.execute(
            "INSERT OR IGNORE INTO v17_shop_rules (guild_id, item_id, stock, updated_at) VALUES (?, ?, -1, ?)",
            (guild_id, item_id, now()),
        )
        if stock is not None:
            await self.execute(
                "UPDATE v17_shop_rules SET stock = ?, updated_at = ? WHERE guild_id = ? AND item_id = ?",
                (int(stock), now(), guild_id, item_id),
            )
        if prix_promo is not None:
            await self.execute(
                "UPDATE v17_shop_rules SET sale_price = ?, sale_ends_at = ?, updated_at = ? WHERE guild_id = ? AND item_id = ?",
                (int(prix_promo) or None, int(fin_promo or 0) or None, now(), guild_id, item_id),
            )

    async def refund_shop_item(self, guild_id: int, user_id: int, item, reason: str):
        """Rembourse un achat si Discord refuse ensuite l'attribution du rôle."""
        price = int(item["price"] or 0)
        if price <= 0:
            return
        async with self._economy_lock:
            await self._conn.execute(
                "INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)",
                (guild_id, user_id),
            )
            await self._conn.execute(
                "UPDATE economy SET cash = cash + ? WHERE guild_id = ? AND user_id = ?",
                (price, guild_id, user_id),
            )
            await self._conn.execute(
                "INSERT INTO economy_transactions "
                "(guild_id, sender_id, receiver_id, transaction_type, amount, created_at, reason) "
                "VALUES (?, NULL, ?, 'shop_refund', ?, ?, ?)",
                (guild_id, user_id, price, now(), reason),
            )
            if item["role_id"]:
                await self._conn.execute(
                    "DELETE FROM shop_role_purchases WHERE guild_id = ? AND user_id = ? AND role_id = ?",
                    (guild_id, user_id, item["role_id"]),
                )
            # Revue Codex (PR #728) : rien n'a été livré, l'exemplaire revient en stock
            # (un stock illimité, -1, n'est pas touché).
            if await self.regle_boutique(guild_id, int(item["id"])) is not None:
                await self._conn.execute(
                    "UPDATE v17_shop_rules SET stock = stock + 1, updated_at = ? "
                    "WHERE guild_id = ? AND item_id = ? AND stock >= 0",
                    (now(), guild_id, int(item["id"])),
                )
            await self._conn.commit()

    async def get_transactions(self, guild_id: int, user_id: int, limit: int = 15):
        return await self.fetchall(
            "SELECT * FROM economy_transactions WHERE guild_id = ? AND (sender_id = ? OR receiver_id = ?) "
            "ORDER BY created_at DESC LIMIT ?",
            (guild_id, user_id, user_id, limit),
        )

    async def pay_member(self, guild_id: int, sender_id: int, receiver_id: int, amount: int, reason: str = "") -> bool:
        """Transfert atomique (protégé par _economy_lock) : vérifie le solde ET débite/
        crédite/historise sans qu'un autre appel concurrent ne puisse s'intercaler entre
        la vérification et l'écriture (double dépense impossible)."""
        if amount <= 0 or sender_id == receiver_id:
            return False
        async with self._economy_lock:
            await self.ensure_economy(guild_id, sender_id)
            await self.ensure_economy(guild_id, receiver_id)
            row = await self.fetchone("SELECT cash FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, sender_id))
            if not row or row["cash"] < amount:
                return False
            await self._conn.execute("UPDATE economy SET cash = cash - ? WHERE guild_id = ? AND user_id = ?", (amount, guild_id, sender_id))
            await self._conn.execute("UPDATE economy SET cash = cash + ? WHERE guild_id = ? AND user_id = ?", (amount, guild_id, receiver_id))
            await self._conn.execute(
                "INSERT INTO economy_transactions (guild_id, sender_id, receiver_id, transaction_type, amount, created_at, reason) "
                "VALUES (?, ?, ?, 'pay', ?, ?, ?)",
                (guild_id, sender_id, receiver_id, amount, now(), reason),
            )
            await self._conn.commit()
            return True

    async def claim_timed_reward(self, guild_id: int, user_id: int, field: str, amount: int, cooldown: int, transaction_type: str) -> tuple[bool, int]:
        """Réclame une récompense périodique (daily/weekly/work) de façon atomique :
        vérifie le cooldown ET l'écrit dans le même verrou, pour qu'un double-clic ou un
        double appel de commande ne permette jamais de réclamer deux fois. Retourne
        (True, 0) si la récompense a été accordée, ou (False, secondes_restantes) sinon."""
        assert field in ("last_daily", "last_weekly", "last_work"), "champ de cooldown non autorisé"
        async with self._economy_lock:
            await self.ensure_economy(guild_id, user_id)
            row = await self.fetchone(f"SELECT {field} FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            last = row[field] if row else 0
            remaining = cooldown - (now() - last) if last else 0
            if remaining > 0:
                return False, remaining
            await self._conn.execute(
                f"UPDATE economy SET cash = cash + ?, {field} = ? WHERE guild_id = ? AND user_id = ?",
                (amount, now(), guild_id, user_id),
            )
            await self._conn.execute(
                "INSERT INTO economy_transactions (guild_id, sender_id, receiver_id, transaction_type, amount, created_at, reason) "
                "VALUES (?, NULL, ?, ?, ?, ?, '')",
                (guild_id, user_id, transaction_type, amount, now()),
            )
            await self._conn.commit()
            return True, 0

    async def gamble(self, guild_id: int, user_id: int, amount: int, won: bool) -> bool:
        """Mise atomique (protégée par _economy_lock, même verrou que pay_member/
        claim_timed_reward) : vérifie le solde ET débite/crédite dans la même
        section critique. Avant ce correctif, /gamble lisait le solde puis écrivait
        séparément, sans verrou : deux mises concurrentes passaient toutes les deux
        la vérification avant qu'aucune n'ait écrit, ce qui pouvait rendre le solde
        négatif (vérifié par exécution — voir tests/test_economy_race_conditions.py).
        Retourne False si le solde est insuffisant (rien n'est appliqué)."""
        if amount <= 0:
            return False
        async with self._economy_lock:
            await self.ensure_economy(guild_id, user_id)
            row = await self.fetchone("SELECT cash FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            if not row or row["cash"] < amount:
                return False
            delta = amount if won else -amount
            await self._conn.execute(
                "UPDATE economy SET cash = cash + ? WHERE guild_id = ? AND user_id = ?",
                (delta, guild_id, user_id),
            )
            await self._conn.commit()
            return True

    async def attempt_rob(
        self,
        guild_id: int,
        thief_id: int,
        victim_id: int,
        *,
        min_target_cash: int = 50,
        success_chance: float = 0.4,
        max_steal: int = 300,
        penalty_range: tuple[int, int] = (20, 100),
        cooldown: int = 3600,
    ) -> dict:
        """Tentative de vol atomique, cooldown compris.

        Le cooldown vit dans SQLite (economy.last_rob), donc un redéploiement ne
        permet plus de contourner l’attente. Une amende est toujours bornée au cash
        disponible : aucun échec de vol ne peut rendre un portefeuille négatif.
        """
        if thief_id == victim_id:
            return {"outcome": "invalid"}

        async with self._economy_lock:
            await self.ensure_economy(guild_id, victim_id)
            await self.ensure_economy(guild_id, thief_id)

            thief = await self.fetchone(
                "SELECT cash, last_rob FROM economy WHERE guild_id = ? AND user_id = ?",
                (guild_id, thief_id),
            )
            victim = await self.fetchone(
                "SELECT cash FROM economy WHERE guild_id = ? AND user_id = ?",
                (guild_id, victim_id),
            )
            thief_cash = int(thief["cash"] if thief else 0)
            victim_cash = int(victim["cash"] if victim else 0)
            last_rob = int(thief["last_rob"] if thief else 0)
            now_ts = now()

            remaining = cooldown - (now_ts - last_rob) if last_rob else 0
            if remaining > 0:
                return {"outcome": "cooldown", "remaining": remaining}

            if victim_cash < min_target_cash:
                return {"outcome": "too_poor"}

            await self._conn.execute(
                "UPDATE economy SET last_rob = ? WHERE guild_id = ? AND user_id = ?",
                (now_ts, guild_id, thief_id),
            )

            if random.random() < success_chance:
                amount = random.randint(1, min(victim_cash, max_steal))
                debit = await self._conn.execute(
                    "UPDATE economy SET cash = cash - ? "
                    "WHERE guild_id = ? AND user_id = ? AND cash >= ?",
                    (amount, guild_id, victim_id, amount),
                )
                if getattr(debit, "rowcount", 0) != 1:
                    await self._conn.rollback()
                    return {"outcome": "retry"}
                await self._conn.execute(
                    "UPDATE economy SET cash = cash + ? WHERE guild_id = ? AND user_id = ?",
                    (amount, guild_id, thief_id),
                )
                await self._conn.commit()
                return {"outcome": "success", "amount": amount}

            requested_penalty = random.randint(*penalty_range)
            penalty = max(0, min(thief_cash, requested_penalty))
            if penalty > 0:
                await self._conn.execute(
                    "UPDATE economy SET cash = cash - ? "
                    "WHERE guild_id = ? AND user_id = ? AND cash >= ?",
                    (penalty, guild_id, thief_id, penalty),
                )
            await self._conn.commit()
            return {"outcome": "caught", "penalty": penalty}
    async def move_cash_bank(self, guild_id: int, user_id: int, requested: str, *, direction: str) -> int | None:
        """Dépôt/retrait atomique entre cash et banque (protégé par _economy_lock).
        `requested` est la chaîne brute tapée par l'utilisateur ('150', 'all',
        'tout'...), résolue ICI contre le solde LU SOUS LE VERROU — pas avant —
        pour qu'un dépôt/retrait concurrent ne puisse jamais faire de 'all' un
        montant obsolète qui dépasserait le solde réel. `direction` vaut
        "deposit" (cash -> bank) ou "withdraw" (bank -> cash). Avant ce correctif,
        deux dépôts 'all' concurrents pouvaient dupliquer de l'argent (cash devenu
        négatif, banque créditée deux fois du même montant) — vérifié par
        exécution. Retourne le montant réellement déplacé, ou None si la demande
        est invalide ou insuffisante."""
        assert direction in ("deposit", "withdraw")
        source_field = "cash" if direction == "deposit" else "bank"
        async with self._economy_lock:
            await self.ensure_economy(guild_id, user_id)
            row = await self.fetchone(
                f"SELECT {source_field} FROM economy WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
            )
            available = row[source_field] if row else 0
            amount = _parse_bank_amount(requested, available)
            if amount is None or amount <= 0 or amount > available:
                return None
            if direction == "deposit":
                await self._conn.execute(
                    "UPDATE economy SET cash = cash - ?, bank = bank + ? WHERE guild_id = ? AND user_id = ?",
                    (amount, amount, guild_id, user_id),
                )
            else:
                await self._conn.execute(
                    "UPDATE economy SET cash = cash + ?, bank = bank - ? WHERE guild_id = ? AND user_id = ?",
                    (amount, amount, guild_id, user_id),
                )
            await self._conn.commit()
            return amount

    # ---------- Niveaux ----------

    async def ensure_level(self, guild_id: int, user_id: int):
        await self.execute(
            "INSERT OR IGNORE INTO levels (guild_id, user_id) VALUES (?, ?)",
            (guild_id, user_id),
        )

    async def get_level(self, guild_id: int, user_id: int):
        await self.ensure_level(guild_id, user_id)
        return await self.fetchone(
            "SELECT * FROM levels WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )

    # ---------- Réglages de /stats, /level et +statsconfig ----------

    #: Fonction (symbole -> symbole affichable) posée par cogs/setup_v2_core : un
    #: emoji personnalisé supprimé du serveur s'afficherait en texte brut partout.
    display_symbol = None

    async def get_stats_settings(self, guild_id: int) -> dict:
        """Fusionne les réglages enregistrés en base avec DEFAULT_STATS_SETTINGS, pour
        que toute clé absente (serveur pas encore configuré, ou nouveau réglage ajouté
        après coup) garde une valeur sûre plutôt que de faire planter l'affichage."""
        merged = await self._stats_settings_saved(guild_id)
        resolver = self.display_symbol
        if resolver is not None and merged.get("economy_emoji"):
            try:
                merged["economy_emoji"] = resolver(str(merged["economy_emoji"]))
            except Exception:
                pass
        return merged

    async def _stats_settings_saved(self, guild_id: int) -> dict:
        """Réglages tels qu'enregistrés (sans adaptation d'affichage)."""
        conf = await self.get_guild_config(guild_id)
        raw = conf["stats_settings_json"] if conf and conf["stats_settings_json"] else "{}"
        try:
            saved = json.loads(raw)
        except (ValueError, TypeError):
            saved = {}
        merged = dict(DEFAULT_STATS_SETTINGS)
        merged.update(saved)
        return merged

    async def set_stats_settings(self, guild_id: int, updates: dict) -> dict:
        """Fusionne `updates` avec les réglages actuels puis enregistre le tout en une
        fois (un seul blob JSON, voir DEFAULT_STATS_SETTINGS)."""
        current = await self._stats_settings_saved(guild_id)
        current.update(updates)
        await self.set_guild_config(guild_id, "stats_settings_json", json.dumps(current))
        return current

    async def reset_stats_settings(self, guild_id: int):
        await self.set_guild_config(guild_id, "stats_settings_json", "{}")

    # ---------- Réglages de +designsetup (Phase 1 de la refonte visuelle) ----------

    async def get_design_settings(self, guild_id: int) -> dict:
        """Même principe que get_stats_settings() : fusionne avec DEFAULT_DESIGN_SETTINGS
        pour qu'un serveur pas encore configuré (ou un nouveau réglage ajouté après coup)
        garde toujours une valeur sûre."""
        conf = await self.get_guild_config(guild_id)
        raw = conf["design_settings_json"] if conf and conf["design_settings_json"] else "{}"
        try:
            saved = json.loads(raw)
        except (ValueError, TypeError):
            saved = {}
        merged = dict(DEFAULT_DESIGN_SETTINGS)
        merged.update(saved)
        return merged

    async def set_design_settings(self, guild_id: int, updates: dict) -> dict:
        current = await self.get_design_settings(guild_id)
        current.update(updates)
        await self.set_guild_config(guild_id, "design_settings_json", json.dumps(current))
        return current

    async def reset_design_settings(self, guild_id: int):
        await self.set_guild_config(guild_id, "design_settings_json", "{}")

    # ---------- Réputation (table profiles) ----------

    async def get_reputation(self, guild_id: int, user_id: int) -> int:
        row = await self.fetchone(
            "SELECT reputation FROM profiles WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        return row["reputation"] if row else 0

    async def ensure_profile(self, guild_id: int, user_id: int):
        await self.execute("INSERT OR IGNORE INTO profiles (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))

    async def give_reputation(self, guild_id: int, giver_id: int, receiver_id: int, cooldown: int, reason: str = "") -> tuple[bool, int]:
        """Donne 1 point de réputation, protégé par _economy_lock (même verrou que
        l'économie : même besoin d'atomicité vérification-cooldown + écriture)."""
        async with self._economy_lock:
            await self.ensure_profile(guild_id, giver_id)
            await self.ensure_profile(guild_id, receiver_id)
            row = await self.fetchone("SELECT last_rep FROM profiles WHERE guild_id = ? AND user_id = ?", (guild_id, giver_id))
            last = row["last_rep"] if row else 0
            remaining = cooldown - (now() - last) if last else 0
            if remaining > 0:
                return False, remaining
            await self._conn.execute(
                "UPDATE profiles SET reputation = reputation + 1 WHERE guild_id = ? AND user_id = ?", (guild_id, receiver_id)
            )
            await self._conn.execute(
                "UPDATE profiles SET last_rep = ? WHERE guild_id = ? AND user_id = ?", (now(), guild_id, giver_id)
            )
            await self._conn.execute(
                "INSERT INTO reputation_history (guild_id, giver_id, receiver_id, amount, reason, created_at) VALUES (?, ?, ?, 1, ?, ?)",
                (guild_id, giver_id, receiver_id, reason, now()),
            )
            await self._conn.commit()
            return True, 0

    async def get_reputation_cooldown_remaining(self, guild_id: int, user_id: int, cooldown: int) -> int:
        row = await self.fetchone("SELECT last_rep FROM profiles WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        last = row["last_rep"] if row else 0
        return max(0, cooldown - (now() - last)) if last else 0

    async def adjust_reputation(self, guild_id: int, moderator_id: int, target_id: int, amount: int, reason: str = "") -> int:
        """Ajout/retrait manuel par le staff (+repadd / +repremove), sans cooldown. Le
        total ne descend jamais sous 0. Retourne le nouveau total."""
        await self.ensure_profile(guild_id, target_id)
        current = await self.get_reputation(guild_id, target_id)
        new_total = max(0, current + amount)
        await self.execute("UPDATE profiles SET reputation = ? WHERE guild_id = ? AND user_id = ?", (new_total, guild_id, target_id))
        await self.execute(
            "INSERT INTO reputation_history (guild_id, giver_id, receiver_id, amount, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, moderator_id, target_id, new_total - current, reason, now()),
        )
        return new_total

    async def reset_reputation(self, guild_id: int, moderator_id: int, target_id: int, reason: str = "Réinitialisation") -> int:
        current = await self.get_reputation(guild_id, target_id)
        await self.execute("UPDATE profiles SET reputation = 0 WHERE guild_id = ? AND user_id = ?", (guild_id, target_id))
        await self.execute(
            "INSERT INTO reputation_history (guild_id, giver_id, receiver_id, amount, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, moderator_id, target_id, -current, reason, now()),
        )
        return 0

    async def get_reputation_history(self, guild_id: int, user_id: int, limit: int = 15):
        return await self.fetchall(
            "SELECT * FROM reputation_history WHERE guild_id = ? AND receiver_id = ? ORDER BY created_at DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    # ---------- Sessions vocales (persistance après redémarrage) ----------

    async def start_voice_session(self, guild_id: int, user_id: int, channel_id: int):
        await self.execute(
            "INSERT INTO voice_sessions (guild_id, user_id, channel_id, joined_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET channel_id = excluded.channel_id, joined_at = excluded.joined_at",
            (guild_id, user_id, channel_id, now()),
        )

    async def end_voice_session(self, guild_id: int, user_id: int) -> int:
        """Termine la session en cours (si elle existe), ajoute la durée écoulée à
        voice_totals, et retourne le nombre de secondes ajoutées (0 si aucune session)."""
        row = await self.fetchone(
            "SELECT joined_at FROM voice_sessions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        await self.execute("DELETE FROM voice_sessions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        if not row:
            return 0
        elapsed = max(0, now() - row["joined_at"])
        await self.execute(
            "INSERT INTO voice_totals (guild_id, user_id, seconds) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET seconds = seconds + excluded.seconds",
            (guild_id, user_id, elapsed),
        )
        return elapsed

    async def get_all_voice_sessions(self):
        """Utilisé au démarrage pour nettoyer les sessions restées ouvertes après un
        arrêt brutal (crash/redéploiement) : leur durée réelle est perdue (on ne peut
        pas deviner combien de temps s'est écoulé pendant que le bot était hors-ligne),
        mais on les referme proprement plutôt que de les laisser polluer la base."""
        return await self.fetchall("SELECT * FROM voice_sessions")

    async def clear_voice_session(self, guild_id: int, user_id: int):
        await self.execute("DELETE FROM voice_sessions WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    # ---------- Statistiques pour le dashboard web (web/dashboard.py) ----------

    async def commands_count_since(self, since_ts: int) -> int:
        row = await self.fetchone("SELECT COUNT(*) c FROM command_logs WHERE timestamp >= ?", (since_ts,))
        return row["c"] if row else 0

    async def commands_count_total(self) -> int:
        row = await self.fetchone("SELECT COUNT(*) c FROM command_logs")
        return row["c"] if row else 0

    async def top_commands_since(self, since_ts: int, limit: int = 5):
        return await self.fetchall(
            "SELECT command_name, COUNT(*) as c FROM command_logs WHERE timestamp >= ? "
            "GROUP BY command_name ORDER BY c DESC LIMIT ?",
            (since_ts, limit),
        )

    async def commands_hourly_since(self, since_ts: int):
        """Regroupe les commandes exécutées par tranche d'une heure, pour le mini graphique
        du dashboard (les 24 dernières heures par défaut)."""
        return await self.fetchall(
            "SELECT (timestamp / 3600) * 3600 as bucket, COUNT(*) as c FROM command_logs "
            "WHERE timestamp >= ? GROUP BY bucket ORDER BY bucket ASC",
            (since_ts,),
        )

    # ---------- Jeux (Partie 1 — récompenses économiques des mini-jeux) ----------
    # Toute la logique métier (multiplicateur d'événement, jeux désactivés, limite
    # journalière...) vit dans utils/game_rewards.py ; les méthodes ci-dessous ne sont que
    # la couche d'accès aux données, gardée volontairement simple et atomique.

    async def record_game_reward(
        self, guild_id: int, user_id: int, game_name: str, session_id: str,
        result: str, amount: int, metadata_json: str = "{}",
    ) -> tuple[bool, str, int | None]:
        """Enregistre le résultat d'une manche de mini-jeu et crédite la récompense de façon
        ATOMIQUE (protégée par le même _economy_lock que /pay, /daily, /weekly...). Le
        game_session_id est UNIQUE en base : si cette manche précise a déjà été récompensée
        (double-clic, double appel, redémarrage en plein milieu d'une manche...), l'insertion
        est refusée et AUCUNE récompense n'est donnée une seconde fois — c'est ce qui garantit
        qu'un même gain de jeu ne peut jamais être crédité deux fois.

        Retourne (True, "GAME-000123", montant) si la récompense a été accordée, ou
        (False, "already_rewarded", None) si cette manche était déjà enregistrée."""
        async with self._economy_lock:
            try:
                cur = await self._conn.execute(
                    "INSERT INTO game_transactions "
                    "(guild_id, user_id, game_name, game_session_id, result, reward_amount, created_at, metadata_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (guild_id, user_id, game_name, session_id, result, amount, now(), metadata_json),
                )
            except sqlite3.IntegrityError:
                return False, "already_rewarded", None
            display_id = f"GAME-{cur.lastrowid:06d}"
            if amount > 0:
                await self._conn.execute(
                    "INSERT OR IGNORE INTO economy (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id)
                )
                await self._conn.execute(
                    "UPDATE economy SET cash = cash + ? WHERE guild_id = ? AND user_id = ?",
                    (amount, guild_id, user_id),
                )
                await self._conn.execute(
                    "INSERT INTO economy_transactions (guild_id, sender_id, receiver_id, transaction_type, amount, created_at, reason) "
                    "VALUES (?, NULL, ?, 'game_reward', ?, ?, ?)",
                    (guild_id, user_id, amount, now(), game_name),
                )
            await self._conn.commit()
            return True, display_id, amount

    async def get_game_cooldown_remaining(self, guild_id: int, user_id: int, game_name: str, cooldown: int) -> int:
        row = await self.fetchone(
            "SELECT last_used_at FROM game_cooldowns WHERE guild_id = ? AND user_id = ? AND game_name = ?",
            (guild_id, user_id, game_name),
        )
        last = row["last_used_at"] if row else 0
        return max(0, cooldown - (now() - last)) if last else 0

    async def touch_game_cooldown(self, guild_id: int, user_id: int, game_name: str):
        await self.execute(
            "INSERT INTO game_cooldowns (guild_id, user_id, game_name, last_used_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id, game_name) DO UPDATE SET last_used_at = excluded.last_used_at",
            (guild_id, user_id, game_name, now()),
        )

    async def count_game_rewards_today(self, guild_id: int, user_id: int) -> int:
        """Nombre de manches récompensées (reward_amount > 0) depuis minuit UTC glissant
        (dernières 24h) — utilisé pour la limite journalière de +gamesetup."""
        since = now() - 86400
        row = await self.fetchone(
            "SELECT COUNT(*) as c FROM game_transactions WHERE guild_id = ? AND user_id = ? "
            "AND reward_amount > 0 AND created_at >= ?",
            (guild_id, user_id, since),
        )
        return row["c"] if row else 0

    async def get_game_settings(self, guild_id: int) -> dict:
        row = await self.fetchone("SELECT * FROM game_settings WHERE guild_id = ?", (guild_id,))
        if row is None:
            await self.execute(
                "INSERT OR IGNORE INTO game_settings (guild_id, updated_at) VALUES (?, ?)", (guild_id, now())
            )
            row = await self.fetchone("SELECT * FROM game_settings WHERE guild_id = ?", (guild_id,))
        return dict(row)

    async def set_game_settings(self, guild_id: int, updates: dict) -> dict:
        await self.get_game_settings(guild_id)  # s'assure que la ligne existe déjà
        columns = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [now(), guild_id]
        await self.execute(
            f"UPDATE game_settings SET {columns}, updated_at = ? WHERE guild_id = ?", tuple(params)
        )
        return await self.get_game_settings(guild_id)

    async def get_game_history(self, guild_id: int, user_id: int, limit: int = 15):
        return await self.fetchall(
            "SELECT * FROM game_transactions WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    async def get_game_stats(self, guild_id: int, user_id: int) -> dict:
        row = await self.fetchone(
            "SELECT COUNT(*) as games_played, "
            "SUM(CASE WHEN result = 'win' THEN 1 ELSE 0 END) as wins, "
            "SUM(CASE WHEN result = 'loss' THEN 1 ELSE 0 END) as losses, "
            "SUM(CASE WHEN result = 'draw' THEN 1 ELSE 0 END) as draws, "
            "SUM(reward_amount) as total_earned "
            "FROM game_transactions WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return {
            "games_played": (row["games_played"] if row else 0) or 0,
            "wins": (row["wins"] if row else 0) or 0,
            "losses": (row["losses"] if row else 0) or 0,
            "draws": (row["draws"] if row else 0) or 0,
            "total_earned": (row["total_earned"] if row else 0) or 0,
        }

    async def get_favourite_game(self, guild_id: int, user_id: int) -> tuple[str, int] | None:
        """Le jeu le plus joué par un membre, et son nombre de manches.

        En SQL plutôt qu'en ramenant tout l'historique : le profil n'a pas
        besoin des cinq cents dernières lignes pour compter jusqu'au plus joué.
        """
        row = await self.fetchone(
            "SELECT game_name, COUNT(*) AS manches FROM game_transactions "
            "WHERE guild_id = ? AND user_id = ? "
            "GROUP BY game_name ORDER BY manches DESC, game_name ASC LIMIT 1",
            (guild_id, user_id),
        )
        return (row["game_name"], int(row["manches"])) if row else None

    async def get_auto_drop_config(self, guild_id: int) -> dict:
        """Réglages du drop automatique, avec les valeurs par défaut si absent."""
        row = await self.fetchone("SELECT * FROM auto_drop_config WHERE guild_id = ?", (guild_id,))
        defauts = {
            "guild_id": guild_id, "enabled": 0, "channel_id": None,
            "min_amount": 100, "max_amount": 500, "interval_minutes": 60,
            "last_drop_at": 0,
        }
        return {**defauts, **(dict(row) if row else {})}

    async def set_auto_drop_config(self, guild_id: int, updates: dict, actor_id: int | None = None) -> dict:
        colonnes = {
            cle: valeur for cle, valeur in updates.items()
            if cle in {"enabled", "channel_id", "min_amount", "max_amount", "interval_minutes", "last_drop_at"}
        }
        if not colonnes:
            return await self.get_auto_drop_config(guild_id)
        await self.execute(
            "INSERT OR IGNORE INTO auto_drop_config (guild_id) VALUES (?)", (guild_id,)
        )
        assignations = ", ".join(f"{cle} = ?" for cle in colonnes)
        await self.execute(
            f"UPDATE auto_drop_config SET {assignations}, updated_by = ?, updated_at = ? WHERE guild_id = ?",
            (*colonnes.values(), actor_id, now(), guild_id),
        )
        return await self.get_auto_drop_config(guild_id)

    async def auto_drops_a_lancer(self, maintenant: int) -> list:
        """Les serveurs dont le prochain drop automatique est dû.

        Le filtre est en SQL : parcourir tous les serveurs en Python pour n'en
        garder qu'un ou deux ferait un aller-retour par serveur, chaque minute.
        """
        return await self.fetchall(
            "SELECT * FROM auto_drop_config WHERE enabled = 1 AND channel_id IS NOT NULL "
            "AND (? - last_drop_at) >= (interval_minutes * 60)",
            (maintenant,),
        )

    async def get_game_cooldowns(self, guild_id: int, user_id: int) -> dict[str, int]:
        """Tous les cooldowns d'un membre en UNE requête.

        L'écran des mini-jeux en interroge une quarantaine : un aller-retour SQL
        par jeu, c'est une requête par ligne affichée.
        """
        rows = await self.fetchall(
            "SELECT game_name, last_used_at FROM game_cooldowns WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return {row["game_name"]: int(row["last_used_at"] or 0) for row in rows}

    async def get_game_loot(self, guild_id: int, user_id: int, limit: int = 4000):
        """Les prises rapportées par un membre, les plus récentes d'abord.

        Le butin vit déjà dans metadata_json des manches gagnées : la collection
        se reconstruit donc sans nouvelle table et sans migration, et les parties
        jouées avant cette fonctionnalité restent simplement vides.
        """
        return await self.fetchall(
            "SELECT game_name, metadata_json, created_at FROM game_transactions "
            "WHERE guild_id = ? AND user_id = ? AND result = 'win' "
            "AND metadata_json LIKE '%\"butin\"%' "
            "ORDER BY created_at DESC LIMIT ?",
            (guild_id, user_id, limit),
        )

    async def get_game_leaderboard(self, guild_id: int, limit: int = 10):
        return await self.fetchall(
            "SELECT user_id, SUM(reward_amount) as total_earned, COUNT(*) as games_played "
            "FROM game_transactions WHERE guild_id = ? GROUP BY user_id "
            "ORDER BY total_earned DESC LIMIT ?",
            (guild_id, limit),
        )

    async def get_game_leaderboard_for_game(self, guild_id: int, game_name: str, limit: int = 10):
        return await self.fetchall(
            "SELECT user_id, SUM(reward_amount) as total_earned, COUNT(*) as games_played "
            "FROM game_transactions WHERE guild_id = ? AND game_name = ? GROUP BY user_id "
            "ORDER BY total_earned DESC LIMIT ?",
            (guild_id, game_name, limit),
        )


def now() -> int:
    return int(time.time())

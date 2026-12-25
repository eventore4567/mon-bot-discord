"""
Bot Discord tout-en-un — point d'entrée principal.

Fonctionne avec des commandes slash (/) ET des commandes textuelles avec préfixe (+
par défaut, configurable par serveur via /setprefix).

Pour lancer le bot : python3 main.py
Le token doit être défini dans le fichier .env (variable DISCORD_TOKEN).

docs/core-v2-audit-technical-debt.md §12 : avant même que ce fichier (ou tout autre
script de démarrage réel — voir §4 pour les multiples déclarations concurrentes) ne
s'exécute, Python a déjà auto-importé ``sitecustomize.py`` à la racine du dépôt (sauf
lancement avec ``-S``). Ce module installe, entre autres, les patchs SentriX V95/V96/
V102 avant tout code applicatif — voir son propre docstring pour le détail exact.
"""

import asyncio
import logging
import sys
import time
import traceback

import discord
from discord.ext import commands, tasks

import config
from database.db import Database, PRIMARY_CREATOR_ID
from utils import embeds
from utils.checks import (
    BotPermissionError,
    BotBlacklistedError,
    can_use_embed_builder,
    is_mod_or_permission,
    is_verified_bot_owner,
)
from utils import access_matrix
from utils import log_hygiene
from core.module_kernel import ModuleKernel
from core.module_policy import (
    CRITICAL_EXTENSIONS,
    MODULE_BOOT_BUDGET_SECONDS,
    MODULE_DEPENDENCIES,
    MODULE_LOAD_TIMEOUT_SECONDS,
    RUNTIME_LOCKED_EXTENSIONS,
    validate_policy,
)
from core.module_health import is_technical_failure
from core.runtime_attribution import module_from_traceback
from core.module_gate import (
    AppModuleTemporarilyUnavailable,
    ModuleTemporarilyUnavailable,
    app_command_module,
    install_app_gates,
    prefix_enter,
    prefix_gate,
)
from core.module_runtime import ModuleRuntimeController
from core.module_supervisor import ModuleSupervisor
from services.usage_presence import rotating_presence_text
from web.dashboard import start_dashboard
import web.dashboard as dashboard_module
from web.dashboard_api_forbidden_words import register as register_forbidden_words_routes
from web.dashboard_activity import register as register_activity_routes

_dashboard_build_app = dashboard_module.build_app
def _build_app_with_forbidden_words(bot):
    app = _dashboard_build_app(bot)
    register_forbidden_words_routes(app, dashboard_module)
    register_activity_routes(app, dashboard_module)
    return app

dashboard_module.build_app = _build_app_with_forbidden_words

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
# Compresse les journaux répétitifs SANS jamais toucher aux ERROR/CRITICAL : une
# seule boucle en panne remplissait le journal du même message toutes les 60 s,
# au point de rendre une vraie erreur invisible. Voir utils/log_hygiene.py.
log_hygiene.installer()
logger = logging.getLogger("bot")

# Liste des modules (cogs) à charger au démarrage.
EXTENSIONS = [
    # Les icônes d'abord : les panneaux chargés ensuite résolvent leurs
    # icônes à l'affichage, pas à l'import, donc l'ordre n'est pas
    # critique — mais le téléversement part dès on_ready et autant qu'il
    # ne soit pas retardé par le reste du chargement.
    "cogs.sentrix_emoji_sync",
    "cogs.moderation",
    # 25/11/2026 : recours de bannissement et modmail (dormaient depuis août),
    # désactivés par défaut, réglés dans /setup → Modération.
    "cogs.enterprise_suite",
    "cogs.report_center",  # Cartes de signalement privé et actions staff persistantes
    "cogs.automod",
    "cogs.forbidden_words_ui",
    # Ces quatre modules n'avaient qu'un install(), déclenché par l'enveloppe de
    # chargement de cogs/__init__ — enveloppe posée sur une classe que la
    # production n'instancie plus depuis la substitution de commands.Bot par
    # railway_boot. Résultat mesuré sur la chaîne v8 : +panic, l'analyse
    # anti-nuke V47, le centre sécurité et l'immunité propriétaire étaient
    # absents en production. Ils sont ici juste après cogs.automod, dont
    # security_runtime_hardening dépend.
    "cogs.security_runtime_hardening",
    "cogs.smart_creation_guard_v47",
    "cogs.owner_sanction_immunity",
    "cogs.security_tools",
    # cogs.security_bulletin n'est plus chargé : Jayden ne veut plus de
    # message posté tout seul dans les journaux (25/10). L'analyse reste
    # servie à la demande par +security-check et la page sécurité de /setup.
    "cogs.tickets",
    "cogs.panels_refresh",
    # Fournit +logs, +logevent et +logsearch, que HELP_VISIBLE_EXTRA_COMMANDS
    # déclare visibles dans l'aide, plus le pipeline de journalisation V17. Il
    # n'avait qu'un install() suspendu à l'enveloppe morte de cogs/__init__ :
    # mesuré sur la chaîne v8, aucune des trois commandes n'existait.
    "cogs.v17_tickets_logs",
    # Impose le contrôle staff sur les boutons de ticket même quand aucun rôle
    # n'est configuré par bouton — sans quoi le créateur du ticket peut utiliser
    # claim, add, remove, rename et transfer. Même cause de mort que ci-dessus.
    "cogs.ticket_claim_security",
    "cogs.configuration",
    "cogs.command_channel_gate",
    "cogs.server_builder",
    "cogs.logs",
    # Ce qui s'est passé pendant une coupure : relu dans le journal d'audit de
    # Discord au démarrage. Aucune commande, uniquement un rattrapage.
    "cogs.rattrapage_logs",
    # log_history_center n'a pas de commandes : importé par les actions
    # persistantes dans setup_hook, sans ajouter une extension au catalogue.
    "cogs.snipe",
    "cogs.soundboard_logs",
    "cogs.utility",
    "cogs.suggestions",
    "cogs.poll_ui",
    "cogs.translation",
    "cogs.trace",
    "cogs.guild_arrival",
    "cogs.notifications",
    "cogs.ai",
    # Autorité unique du réglage IA activée/désactivée, au niveau conversation
    # ET au niveau du moteur. Sans elle, utils.ai_service.generate n'est gardé
    # par personne et trois appelants directs vivants contournent le réglage.
    "cogs.ai_disable_guard",
    # Empêche le routeur naturel de confondre une demande de résumé avec une
    # commande musique, garde les messages très courts en conversation, et
    # force une vraie URL sur une demande de lien. Trois protections mortes
    # faute de setup(), mesurées absentes sur la chaîne v8.
    "cogs.natural_music_intent_guard",
    # Porte V17Health, dont on_ready déclenche la reprise des mises de jeu
    # interrompues par un redémarrage. Vérifié dans les journaux Railway : la
    # ligne de bilan, journalisée même à zéro, n'apparaissait jamais.
    "cogs.v17_health",
    "cogs.economy",
    "cogs.levels",
    "cogs.classements",
    "cogs.import_data",
    "cogs.role_mass_target",
    "cogs.minigames",
    "cogs.fun_social",  # 69 interactions Fun, GIFs pertinents et profils fictifs
    "cogs.command_usage_report",  # usage réel des commandes dans le journal (comptes seuls)
    "cogs.loop_watchdog_cog",  # dit QUEL code bloque la boucle (lenteurs par paquets, 27/10)
    "cogs.games_economy",
    "cogs.games_arcade",
    "cogs.music",
    "cogs.voix_ia",  # l'IA en vocal, réservée à Premium et coupée par défaut (/setup → IA)
    "cogs.automatic_role_rules",  # Rôles automatiques opt-in, avant les commandes giveaways
    "cogs.events",
    # Rétablit la racine +giveaway que le catalogue annonce depuis toujours. Chargé
    # APRÈS cogs.events, dont il délègue les commandes giveaway-* existantes.
    "cogs.giveaway_center",
    "cogs.verification",
    "cogs.stats",
    # Core V2, Phase 1 (docs/core-v2-plan.md) : écoute passive uniquement, aucun
    # monkeypatch, aucune dépendance à finalize_runtime() — la position dans
    # cette liste n'a pas d'importance particulière pour ce cog.
    "cogs.core_command_observability",
    # Chargé avant cogs.visual_experience_v5 pour que finalize_runtime()
    # (cogs/__init__.py) balaie le @checks.is_bot_owner() local de /corediag,
    # exactement comme pour toute autre commande déjà classée dans
    # utils/access_matrix.py::OWNER_ONLY_COMMANDS.
    "cogs.core_diagnostics",
    # Core V2, Phase 3 (docs/core-v2-plan.md) : /permissions explain, pas de check
    # local (public, restriction "autre membre" gérée dans le corps).
    "cogs.permissions_explain",
    "cogs.owner",
    "cogs.invites",
    "cogs.design",
    "cogs.embed_builder",
    # Message privé à un membre (+dm). La diffusion à tout le serveur a été retirée.
    "cogs.direct_message",
    "cogs.presentation",
    "cogs.sentrix_name_style",
    # Suite staff : fiches membres, dossiers, incidents, surveillance, absences,
    # handover, rapports et rappels. Doit être chargée AVANT la finalisation visuelle.
    "cogs.staff_suite",
    # Retire les commandes de utils/unused_commands.SUPPRIMEES (28/10/2026).
    # Après toutes les autres, pour que chacune soit déjà enregistrée.
    "cogs.commandes_retirees",
    # Avis de retrait des commandes « + » (100 % « / » le 30/11/2026).
    "cogs.prefix_deprecation",
    "cogs.raid_protect",
    "cogs.custom_commands",
    "cogs.snippets",
    "cogs.word_reactions",
    "cogs.recurring_messages",
    # cogs.visual_experience_v5 declenche finalize_runtime() et doit rester
    # DERNIERE : une extension chargee apres elle echappe a toute la pile de
    # style.
    "cogs.visual_experience_v5",
]

# Les réglages ci-dessous existent déjà dans les panneaux interactifs. Ils restent
# implémentés dans leurs cogs afin que les boutons et les données historiques continuent
# de fonctionner, mais ne sont plus enregistrés comme commandes publiques.
# Ce que /setup remplace VRAIMENT. Quatre noms en sont sortis le 2026-09-26 :
# setprefix, setmodrole, set-level-role et remove-level-role. Ils figurent dans
# NORMAL_DIRECT_COMMANDS, donc la surface les annonce visibles ET éligibles au
# slash — et integrity_hardening.safe_prune les supprimait pourtant au boot.
# command_catalog_cleanup vide bien cette liste pour que « les anciennes +
# restent utilisables », mais il le fait APRÈS le pruning, qui a déjà eu lieu
# pendant setup_hook. La politique n'avait donc aucun effet, et +setprefix
# n'existait pas. Mesuré sur la chaîne v8 en traçant remove_command.
COMMANDS_REPLACED_BY_SETUP = frozenset({
    "setlogchannel", "create-logs", "logs",
    "setwelcomechannel", "setgoodbyechannel", "setwelcomemessage",
    "setgoodbyemessage", "setticketlogchannel", "setautorole", "createrole",
    "setlevelchannel", "setsuggestchannel", "setannouncechannel",
    "setgiveawaychannel", "verify-setup", "verify-panel",
    "rules-setup", "reglement-setup",
    "level-roles", "levelroles", "ticketpanel",
    "ticketpanel-toggle", "tickettype", "ticketform", "ticketconfig",
    "ticketlogs", "ticketlimit", "ticketautoclose",
})

# Alias historiques et commandes qui exécutent exactement la même action qu'une commande
# principale conservée. Les fonctionnalités restent accessibles via +ai, +stats, +level,
# +economyleaderboard, +buy, +embed et +ping.
EXACT_DUPLICATE_COMMANDS = frozenset({
    "leaderboard-money", "me", "rank", "buyrole", "ask", "chat",
    "chat-reset", "embed-create", "latency",
})

# Ces cinq réglages ont désormais de vrais contrôles interactifs dans
# /setup > Modération > Paramètres avancés ; les anciennes commandes + isolées
# sont donc retirées du registre (pas seulement cachées dans l'aide).
# Les tables et la logique de contrôle des accès restent identiques.
MOVED_TO_SETUP = frozenset({
    "disablecommand", "enablecommand", "ignorechannel", "unignorechannel",
    "setwarnbanthreshold",
})
PRUNED_COMMANDS = COMMANDS_REPLACED_BY_SETUP | EXACT_DUPLICATE_COMMANDS | MOVED_TO_SETUP


# Politique de sécurité centrale. Une commande absente de cette liste est considérée
# comme sensible et réservée aux administrateurs par défaut (fail-closed). Les checks
# présents dans les cogs restent actifs : cette politique est un second verrou qui évite
# qu'un oubli de décorateur rende accidentellement une commande administrative publique.
PUBLIC_COMMANDS = frozenset({
    # Aide et utilitaires sans modification du serveur
    "help", "ping", "avatar", "info", "userinfo", "status", "about", "profile-card",
    # +serverinfo est le pont installe par premium_ui_v81 vers « info serveur »,
    # +leaderboard celui vers leaderboard-levels : deux racines en lecture seule
    # dont les cibles sont deja publiques, mais qui n'avaient jamais ete classees.
    "serverinfo",
    # Statistiques d'invitation en lecture seule, sans aucun check dans
    # cogs/invites.py : leur auteur les a voulues publiques. Elles doivent être
    # listées ICI *aussi* — main.PUBLIC_COMMANDS et
    # utils/access_matrix.PUBLIC_COMMANDS sont deux listes distinctes qui
    # doivent rester d'accord, et c'est exactement cet écart qui les avait
    # laissées en fail-closed.
    "invite-codes", "invite-history", "invite-info", "invite-rank",
    "invite-retention", "invite-search", "invite-sources", "invite-stats",
    "invited-list",
    "channelinfo", "membercount", "emoji-list", "poll", "remind",
    "reminder-list", "reminder-cancel", "translate", "weather", "suggest",
    "report-bug", "signaler ce message", "afk", "roll", "choose",
    # Intelligence artificielle
    "sentrix", "ask", "chat-reset", "summarize", "image-prompt", "image",
    "explain", "rewrite", "fact-check", "ai", "chat", "improve", "correct",
    "ai-translate", "code",
    # Économie et niveaux
    "balance", "economy", "daily", "weekly", "work", "rob", "pay",
    "economyleaderboard", "leaderboard-money", "shop", "buy", "buyrole",
    "inventory", "sell", "gamble", "deposit", "withdraw", "banque",
    # 10/11/2026 : +classement, en lecture seule comme les autres classements.
    "classement",
    "stats", "me", "level", "rank", "leaderboard", "leaderboard-levels", "level-roles",
    "profile", "set-bio", "rep", "reputation", "repleaderboard", "voice-time",
    # Tickets, événements et invitations accessibles aux membres
    "ticket", "giveaway-list", "event-join", "event-leave", "event-list",
    "tournament-join", "tournament-list", "invites", "invite-leaderboard",
    "invited-by",
    # Statistiques publiques
    "bot-status", "server-growth", "command-stats", "latency", "changelog",
    "feedback", "botinfo",
    # Mini-jeux
    # Jeux sociaux et Fun : alignes avec la source de permissions runtime.
    "bossfight", "doors", "emojiorder", "fight", "fun", "hug", "kiss",
    "cuddle", "pat", "poke", "slap", "tickle", "highfive", "wave",
    "dance", "compliment", "roast", "hack", "scan", "aura", "ship",
    "rps", "guess-number", "trivia", "tictactoe", "hangman", "math-quiz",
    "blackjack", "slots",
    # Jeux et commandes sociales publiques chargés par cogs.fun_social et les
    # suites arcade. La matrice canonique (utils/access_matrix.py) les classait
    # déjà publiques, mais cette copie utilisée par l'audit de frontière ne les
    # connaissait pas encore : elles étaient donc signalées comme 21 accès
    # publics « non classés » alors que la décision runtime était correcte.
    "bossfight", "doors", "emojiorder", "fight",
    "fun", "hug", "kiss", "cuddle", "pat", "poke", "slap", "tickle",
    "highfive", "wave", "dance", "compliment", "roast", "hack", "scan",
    "aura", "ship",
    "coinflip", "dice", "luckyroll", "highlow", "memory", "reaction",
    "scramble", "wordgame", "emojiquiz", "colorquiz", "fasttype", "minesweeper", "duel",
    "connect4", "numberduel", "reactionduel", "quizduel", "triviastart",
    "wordrace", "reactionevent", "guessrace", "mathrace", "lastmessage",
    "emoji-race", "adventure", "dungeon", "mining", "fishing", "treasure",
    "hunt", "explore", "bomb", "target", "archery", "ghost", "sequence", "lava", "rocket", "safe", "dragon", "zombie", "ice", "potion", "race", "detective", "crown", "collec", "gamehistory", "gameprofile", "gamestats", "gametop",
    "dailygames",
    # Musique — "music" est la racine du groupe (join/leave/play/pause/resume/
    # skip/previous/stop/queue/nowplaying/volume/loop/shuffle/remove/clear/
    # seek/autoplay en heritent tous comme sous-commandes publiques, exactement
    # comme "ai" plus haut). "play" reste aussi une commande racine autonome
    # (+play / /play), alias direct de "music play".
    "music", "play",
    # Racine / « role » : ses sous-commandes sont évaluées sur leur cible
    # (utils/access_matrix.MIRROR_TARGETS : /role give → giverole).
    "role",
    # Core V2, Phase 3 (docs/core-v2-plan.md) : /permissions explain montre
    # toujours SA PROPRE décision — pas de fuite d'information. Diagnostiquer un
    # autre membre est restreint aux administrateurs dans le corps de la commande.
    "permissions",
})

OWNER_ONLY_COMMANDS = frozenset({
    "bl", "blinfo", "unbl", "editbl", "sync", "syncguild", "setstatus",
    "status-rotate", "footer", "theme", "set-bot", "bot-servers", "bot-leave",
    # Core V2, Phase 1 (docs/core-v2-plan.md) : panneau d'observabilité globale
    # au processus, jamais scopé par serveur — pas adapté à un accès admin.
    "health", "corediag", "panels",
    # docs/core-v2-audit-technical-debt.md §16 : présent dans la copie canonique
    # (utils/access_matrix.py::OWNER_ONLY_COMMANDS) depuis le début, mais absent
    # ici — cette liste-ci n'est lue que par des outils d'audit/log (aucun
    # gate d'exécution), donc l'ajouter ne change aucun comportement runtime,
    # seulement l'exactitude des audits (cogs/command_hardening_v41.py, etc.).
    # "logs-diag" (avec tiret) n'est PAS ajouté ici : ce nom ne correspond à
    # aucune commande réelle enregistrée (la vraie commande est "logsdiag",
    # sans tiret, cogs/generated_logs_sync.py) et se protège elle-même par un
    # check local administrator — la reclassifier changerait un comportement
    # aujourd'hui fonctionnel sans bug prouvé. Voir tâche de suivi créée.
    "reset-logs-all",
})

CATEGORY_COMMANDS = {
    "configuration": frozenset({
        "setprefix", "setmodrole", "setlogchannel", "create-logs", "logs-status",
        "logsetup", "logs", "setwelcomechannel", "setgoodbyechannel",
        "setwelcomemessage", "setgoodbyemessage", "setticketlogchannel",
        "setautorole", "createrole", "setwarnrole", "setwarnbanthreshold",
        "disablecommand", "enablecommand", "ignorechannel", "unignorechannel",
        "setlevelchannel", "setsuggestchannel", "setannouncechannel",
        "setgiveawaychannel", "config-view", "config-reset", "setup",
        "delete-channel", "verify-setup", "verify-panel",
        "rolepanel", "rolepanel-refresh", "reactionrole-add",
        "reactionrole-remove", "reactionrole-list", "set-level-role",
        "remove-level-role", "set-xp", "add-xp", "reset-levels", "levelcheck",
        "levelrepair", "repconfig", "repadd", "repremove", "represet",
        "rephistory", "statsconfig", "levelroles", "addbonusinvites",
        "removebonusinvites", "invitebonushistory", "designsetup", "design-theme", "iconsetup",
        "embedconfig", "giveaway-create", "giveaway-end", "giveaway-reroll",
        "giveaway-cancel", "giveaway-blacklist", "giveaway-unblacklist",
        "event-create", "event-cancel", "tournament-create",
        "tournament-start", "announce", "notifs-ping", "notifs-list",
        "notifs-remove", "welcome-config",
        "set-nickname", "alias", "diagnostic",
    }),
    "tickets": frozenset({
        "ticketsetup", "ticketpanel", "ticketpanel-toggle", "tickettype",
        "ticketform", "ticketconfig", "ticketlogs", "ticketlimit",
        "ticketautoclose",
    }),
    "moderation": frozenset({"sanctiondm"}),
    "securite": frozenset({
        "antispam", "antilink", "antiinvite", "antimention", "anticaps",
        "antiemoji", "antiraid", "antibot", "antiaccount", "antiscam",
        "antinuke", "antinuke-whitelist-add", "antinuke-whitelist-remove",
        "antinuke-whitelist-list", "lockdown-server", "unlock-server",
        "automod-status", "security-check", "automod-escalation", "automod-strict",
        "automod-exempt-role-add", "automod-exempt-role-remove",
        "automod-history", "security-level", "blacklist-add",
        "blacklist-remove", "blacklist-list", "blacklist-user",
        "unblacklist-user", "blacklist-users", "panic", "whitelist-domain",
        "unwhitelist-domain", "permission-audit", "server-backup",
        "server-restore", "syncbl", "unsyncbl",
    }),
    "economie": frozenset({
        "shopsetup", "shoppanel", "shoprole", "give-money", "reset-economy",
        "gamesetup",
    }),
    "ai": frozenset({"aisetup", "aidiag"}),
    "complete": frozenset({"wipe-server", "roleall", "massrole"}),
}

# Dérivée de la matrice, et non recopiée : les deux tables avaient divergé de
# huit commandes (casefull, caseproof, modcenter, modundo, protectmember,
# reopenticket, schedule-cancel, schedule-list). La décision d'autorisation
# passe par access_matrix.evaluate, donc cette divergence n'ouvrait aucun
# accès — mais elle faussait KNOWN_PERMISSION_COMMANDS, c'est-à-dire la
# couverture que les audits de permissions croient vérifier.
#
# C'est la même classe de défaut que les deux listes de familles de bannières
# tenues à la main : une seule source, et le problème ne peut plus revenir.
DISCORD_PERMISSION_COMMANDS = dict(access_matrix.DISCORD_PERMISSION_COMMANDS)

CUSTOM_PERMISSION_COMMANDS = frozenset({"embed"})
KNOWN_PERMISSION_COMMANDS = (
    PUBLIC_COMMANDS
    | OWNER_ONLY_COMMANDS
    | CUSTOM_PERMISSION_COMMANDS
    | frozenset(DISCORD_PERMISSION_COMMANDS)
    | frozenset().union(*CATEGORY_COMMANDS.values())
)


PERMISSION_LABELS = {
    "administrator": "Administrateur",
    "manage_guild": "Gérer le serveur",
    "manage_channels": "Gérer les salons",
    "manage_roles": "Gérer les rôles",
    "manage_messages": "Gérer les messages",
    "manage_nicknames": "Gérer les pseudos",
    "moderate_members": "Exclure temporairement des membres",
    "kick_members": "Expulser des membres",
    "ban_members": "Bannir des membres",
    "move_members": "Déplacer des membres",
    "manage_emojis_and_stickers": "Gérer les expressions",
}


def format_permissions(permission_names) -> str:
    return ", ".join(PERMISSION_LABELS.get(name, name.replace("_", " ").capitalize()) for name in permission_names)


def command_usage(ctx: commands.Context) -> str | None:
    """Construit une syntaxe directement réutilisable dans les messages d'erreur."""
    command = ctx.command
    if command is None:
        return None
    prefix = getattr(ctx, "clean_prefix", None) or "+"
    signature = getattr(command, "signature", "") or ""
    return f"{prefix}{command.qualified_name} {signature}".strip()


def cooldown_text(seconds: float) -> str:
    total = max(1, round(seconds))
    minutes, remaining = divmod(total, 60)
    if minutes:
        return f"{minutes} min {remaining:02d} s"
    return f"{remaining} s"


def sync_interrompue_par_arret(bot, exc: BaseException) -> bool:
    """Vrai si la synchro slash a échoué parce que l'instance s'arrête.

    Redéploiement ou bail HA repris : la session HTTP est fermée en pleine
    synchro. L'instance suivante publie le catalogue ; ce n'est pas une panne.
    """
    is_closed = getattr(bot, "is_closed", None)
    return bool(callable(is_closed) and is_closed()) or "Connector is closed" in str(exc)


INTENTS = discord.Intents.default()
# Accès privilégiés réellement nécessaires à SentriX :
# - members : arrivée/départ, modération, vérification et protections anti-raid ;
# - message_content : commandes + et filtres anti-spam/anti-lien/anti-scam.
# La présence n'est pas nécessaire au produit et reste explicitement désactivée afin de
# minimiser l'accès aux données Discord, conformément aux exigences développeur 2026.
INTENTS.members = True
INTENTS.message_content = True
INTENTS.presences = False
INTENTS.voice_states = True
# Nécessaire pour que SentriX reçoive les créations/modifications et exécutions
# de règles Discord AutoMod qu'il synchronise (anti-liens natif notamment).
INTENTS.auto_moderation_configuration = True
INTENTS.auto_moderation_execution = True


def _log_discord_data_access_readiness() -> None:
    """Journalise les accès Discord sensibles utilisés par la production.

    Discord exige depuis 2026 une revue à partir de 10 000 utilisateurs pour
    Message Content / Guild Members / Presence, puis une revue annuelle. Ce
    diagnostic évite qu'une future modification d'intents passe inaperçue.
    """
    logger.info(
        "Discord data-access readiness — message_content=%s, members=%s, presences=%s, "
        "automod_config=%s, automod_execution=%s. Slash commands restent disponibles ; "
        "les commandes + et les protections de contenu nécessitent Message Content.",
        INTENTS.message_content,
        INTENTS.members,
        INTENTS.presences,
        INTENTS.auto_moderation_configuration,
        INTENTS.auto_moderation_execution,
    )


class SentriXContext(commands.Context):
    """Context utilisé pour TOUTES les commandes texte (préfixe +) du bot.

    Ne surcharge plus `send()` : la tentative originale (commit `ddcf278`, 2026-08-05)
    d'ajouter une `reference`/`mention_author=True` à chaque réponse préfixée est
    neutralisée sans exception par `cogs/reply_reference_fix.py` depuis le commit
    `c7020f1` (2026-08-07, deux jours plus tard — pour éviter le bandeau Discord "le
    message original a été supprimé"). `super().send()` résout `commands.Context.send`
    dynamiquement, donc cette classe n'avait plus aucun effet propre depuis 5 semaines —
    voir docs/core-v2-audit-technical-debt.md §8. Elle reste comme classe (utilisée par
    `get_context` ci-dessous et comme marqueur de type par d'autres modules)."""


async def get_prefix(bot: "BotAllInOne", message: discord.Message):
    """Préfixe officiel du serveur, indépendant des commandes personnalisées.

    Le préfixe personnalisé est réservé au listener PlatformV4 : une commande
    telle que !welcome ne doit jamais rendre !help / !setup accessibles.
    """
    default = config.DEFAULT_PREFIX
    if message.guild is None:
        return commands.when_mentioned_or(default)(bot, message)

    cached = bot.prefix_cache.get(message.guild.id)
    now = time.monotonic()
    last_refresh = getattr(bot, "prefix_cache_refreshed", {}).get(message.guild.id, 0.0)
    if cached is None or now - last_refresh >= 20:
        try:
            conf = await bot.db.get_guild_config(message.guild.id)
            cached = str(conf["prefix"] if conf and conf["prefix"] else default)
        except Exception:
            cached = cached or default
        bot.prefix_cache[message.guild.id] = cached
        if hasattr(bot, "prefix_cache_refreshed"):
            bot.prefix_cache_refreshed[message.guild.id] = now
    return commands.when_mentioned_or(str(cached))(bot, message)


class BotAllInOne(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=get_prefix,
            intents=INTENTS,
            help_command=None,
            case_insensitive=True,
            # Sans défaut, tout envoi brut d'un texte écrit par un membre pouvait
            # faire sonner @everyone avec le droit du BOT (mesuré le 08/10/2026 :
            # messages programmés, stickies). Chaque @everyone voulu passe déjà
            # son propre AllowedMentions(everyone=True), qui l'emporte sur ce
            # défaut ; rôles et membres restent notifiés comme avant.
            # 03/11/2026 : répondre à un message ne notifie plus son auteur (pings inutiles).
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=True, users=True, replied_user=False),
        )
        self.db = Database(config.DATABASE_PATH)
        # Symbole de monnaie affiché : un emoji personnalisé supprimé redevient 🪙.
        self.db.display_symbol = self._displayable_currency_symbol
        # Le VRAI bot comme porteur des appels modules déclenchés depuis la base.
        #
        # `Database.set_guild_config` active implicitement le module d'une
        # ressource posée (salon de bienvenue, de départ, autorôle, salon de
        # niveaux, catégorie de tickets...). Pour cela il appelle
        # `setup_v2_core`, mais la base ne connaît pas le bot : elle fabriquait
        # un `SimpleNamespace(db=self)` sous un commentaire affirmant que
        # setup_v2_core « n'utilise que bot.db ». C'est devenu faux —
        # `module_activation_issue` appelle `bot.get_guild` pour vérifier que
        # le salon choisi existe vraiment. L'AttributeError partait dans un
        # `except Exception`, et le module n'était JAMAIS activé : on
        # configurait son salon et rien ne s'allumait.
        self.db._sentrix_module_holder = self
        self.expected_extension_count = len(EXTENSIONS)
        self.module_kernel = ModuleKernel(
            EXTENSIONS,
            CRITICAL_EXTENSIONS,
            dependencies=MODULE_DEPENDENCIES,
        )
        self.module_runtime = ModuleRuntimeController(
            self,
            self.module_kernel,
            locked=RUNTIME_LOCKED_EXTENSIONS,
            operation_timeout_seconds=MODULE_LOAD_TIMEOUT_SECONDS,
        )
        self.module_supervisor = ModuleSupervisor(
            set(EXTENSIONS) - set(RUNTIME_LOCKED_EXTENSIONS),
            # Une commande qui attend un clic (menu, confirmation, assistant) reste
            # « en cours » jusqu'au délai de sa vue — jusqu'à 300 s dans le bot. À
            # 120 s, ces attentes normales levaient « appel bloqué » en production
            # (utility, verification, ai : 132-142 s mesurés les 09-10/10/2026).
            stuck_call_seconds=330,
        )
        self._module_supervisor_task: asyncio.Task | None = None
        self.tree.on_error = self.on_app_command_error
        self._cooldown_bucket = commands.CooldownMapping.from_cooldown(
            config.GLOBAL_COOLDOWN_RATE, config.GLOBAL_COOLDOWN_PER, commands.BucketType.user
        )
        self.prefix_cache: dict[int, str] = {}
        self.prefix_cache_refreshed: dict[int, float] = {}
        self.blacklist_cache: dict[int, str] = {}
        self._usage_presence_index = 0

    def _refresh_module_health(self) -> dict:
        return self.module_runtime.refresh()

    async def reload_runtime_module(self, name: str) -> dict:
        return await self.module_runtime.reload(name)

    async def recover_missing_module(self, name: str) -> dict:
        return await self.module_runtime.recover_missing(name)

    async def stop_runtime_module(self, name: str) -> dict:
        return await self.module_runtime.stop(name)

    async def refresh_usage_presence(self) -> None:
        """Publie le statut FR/EN courant avec des compteurs réels."""
        text = rotating_presence_text(self.guilds, self._usage_presence_index)
        await self.change_presence(activity=discord.CustomActivity(name=text))
        logger.info("Statut Discord actualisé : %s", text)

    @tasks.loop(seconds=30)
    async def rotate_usage_presence(self) -> None:
        """Alterne le même statut détaillé entre français et anglais toutes les 30 secondes."""
        self._usage_presence_index = (self._usage_presence_index + 1) % 2
        try:
            await self.refresh_usage_presence()
        except Exception:
            logger.exception("Rotation du statut Discord impossible")

    @rotate_usage_presence.before_loop
    async def _before_rotate_usage_presence(self) -> None:
        await self.wait_until_ready()
        # Le premier statut est déjà publié par on_ready.
        await asyncio.sleep(30)

    def _prune_redundant_commands(self) -> list[str]:
        removed_names: list[str] = []
        for requested_name in sorted(PRUNED_COMMANDS):
            command = self.get_command(requested_name)
            if command is None:
                continue

            root_name = command.root_parent.name if command.root_parent else command.name
            removed = self.remove_command(root_name)
            if removed is None:
                continue
            removed_names.append(root_name)

            app_command = getattr(removed, "app_command", None)
            app_name = getattr(app_command, "name", None)
            if app_name and self.tree.get_command(app_name):
                self.tree.remove_command(app_name)

        logger.info(
            "Nettoyage des commandes : %s commande(s) redondante(s) retirée(s) — %s",
            len(removed_names),
            ", ".join(sorted(removed_names)) or "aucune",
        )
        return removed_names

    async def close(self):
        if self.rotate_usage_presence.is_running():
            self.rotate_usage_presence.cancel()
        task = self._module_supervisor_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await super().close()

    async def setup_hook(self):
        _log_discord_data_access_readiness()
        await self.db.connect()
        logger.info("Base de données connectée.")

        try:
            level_count = await self.db.fetchone("SELECT COUNT(*) AS n FROM levels")
            economy_count = await self.db.fetchone("SELECT COUNT(*) AS n FROM economy")
            logger.info(
                "Diagnostic de la base de données (chemin : %s) — %s profil(s) de niveau, "
                "%s compte(s) d'économie déjà enregistrés. Si ce nombre retombe à 0 après "
                "chaque redéploiement Railway, c'est qu'AUCUN volume persistant n'est monté "
                "sur le chemin de la base : voir Settings du service -> Volumes sur Railway.",
                config.DATABASE_PATH,
                level_count["n"] if level_count else 0,
                economy_count["n"] if economy_count else 0,
            )
        except Exception:
            logger.warning("Diagnostic de persistance de la base impossible :\n" + traceback.format_exc())

        rows = await self.db.blacklist_list()
        self.blacklist_cache = {r["user_id"]: (r["reason"] or "Aucune raison fournie") for r in rows}

        from cogs.slash_command_budget import install as _install_slash_command_budget

        _install_slash_command_budget(self)

        policy_problems = validate_policy(EXTENSIONS)
        if policy_problems:
            logger.error(
                "Politique modules incohérente : %s",
                " | ".join(policy_problems),
            )

        loaded_extensions: list[str] = []
        failed_extensions: list[dict[str, str]] = []
        extension_boot_started = asyncio.get_running_loop().time()
        for ext in EXTENSIONS:
            boot_elapsed = asyncio.get_running_loop().time() - extension_boot_started
            if boot_elapsed >= MODULE_BOOT_BUDGET_SECONDS:
                exc = TimeoutError("BootBudgetExceeded")
                self.module_kernel.begin(ext, operation="boot-budget")
                self.module_kernel.failed(ext, exc)
                failed_extensions.append({
                    "name": ext,
                    "error": "BootBudgetExceeded",
                })
                logger.error(
                    "Module différé : budget global de boot %.0fs dépassé — %s sera récupéré après démarrage.",
                    MODULE_BOOT_BUDGET_SECONDS,
                    ext,
                )
                continue
            blockers = self.module_kernel.blockers(ext)
            if blockers:
                self.module_kernel.blocked(ext, blockers)
                logger.warning(
                    "Module différé : %s attend %s",
                    ext,
                    ", ".join(blockers),
                )
                continue

            self.module_kernel.begin(ext)
            try:
                await asyncio.wait_for(
                    self.load_extension(ext),
                    timeout=MODULE_LOAD_TIMEOUT_SECONDS,
                )
                self.module_kernel.loaded(ext)
                loaded_extensions.append(ext)
                logger.info("Module chargé : %s", ext)
            except Exception as exc:
                self.module_kernel.failed(ext, exc)
                failed_extensions.append({
                    "name": ext,
                    "error": type(exc).__name__,
                })
                logger.error("Échec du chargement du module %s :\n%s", ext, traceback.format_exc())

        self._sentrix_extension_health = self._refresh_module_health()
        critical_failed = list(self._sentrix_extension_health["critical_failed"])
        if critical_failed:
            logger.critical(
                "Démarrage dégradé : %s extension(s) critique(s) absente(s) — %s. "
                "Le healthcheck restera en échec tant que ces modules ne chargent pas.",
                len(critical_failed),
                ", ".join(critical_failed),
            )
        elif failed_extensions:
            logger.warning(
                "Démarrage partiellement dégradé : %s extension(s) optionnelle(s) en échec, "
                "aucune extension critique touchée.",
                len(failed_extensions),
            )
        else:
            logger.info(
                "Santé extensions : %s/%s chargées, toutes les extensions critiques sont actives.",
                len(loaded_extensions),
                len(EXTENSIONS),
            )

        # Le bouton d'import doit etre ajoute apres les dernieres couches /setup,
        # pour ne pas etre ecrase par les installateurs de rendu existants.
        try:
            from cogs.economy_import import install_for_bot as install_economy_import
            install_economy_import(self)
        except Exception:
            logger.error("Installation import economie impossible :\n%s", traceback.format_exc())

        # Inventaire comparatif sans accès au code ni aux données de bots tiers.
        try:
            from cogs.feature_comparison import install_for_bot as install_feature_comparison
            install_feature_comparison(self)
        except Exception:
            logger.error("Installation du comparateur de bots impossible :\\n%s", traceback.format_exc())

        self._prune_redundant_commands()
        self._audit_command_permissions()

        # 09/11/2026 : temps passé par chaque écouteur on_message, journalisé toutes
        # les 10 min (préparation du regroupement des 35 écouteurs).
        try:
            from utils import mesure_ecouteurs

            mesure_ecouteurs.installer(self)
        except Exception:
            logger.warning("Mesure des écouteurs indisponible :\n" + traceback.format_exc())

        # 10/11/2026 : liste des fichiers jamais chargés en production (avant tout
        # nettoyage du dépôt : on ne supprime que ce que la production n'utilise pas).
        try:
            from utils import modules_charges

            modules_charges.installer(self)
        except Exception:
            logger.warning("Constat des fichiers chargés indisponible :\n" + traceback.format_exc())

        if self._module_supervisor_task is None or self._module_supervisor_task.done():
            self._module_supervisor_task = asyncio.create_task(
                self.module_supervisor.run(self),
                name="sentrix-module-supervisor",
            )

        try:
            from cogs.tickets import TicketControlView
            self.add_view(TicketControlView())
            tickets_cog = self.get_cog("Tickets")
            if tickets_cog:
                panels_restored = await tickets_cog.restore_panel_views()
                ticket_cmd_count = len([c for c in self.commands if c.cog_name == "Tickets"])
                logger.info(
                    "Cog Tickets : chargé — %s commande(s) tickets, %s panel(s) actif(s) restauré(s) en vue persistante.",
                    ticket_cmd_count, panels_restored,
                )
            else:
                logger.error("Cog Tickets introuvable après le chargement des extensions — les commandes de tickets ne fonctionneront pas.")
        except Exception:
            logger.warning("Impossible d'enregistrer les vues de tickets :\n" + traceback.format_exc())

        try:
            from cogs.verification import VerifyView
            self.add_view(VerifyView())
        except Exception:
            logger.warning("Impossible d'enregistrer la vue de vérification.")

        try:
            from cogs.events import GiveawayView
            self.add_view(GiveawayView())
        except Exception:
            logger.warning("Impossible d'enregistrer la vue de giveaway.")

        try:
            from cogs.configuration import SetupNavButton
            self.add_dynamic_items(SetupNavButton)
        except Exception:
            logger.warning("Impossible d'enregistrer les boutons de /setup :\n" + traceback.format_exc())

        # Étoiles de notation envoyées en DM après la fermeture d'un ticket (RatingView) :
        # même mécanisme que SetupNavButton, custom_id encodant la note ET l'ID du ticket.
        try:
            from cogs.tickets import TicketRatingButton
            self.add_dynamic_items(TicketRatingButton)
        except Exception:
            logger.warning("Impossible d'enregistrer les boutons de notation tickets :\n" + traceback.format_exc())

        # Boutons persistants des logs : ID et copie d'invitation.
        try:
            from utils.log_service import RevealIdButton, RevealInviteButton
            from cogs.log_history_center import PremiumLogAction
            self.add_dynamic_items(RevealIdButton, RevealInviteButton, PremiumLogAction)
        except Exception:
            logger.warning("Impossible d'enregistrer les boutons de logs :\n" + traceback.format_exc())

        # « Supprimer le salon » du message de fermeture. Ce bouton-ci survit
        # obligatoirement au redémarrage : quand la suppression est manuelle, il
        # est le SEUL moyen de supprimer le ticket depuis Discord. S'il cessait
        # de répondre après un redéploiement, les salons fermés s'accumuleraient
        # sans que personne ne puisse rien y faire.
        try:
            from services.tickets import BoutonRouvrirTicket, BoutonSupprimerTicket
            self.add_dynamic_items(BoutonRouvrirTicket, BoutonSupprimerTicket)
        except Exception:
            logger.warning("Impossible d'enregistrer les boutons persistants de ticket fermé :\n" + traceback.format_exc())

        self.add_check(self.global_blacklist_check)
        self.add_check(self.global_cooldown_check)
        self.add_check(prefix_gate)
        # Le comptage des appels en vol, lui, ne suit que les exécutions réelles.
        self.before_invoke(prefix_enter)
        # cogs/permission_guard.py::install() s'enregistre désormais lui-même dès
        # qu'il réaffecte self.global_permission_check (docs/core-v2-audit-
        # technical-debt.md, §6) — ne l'ajouter ici qu'en repli, si cette extension
        # n'a jamais chargé, pour ne jamais laisser aucune commande préfixée sans
        # aucun garde de permission.
        if not getattr(self.global_permission_check, "_sentrix_permission_guard", False):
            self.add_check(self.global_permission_check)


        # Corrige la cause structurelle commune : quand un wrapper remplace
        # command.callback après la construction d'une HybridCommand, discord.py garde
        # une ancienne référence dans app_command._callback. On réaligne tout juste
        # avant le sync global afin que / et + exécutent exactement le même callback.
        try:
            from cogs.hybrid_callback_resync import (
                install_guard as _install_sanction_identity_guard,
                resync as _resync_hybrid_callbacks,
            )

            _resync_hybrid_callbacks(self)
            # Le resync ci-dessus ne passe qu'une fois. Tout module qui refait
            # `command.callback = wrapper` APRÈS réintroduit la divergence pour le chemin
            # slash, sans erreur ni log. Ce garde vérifie l'identité réelle du code des 7
            # commandes de sanction avant chaque exécution, sur + comme sur /, et réaligne
            # au passage un app_command divergent : appliquer la mauvaise sanction à un
            # membre est irréversible.
            _install_sanction_identity_guard(self)
        except Exception:
            logger.warning(
                "Resynchronisation callback slash/préfixe impossible :\n" + traceback.format_exc()
            )

        # Core V2, Phase 3 (docs/core-v2-plan.md) : deuxième passage du nettoyeur de
        # décorateurs d'autorisation redondants, APRÈS que les 48 extensions (main.py
        # + railway_boot.py) soient toutes chargées. Le premier passage
        # (cogs/permission_guard.py::install(), déclenché par finalize_runtime() au
        # chargement de cogs.visual_experience_v5) ne voit que les commandes déjà
        # enregistrées à CE moment-là — toute extension ajoutée après par
        # railway_boot.py (cogs.sentrix_plus, cogs.sentrix_ultimate, etc.) n'était
        # donc jamais balayée. C'est la cause racine confirmée d'un vrai bug
        # (docs/core-v2-audit-technical-debt.md §1) : un décorateur local
        # @has_guild_permissions oublié sur /sentrixpro empêchait un rôle
        # explicitement autorisé via Setup d'accéder à la commande, malgré la
        # décision correcte d'utils/access_matrix.py. La fonction est idempotente
        # (ne retire que ce qui reste réellement présent) : ce second appel ne
        # change rien pour tout ce que le premier passage a déjà nettoyé.
        try:
            from cogs.permission_guard import _strip_redundant_local_checks

            removed_late = _strip_redundant_local_checks(self)
            if removed_late:
                logger.warning(
                    "Second balayage des décorateurs redondants (post-boot complet) : "
                    "%s check(s) retiré(s) sur des extensions chargées tardivement.",
                    removed_late,
                )
        except Exception:
            logger.warning(
                "Second balayage des décorateurs redondants impossible :\n" + traceback.format_exc()
            )

        # docs/core-v2-audit-technical-debt.md §5 : le second passage ci-dessus ne
        # couvre que permission_guard. cogs/command_hardening_v41.py::_audit_registry
        # (détection "dangerous_public" / "unknown_policy", consommée par
        # web/health_runtime_v45.py pour le diagnostic santé) n'a, elle, jamais reçu
        # de second passage : elle ne tournait qu'une fois, via finalize_runtime() au
        # chargement de cogs.visual_experience_v5, donc AVANT les 21 extensions
        # tardives de railway_boot.py — exactement le même trou temporel qui causait
        # le Bug #1 (§1) sur /sentrixpro. Un futur bug de même forme (une commande
        # destructive déclarée publique) dans l'une de ces 21 extensions restait donc
        # invisible à ce diagnostic. _audit_registry ne fait que recalculer et
        # journaliser un rapport (aucune mutation de commande) : un second appel est
        # sans risque et ne fait que rafraîchir bot._sentrix_command_audit avec la
        # liste complète des 51 extensions.
        try:
            from cogs.command_hardening_v41 import _audit_registry as _audit_command_registry_v41

            _audit_command_registry_v41(self)
        except Exception:
            logger.warning(
                "Second audit du registre de commandes (V41, post-boot complet) impossible :\n"
                + traceback.format_exc()
            )

        try:
            from cogs.permission_guard import apply_slash_default_permissions

            poses = apply_slash_default_permissions(self)
            if poses:
                logger.info(
                    "Affichage slash complete avant synchronisation : %s commande(s).",
                    poses,
                )
        except Exception:
            logger.warning(
                "Alignement final de l'affichage slash impossible :\n" + traceback.format_exc()
            )

        try:
            gated_slash = install_app_gates(self)
            if gated_slash:
                logger.info(
                    "Micro-kernel : garde de disponibilité installée sur %s commande(s) slash.",
                    gated_slash,
                )
        except Exception:
            logger.warning(
                "Installation des gardes de disponibilité slash impossible :\n"
                + traceback.format_exc()
            )

        from utils import cluster as _cluster

        if not _cluster.is_primary_cluster():
            # Le catalogue « / » est global à l'application : un seul processus le publie.
            logger.info("Commandes slash : synchronisation laissée au cluster 0 (cluster %s).",
                        _cluster.cluster_id())
        else:
            try:
                synced = await self.tree.sync()
                logger.info(f"{len(synced)} commandes slash synchronisées globalement.")

                # Phase 12 : ne pas confondre le tree local avec ce que Discord vient
                # réellement d'accepter. tree.sync() renvoie les AppCommand distantes ;
                # on compare donc les deux surfaces et on conserve le rapport pour le
                # diagnostic runtime/dashboard.
                from utils.discord_command_publish_audit import audit_published_commands

                publish_audit = audit_published_commands(self.tree, synced)
                self._sentrix_discord_publish_audit = publish_audit
                logger.info(
                    "Audit slash Discord post-sync : local=%s distant=%s manquantes=%s inattendues=%s.",
                    len(publish_audit.local_paths),
                    len(publish_audit.remote_paths),
                    len(publish_audit.missing_paths),
                    len(publish_audit.unexpected_paths),
                )
                if publish_audit.music_paths:
                    logger.info(
                        "Discord slash /music publié : %s",
                        ", ".join(f"/{path}" for path in publish_audit.music_paths),
                    )
                else:
                    logger.error(
                        "Audit slash Discord : /music absent de la surface renvoyée par sync()."
                    )
                if publish_audit.legacy_music_paths:
                    logger.error(
                        "Audit slash Discord : ancienne surface française /musique encore publiée : %s",
                        ", ".join(f"/{path}" for path in publish_audit.legacy_music_paths),
                    )
                if publish_audit.help_paths:
                    logger.info(
                        "Discord slash /help publié : %s",
                        ", ".join(f"/{path}" for path in publish_audit.help_paths),
                    )
                else:
                    logger.error(
                        "Audit slash Discord : /help absent de la surface renvoyée par sync()."
                    )
                if publish_audit.legacy_help_paths:
                    logger.error(
                        "Audit slash Discord : ancienne surface française /aide encore publiée : %s",
                        ", ".join(f"/{path}" for path in publish_audit.legacy_help_paths),
                    )
                if publish_audit.missing_paths or publish_audit.unexpected_paths:
                    logger.warning(
                        "Écart tree local/distant après sync : manquantes=%s | inattendues=%s",
                        ", ".join(publish_audit.missing_paths[:20]) or "aucune",
                        ", ".join(publish_audit.unexpected_paths[:20]) or "aucune",
                    )
            except Exception as exc:
                # Arrêt pendant la synchro (redéploiement, bail HA repris) : la
                # connexion HTTP est fermée sous ses pieds. Ce n'est pas un échec
                # du catalogue — l'instance qui reprend le publie (26/10 19:04).
                if sync_interrompue_par_arret(self, exc):
                    logger.info("Synchronisation slash interrompue par l'arrêt de l'instance : reprise par la suivante.")
                else:
                    logger.error(f"Échec de la synchronisation des commandes slash :\n{traceback.format_exc()}")

        asyncio.create_task(start_dashboard(self))

    def _audit_command_permissions(self) -> None:
        registered = {command.name.lower() for command in self.commands}
        unknown = sorted(registered - access_matrix.KNOWN_COMMANDS)
        if unknown:
            logger.warning(
                "Sécurité : %s commande(s) non classée(s), accès administrateur appliqué "
                "par défaut — %s",
                len(unknown),
                ", ".join(unknown),
            )
        else:
            logger.info(
                "Sécurité : %s commande(s) classée(s), aucune commande sans politique d'accès.",
                len(registered),
            )

    async def _has_manager_access(self, ctx: commands.Context, category: str) -> bool:
        if await is_verified_bot_owner(ctx):
            return True
        if not isinstance(ctx.author, discord.Member) or ctx.guild is None:
            return False
        if ctx.author.guild_permissions.administrator:
            return True
        if not await self.db.is_bot_manager(ctx.guild.id, ctx.author.id):
            return False
        return await self.db.has_manager_permission(ctx.guild.id, ctx.author.id, category)

    async def global_permission_check(self, ctx: commands.Context) -> bool:
        command = ctx.command
        if command is None:
            return True
        root = command.root_parent or command
        decision = await access_matrix.evaluate(
            self,
            command_name=root.name,
            author=ctx.author,
            guild=ctx.guild,
        )
        if decision.allowed:
            return True
        raise BotPermissionError(decision.message)

    async def _is_extra_bot_creator(self, user_id: int) -> bool:
        try:
            return await self.db.is_bot_creator(user_id)
        except Exception:
            logger.exception("is_bot_creator indisponible pour user=%s ; traité comme non-créateur.", user_id)
            return False

    async def global_blacklist_check(self, ctx: commands.Context) -> bool:
        if ctx.author.id == PRIMARY_CREATOR_ID or ctx.author.id in config.OWNER_IDS:
            return True
        if await self._is_extra_bot_creator(ctx.author.id):
            return True
        reason = self.blacklist_cache.get(ctx.author.id)
        if reason is not None:
            raise BotBlacklistedError(reason)
        return True

    async def global_cooldown_check(self, ctx: commands.Context) -> bool:
        if ctx.author.id == PRIMARY_CREATOR_ID or ctx.author.id in config.OWNER_IDS:
            return True
        if await self._is_extra_bot_creator(ctx.author.id):
            return True
        bucket = self._cooldown_bucket.get_bucket(ctx.message if not ctx.interaction else ctx)
        if bucket is None:
            return True
        retry_after = bucket.update_rate_limit()
        if retry_after:
            raise commands.CommandOnCooldown(bucket, retry_after, commands.BucketType.user)
        return True

    def _displayable_currency_symbol(self, symbol: str) -> str:
        from cogs.setup_v2_core import displayable_currency_symbol

        return displayable_currency_symbol(self, symbol)

    async def get_context(self, message, *, cls=SentriXContext):
        ctx = await super().get_context(message, cls=cls)
        if ctx.command is None and ctx.guild is not None and ctx.invoked_with:
            row = await self.db.get_alias(ctx.guild.id, ctx.invoked_with.lower())
            if row:
                real_command = self.get_command(row["command_name"])
                if real_command:
                    ctx.command = real_command
        return ctx

    async def on_error(self, event_method: str, *args, **kwargs):
        exc_type, exc, tb = sys.exc_info()
        module_name = module_from_traceback(
            tb,
            known=self.module_kernel.contains,
        )
        if (
            module_name
            and exc is not None
            and is_technical_failure(exc)
        ):
            self.module_kernel.record_runtime_error(module_name, exc)
            self._refresh_module_health()
            logger.error(
                "Erreur listener attribuée au module %s (event=%s, type=%s).",
                module_name,
                event_method,
                type(exc).__name__,
                exc_info=(exc_type, exc, tb),
            )
            return

        logger.error(
            "Erreur listener Discord non attribuée ou attendue (event=%s).",
            event_method,
            exc_info=(exc_type, exc, tb) if exc is not None else None,
        )

    async def on_ready(self):
        logger.info(f"Connecté en tant que {self.user} (ID: {self.user.id})")
        logger.info(f"Présent sur {len(self.guilds)} serveur(s).")

        if not getattr(self, "_persistence_check_done", False):
            self._persistence_check_done = True
            try:
                if self.guilds:
                    guild_config_count = await self.db.fetchone("SELECT COUNT(*) AS n FROM guild_config")
                    known_guilds = guild_config_count["n"] if guild_config_count else 0
                    if known_guilds == 0:
                        warning_text = (
                            f"⚠️ SentriX est présent sur {len(self.guilds)} serveur(s) mais AUCUNE "
                            "configuration n'existe en base (table guild_config vide). C'est le signe "
                            "typique d'un redéploiement Railway SANS volume persistant : le fichier "
                            f"SQLite ({config.DATABASE_PATH}) repart de zéro à chaque redémarrage, et "
                            "toutes les données (niveaux, économie, avertissements, logs configurés...) "
                            "sont perdues silencieusement. Pour corriger définitivement : dans Railway, "
                            "Settings du service → Volumes → ajouter un volume monté sur le dossier "
                            "contenant la base, puis vérifier que DATABASE_PATH pointe bien dedans."
                        )
                        logger.warning(warning_text)
                        owner_ids = set(getattr(config, "OWNER_IDS", []))
                        owner_ids.update(await self.db.list_bot_creator_ids())
                        for owner_id in owner_ids:
                            try:
                                owner = await self.fetch_user(owner_id)
                                await owner.send(embed=embeds.warning(warning_text))
                            except (discord.HTTPException, discord.Forbidden):
                                pass
            except Exception:
                logger.warning("Vérification de persistance (on_ready) impossible :\n" + traceback.format_exc())

        await self.refresh_usage_presence()
        if not self.rotate_usage_presence.is_running():
            self.rotate_usage_presence.start()
        embeds.set_footer_icon(self.user.display_avatar.url)

        saved_footer = await self.db.get_setting("footer_text")
        if saved_footer:
            embeds.set_footer_text(saved_footer)
        saved_color = await self.db.get_setting("brand_color")
        if saved_color:
            try:
                embeds.set_brand_color(int(saved_color))
            except ValueError:
                pass

        for guild in self.guilds:
            await self.db.ensure_guild(guild.id)

    async def on_guild_join(self, guild: discord.Guild):
        await self.db.ensure_guild(guild.id)
        logger.info(f"Bot ajouté au serveur : {guild.name} ({guild.id})")
        await self.refresh_usage_presence()

    async def on_guild_remove(self, guild: discord.Guild):
        logger.info(f"Bot retiré du serveur : {guild.name} ({guild.id})")
        await self.refresh_usage_presence()

    async def on_command_completion(self, ctx: commands.Context):
        if ctx.guild:
            asyncio.create_task(self._log_command(ctx))

    async def _log_command(self, ctx: commands.Context):
        try:
            await self.db.execute(
                "INSERT INTO command_logs (guild_id, user_id, command_name, timestamp) VALUES (?, ?, ?, strftime('%s','now'))",
                (ctx.guild.id, ctx.author.id, ctx.command.qualified_name),
            )
        except Exception:
            pass

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        error = getattr(error, "original", error)
        from cogs.command_channel_gate import CommandChannelBlocked

        if isinstance(error, (CommandChannelBlocked, commands.CommandNotFound)):
            return

        if isinstance(error, BotPermissionError):
            return await ctx.send(f"Permission manquante : `{error.message}`.")

        if isinstance(error, BotBlacklistedError):
            return await ctx.send("Tu ne peux pas utiliser SentriX actuellement.")

        if isinstance(error, ModuleTemporarilyUnavailable):
            return await ctx.send("Cette fonction est temporairement indisponible. Merci de réessayer.")

        if isinstance(error, commands.CommandOnCooldown):
            return await ctx.send(
                f"Réessaie dans `{cooldown_text(error.retry_after)}`."
            )

        if isinstance(error, commands.MissingPermissions):
            perms = format_permissions(error.missing_permissions)
            return await ctx.send(f"Permission(s) manquante(s) : `{perms}`.")

        if isinstance(error, commands.BotMissingPermissions):
            perms = format_permissions(error.missing_permissions)
            return await ctx.send(f"SentriX n'a pas la permission : `{perms}`.")

        if isinstance(error, commands.UserNotFound):
            return await ctx.send(f"Utilisateur introuvable : `{error.argument}`.")

        if isinstance(error, commands.MemberNotFound):
            return await ctx.send(f"Membre introuvable : `{error.argument}`.")

        if isinstance(error, commands.ChannelNotFound):
            return await ctx.send(f"Salon introuvable : `{error.argument}`.")

        if isinstance(error, commands.RoleNotFound):
            return await ctx.send(f"Rôle introuvable : `{error.argument}`.")

        if isinstance(error, commands.MissingRequiredArgument):
            try:
                from utils.command_setup_prompt import offer_setup_for_missing_argument

                if await offer_setup_for_missing_argument(ctx, error):
                    return
            except Exception:
                logger.exception(
                    "Mini-setup d'arguments indisponible pour +%s.",
                    getattr(getattr(ctx, "command", None), "qualified_name", "commande"),
                )

            usage = command_usage(ctx)
            text = f"Il manque `{error.param.name}`."
            if usage:
                text += f" Utilise `{usage}`."
            return await ctx.send(text)

        if isinstance(error, commands.BadArgument):
            usage = command_usage(ctx)
            if usage:
                return await ctx.send(f"Valeur invalide. Utilise `{usage}`.")
            return await ctx.send("Valeur invalide. Vérifie puis réessaie.")

        if isinstance(error, discord.Forbidden):
            return await ctx.send("SentriX n'a pas la permission nécessaire pour faire ça.")

        if isinstance(error, commands.CheckFailure):
            return await ctx.send("Tu n'as pas la permission d'utiliser cette commande.")

        logger.error(
            "Erreur non gérée | cog=%s commande=%s guild=%s user=%s | %s: %s",
            getattr(getattr(ctx, "cog", None), "qualified_name", None)
            or getattr(getattr(ctx.command, "callback", None), "__module__", "?"),
            getattr(ctx.command, "qualified_name", ctx.command),
            getattr(ctx.guild, "id", None),
            getattr(ctx.author, "id", None),
            type(error).__name__,
            str(error)[:300],
            exc_info=(type(error), error, error.__traceback__),
        )
        try:
            await ctx.send("Une erreur est survenue. Merci de réessayer.")
        except discord.HTTPException:
            logger.warning(
                "Impossible d'envoyer la réponse d'erreur pour la commande %s.",
                getattr(ctx.command, "qualified_name", ctx.command),
            )

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ):
        original = getattr(error, "original", error)
        kernel = getattr(self, "module_kernel", None)
        module_name = app_command_module(getattr(interaction, "command", None))
        if module_name and kernel is not None and hasattr(kernel, "exit_runtime"):
            # Même clé qu'à l'entrée (core.module_gate) : sans elle, on
            # refermerait l'invocation la plus ancienne, pas celle qui échoue.
            try:
                from core.module_gate import cle_dinvocation

                kernel.exit_runtime(module_name, cle_dinvocation(interaction))
            except Exception:
                kernel.exit_runtime(module_name)

        if isinstance(original, BotPermissionError):
            message = f"Permission manquante : `{original.message}`."
        elif isinstance(original, BotBlacklistedError):
            message = "Tu ne peux pas utiliser SentriX actuellement."
        elif isinstance(original, AppModuleTemporarilyUnavailable) or isinstance(
            error, AppModuleTemporarilyUnavailable
        ):
            message = "Cette fonction est temporairement indisponible. Merci de réessayer."
        elif isinstance(error, discord.app_commands.CommandOnCooldown):
            message = f"Réessaie dans `{cooldown_text(error.retry_after)}`."
        elif isinstance(error, discord.app_commands.MissingPermissions):
            perms = format_permissions(error.missing_permissions)
            message = f"Permission(s) manquante(s) : `{perms}`."
        elif isinstance(error, discord.app_commands.BotMissingPermissions):
            perms = format_permissions(error.missing_permissions)
            message = f"SentriX n'a pas la permission : `{perms}`."
        elif isinstance(
            error,
            (
                discord.app_commands.TransformerError,
                discord.app_commands.CommandSignatureMismatch,
            ),
        ):
            message = "Valeur invalide. Vérifie puis réessaie."
        elif isinstance(original, discord.Forbidden):
            message = "SentriX n'a pas la permission nécessaire pour faire ça."
        elif isinstance(error, discord.app_commands.CheckFailure):
            message = "Tu n'as pas la permission d'utiliser cette commande."
        else:
            command_name = (
                interaction.command.qualified_name
                if interaction.command
                else "inconnue"
            )
            logger.error(
                "Erreur non gérée | slash=%s module=%s guild=%s user=%s | %s: %s",
                command_name,
                getattr(
                    getattr(interaction.command, "callback", None),
                    "__module__",
                    "?",
                ),
                getattr(interaction.guild, "id", None),
                getattr(interaction.user, "id", None),
                type(original).__name__,
                str(original)[:300],
                exc_info=(type(original), original, original.__traceback__),
            )
            message = "Une erreur est survenue. Merci de réessayer."

        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            logger.warning(
                "Impossible d'envoyer la réponse d'erreur de l'interaction %s.",
                interaction.id,
            )



async def main():
    bot = BotAllInOne()
    async with bot:
        await bot.start(config.DISCORD_TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Arrêt du bot.")

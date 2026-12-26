"""Surface canonique des commandes SentriX.

Les fonctionnalités historiques restent chargées pour compatibilité, mais l'aide et les
commandes slash n'exposent que la surface directe décidée. Les anciens réglages fusionnés
restent utilisables en préfixe + par les habitués, tout en étant masqués de +help.
"""
from __future__ import annotations

import logging
from discord.ext import commands

logger = logging.getLogger("bot.command-catalog-cleanup")
_INSTALLED = False

GAME_COMMANDS = frozenset({
    "rps", "guess-number", "trivia", "tictactoe", "hangman", "math-quiz",
    "blackjack", "slots", "coinflip", "dice", "luckyroll", "highlow", "memory",
    "reaction", "scramble", "wordgame", "emojiquiz", "colorquiz", "fasttype", "minesweeper",
    "duel", "connect4", "numberduel", "reactionduel", "quizduel", "triviastart",
    "wordrace", "reactionevent", "guessrace", "mathrace", "lastmessage",
    "emoji-race", "adventure", "dungeon", "mining", "fishing", "treasure",
    "hunt", "explore", "bomb", "target", "archery", "ghost", "sequence", "lava", "rocket", "safe", "dragon", "zombie", "ice", "potion", "race", "detective", "crown", "collec", "gamehistory", "gameprofile", "gamestats", "gametop",
    "dailygames",
})

NORMAL_DIRECT_COMMANDS = frozenset({
    "help", "setup", "ping", "avatar", "userinfo", "afk", 
    "ban", "unban", "kick", "mute", "unmute", "warn", "warnings", "modview", "clear",
    "snipe", "editsnipe",
    "lock", "unlock", "clearwarnings", "slowmode", "nickname",
    "giverole", "removerole",
    "security", "antiraid", "antinuke", "panic", "syncbl",
    # Les treize bascules AutoMod, et non deux. Mesuré sur le bot booté le
    # 2026-09-25 : seules antiraid et antinuke étaient classées ici, donc seules
    # elles échappaient au « hidden = True » générique d'apply_surface() et à
    # l'éligibilité slash de command_hybrid_slash_restore_v3. Les onze autres
    # existaient, fonctionnaient, et n'étaient visibles nulle part — ni dans
    # +help, ni sous /securite automod, qui n'exposait qu'une feuille sur
    # vingt-cinq. Un propriétaire de serveur ne pouvait activer l'anti-spam
    # qu'en connaissant déjà le nom exact de la commande. Même correction que
    # l'audit du 2026-09-09 sur tickets/logs/notifications, qui avait laissé
    # cette famille de côté.
    "antispam", "antilink", "antilink-strict", "antiinvite", "antimention",
    "anticaps", "antiemoji", "antiscam", "antibot", "antiaccount",
    # Pas +automod-status : elle appartient à SECURITY_MERGED_COMMANDS, fusionnée
    # dans /setup, et tools/user_acceptance_audit.py exige qu'elle reste masquée.
    # Je l'avais ajoutée par symétrie ; le contrat avait raison, pas moi — c'est
    # aussi pourquoi elle n'a jamais eu de feuille slash.
    # Pas "chat-reset" ni "leaderboard-money" : main.EXACT_DUPLICATE_COMMANDS les
    # supprime au démarrage comme doublons exacts de +ai et +economyleaderboard.
    # Les annoncer ici promettait une commande visible et éligible au slash que le
    # boot venait d'effacer — la même contradiction que +setprefix, mais dans
    # l'autre sens : ici la suppression est juste, c'est l'annonce qui était fausse.
    "sentrix", "image", "ai-translate",
    "balance", "daily", "work", "pay", "inventory", "banque",
    "economyleaderboard",
    "level", "stats", "set-xp", "add-xp", "set-level-role", "remove-level-role",
    "reset-levels",
    # 10/11/2026 : /classement réunit niveaux, messages, vocal, invitations et
    # économie dans un seul écran à menu. Les classements existaient déjà mais
    # éparpillés, et la production dit que personne ne les trouvait.
    "classement",
    "ticket", "giveaway", "giveaway-reroll",
    # Le nouveau moteur expose pause/skip/stop sous le groupe /music. Seul +play
    # reste volontairement une commande directe pour compatibilité rapide.
    "play",
}) | GAME_COMMANDS

# Commandes admin encore découvrables. Les commandes owner privées (blacklist globale,
# sync global et wipe serveur) restent chargées/permissionnées mais ne sont plus montrées
# dans +help : elles ne doivent pas apparaître dans la surface administrative publique.
ADMIN_DIRECT_COMMANDS = frozenset({
    "setstatus", "status-rotate", "footer", "theme", "set-bot",
    "bot-servers", "bot-leave", "roleall", "massrole", "hackban",
})

PRIVATE_OWNER_COMMANDS = frozenset({
    "bl", "blinfo", "unbl", "editbl", "sync", "syncguild", "wipe-server",
})

# Commandes explicitement retirées du bot à la demande du produit. Elles ne doivent
# rester ni en préfixe, ni en slash, ni être réinjectées par les couches de restauration.
EXPLICITLY_REMOVED_COMMANDS = frozenset({
    "blacklist-add", "blacklist-users",
    # Ancien alias du profil retiré : +stats est la surface préfixe canonique et
    # la carte profil vit dans la surface slash/dashboard.
    "me",
})

# Nouveau système transverse : visible dans +help sans le classer dans les anciennes
# commandes admin « + uniquement ». Le budget slash décide séparément quelles racines
# peuvent être publiées sans dépasser la limite Discord de 100 commandes globales.
PROOF_VISIBLE_COMMANDS = frozenset({
    "proof", "proofstatus", "proofsetup", "proofexample", "proofexample-remove",
    "proofexamples", "proofpanel", "proofreset",
})

PURE_DUPLICATE_COMMANDS = frozenset({
    "rank", "buyrole", "ask", "chat", "embed-create", "latency", "levelroles",
    # raccourci texte de +info role (/serverinfo est, lui, une racine slash canonique V110)
    "roleinfo",
})

SETUP_MERGED_COMMANDS = frozenset({
    "config-view", "config-reset", "create-logs", "logsetup", "logs-status",
    "designsetup", "welcome-config", "shopsetup", "aisetup",
    "setwelcomechannel", "setwelcomemessage", "setgoodbyechannel",
    "setgoodbyemessage", "setlogchannel", "setticketlogchannel", "setwarnrole",
    "setannouncechannel", "setgiveawaychannel", "setsuggestchannel",
    "setlevelchannel", "setautorole", "createrole", "verify-setup", "verify-panel",
    "rolepanel", "rolepanel-refresh", "reactionrole-add", "reactionrole-remove",
    "reactionrole-list", "repconfig", "repadd", "repremove", "represet",
    "statsconfig", "addbonusinvites", "removebonusinvites", "invitebonushistory",
    "embedconfig", "set-nickname", "alias",
})

TICKET_MERGED_COMMANDS = frozenset({
    "ticketsetup", "ticketpanel", "ticketpanel-toggle", "tickettype", "ticketform",
    "ticketconfig", "ticketlogs", "ticketlimit", "ticketautoclose",
    "ticket-reopen", "tickettranscript", "ticketstats",
})

GIVEAWAY_MERGED_COMMANDS = frozenset({
    "giveaway-create", "giveaway-end", "giveaway-cancel",
    "giveaway-blacklist", "giveaway-unblacklist", "giveaway-list",
})

SECURITY_MERGED_COMMANDS = frozenset({
    "antinuke-whitelist-add", "antinuke-whitelist-list",
    "antinuke-whitelist-remove", "automod-exempt-role-add",
    "automod-exempt-role-remove", "automod-history", "automod-status",
    "security-check", "security-level", "security-repair",
    "whitelist-domain", "unwhitelist-domain", "blacklist-list",
    "blacklist-remove", "blacklist-user", "unblacklist-user",
    "permission-audit", "server-backup", "server-restore", "unsyncbl",
    "role-snapshot", "role-restore", "lockdown-server", "unlock-server",
})

LOW_VALUE_HIDDEN_COMMANDS = frozenset({
    "aidiag", "diagnostic", "bot-status", "command-stats", "levelcheck",
    "levelrepair", "weekly", "rewrite", "shop", "resume", "queue", "profile",
    # Ajoutées le 23/10/2026 après mesure sur la production : les trois
    # DERNIÈRES commandes encore visibles en préfixe sans route « / » et
    # jamais utilisées depuis le début des journaux d'usage.
    #
    # Masquées, pas supprimées. Elles fonctionnent, et `market` ouvre toute
    # une famille (market-buy, market-sell, market-find…) : la retirer serait
    # retirer une fonctionnalité entière, pas faire le ménage. Masquer les
    # sort de l'aide sans rien casser, et ça se défait en une ligne le jour
    # où l'une d'elles trouve son public.
    "challenges", "market", "systemstatus",
})

MERGED_COMMANDS = (
    SETUP_MERGED_COMMANDS
    | TICKET_MERGED_COMMANDS
    | GIVEAWAY_MERGED_COMMANDS
    | SECURITY_MERGED_COMMANDS
    | LOW_VALUE_HIDDEN_COMMANDS
)

# Commandes réelles, sans remplaçant fonctionnel, tombées dans le filet générique
# "hidden=True" d'apply_surface() faute d'être explicitement classées quelque part —
# confirmé par audit (2026-09-09) sur les familles tickets/logs/notifications/server/
# économie/niveaux/emoji : ce ne sont pas des doublons "fusionnés" dans /setup (ceux-là
# restent dans MERGED_COMMANDS), juste des commandes qu'aucune liste ne réclamait. On
# ne les ajoute PAS à NORMAL_DIRECT_COMMANDS (qui contrôle aussi la restauration
# slash par command_hybrid_slash_restore_v3.py).
#
# Correction du 2026-09-26 : « sans toucher au budget slash » était faux. Mesuré
# sur la chaîne v8, démasquer une commande suffit à ce que la couche de surface
# l'expose aussi en slash — le second lot d'orphelines a fait passer les racines
# de 69 à 71 et les feuilles de 262 à 295. Ce n'est pas un problème tant qu'on
# reste loin des 100 racines de Discord, mais il faut le mesurer avant d'ajouter.
# +logs et +level-roles en sont sorties le 2026-09-26 : main les supprime au boot
# (COMMANDS_REPLACED_BY_SETUP) et elles n'existent donc jamais au runtime. +logs se
# décrit elle-même comme « l'ancienne interface interne ; utilisez +logsetup ».
# Annoncer dans l'aide une commande volontairement retirée est exactement le
# « vieux nom obsolète affiché » qu'il faut éviter.
HELP_VISIBLE_EXTRA_COMMANDS = frozenset({
    # Réglages historiques toujours utilisables et recherchables dans +help,
    # mais pas des commandes métiers de la surface directe principale.
    "setprefix", "setmodrole", "resetnick",
    # Interrupteurs de système, 2026-09-26. cogs/feature_systems.py écrit noir
    # sur blanc que « les interrupteurs doivent TOUJOURS rester accessibles aux
    # administrateurs, sinon +level-system off bloquerait lui-même
    # +level-system on et rendrait la désactivation irréversible sans modifier
    # la base à la main ». Ils étaient pourtant masqués et classés nulle part :
    # un administrateur qui coupait les niveaux ne pouvait plus les rallumer
    # sans connaître le nom exact de la commande. Ce ne sont pas des commandes
    # publiques — la vérification de permission reste entière — seulement des
    # commandes qu'on doit pouvoir retrouver dans +help.
    "level-system", "economy-system", "test-events",

    # Deuxième lot d'orphelines, 2026-09-26. Le lot du 2026-09-09 en avait
    # rattrapé trente-quatre ; il en restait 108 chargées, masquées et classées
    # nulle part, dont 47 que main.PUBLIC_COMMANDS déclare pourtant publiques.
    # La politique de permissions disait « tout le monde peut s'en servir » et
    # la surface répondait « invisible » : +poll, +remind, +translate, +invites,
    # +leaderboard-levels fonctionnaient sans qu'on puisse les découvrir.
    # Retenues ici : publiques, réellement chargées, avec une description et un
    # cog, et non supprimées au démarrage. Aucune n'entre dans
    # NORMAL_DIRECT_COMMANDS, mais les démasquer expose quand même 33 feuilles
    # slash et 2 racines de plus : mesuré, 71 racines sur les 100 permises.
    "ai", "botinfo", "changelog", "channelinfo", "choose",
    "code", "correct", "event-join", "event-leave", "event-list",
    "explain", "fact-check", "feedback", "image-prompt", "improve",
    "info", "invite-leaderboard", "invited-by", "invites", "leaderboard-levels",
    "membercount", "music", "permissions", "poll", "remind",
    "reminder-cancel", "reminder-list", "report-bug", "roll", "sentrixpro",
    "serverinfo", "suggest", "summarize", "tournament-join", "tournament-list",
    "translate", "weather",
    # +ticketsetup ouvre le hub de config tickets (panels/types/formulaires/logs...) —
    # /setup ne fait qu'auto-créer UN panel "Support" par défaut
    # (setup_ticket_autoconfig_v72.py) ; un serveur voulant plusieurs types de tickets
    # n'avait aucun chemin découvrable. Les sous-commandes du hub (ticketpanel,
    # tickettype...) restent masquées, atteignables via ses boutons.
    "ticketsetup",
    # Logs/notifications/serveur : seules commandes réelles pour ces réglages,
    # jamais fusionnées dans /setup contrairement à leurs voisines (logsetup,
    # create-logs, automod-status...).
    "notifs-ping", "notifs-list", "notifs-remove",
    "logevent", "logsearch",
    "server-audit", "server-health", "server-growth", "server-managed",
    # Économie/niveaux : commandes membres et admin de base, masquées par accident
    # (buy/sell/gamble sans leur propre commande "shop"/"economy" visible, weekly
    # traité différemment de daily/work sans raison documentée).
    "economy", "rob", "buy", "sell", "gamble", "deposit", "withdraw",
    "give-money", "reset-economy", "shoppanel", "shoprole", "shop", "weekly",
    "set-bio", "rep", "reputation", "repleaderboard", "rephistory",
    "voice-time", 
    # Émojis : aucun chemin de découverte sans les connaître déjà par cœur.
    "addemoji", "deleteemoji", "emoji-list", "emogi",
})
# 26/12/2026, accord de Jayden : l'aide montre moins de commandes. Celles-ci restent
# utilisables en +nom, mais sortent de l'aide : elles se règlent dans /setup, ou ne
# servent qu'à la technique. Prioritaire sur toutes les listes ci-dessus.
HIDDEN_FROM_HELP = frozenset({
    "antibot", "antilink", "antiraid", "antiscam", "antispam", "economy-system",
    "reset-economy", "setprefix", "emogi", "giveaway-reroll", "test-events",
})
INTENTIONALLY_REMOVED_COMMANDS = PURE_DUPLICATE_COMMANDS | EXPLICITLY_REMOVED_COMMANDS
CONFIRMED_DUPLICATE_COMMANDS = PURE_DUPLICATE_COMMANDS
RESTORED_COMMANDS = NORMAL_DIRECT_COMMANDS | PROOF_VISIBLE_COMMANDS
LOW_VALUE_REMOVED_COMMANDS = LOW_VALUE_HIDDEN_COMMANDS

MERGED_COMMAND_TARGETS: dict[str, str] = {
    **{name: "setup" for name in SETUP_MERGED_COMMANDS},
    **{name: "ticket" for name in TICKET_MERGED_COMMANDS},
    **{name: "giveaway" for name in GIVEAWAY_MERGED_COMMANDS},
    **{name: "security" for name in SECURITY_MERGED_COMMANDS},
}

SHORT_COMMAND_NAMES: dict[str, str] = {
    "permission-audit": "perms",
    "quarantine": "quar",
    "unquarantine": "unquar",
    "role-snapshot": "rolesave",
    "role-restore": "roleload",
    "server-backup": "backup",
    "server-restore": "restore",
    "lockdown-server": "lockdown",
    "unlock-server": "unlockdown",
}
KEEP_AS_IS = frozenset({
    "antiaccount", "antibot", "anticaps", "antiemoji", "antiinvite", "antilink",
    "antimention", "antinuke", "antiraid", "antiscam", "antispam", "bl",
})


def _install_short_command_names() -> None:
    try:
        from . import common_command_names
    except Exception:
        logger.exception("Impossible de charger le moteur de noms courts SentriX.")
        return
    common_command_names.PREFERRED_COMMAND_NAMES.update(SHORT_COMMAND_NAMES)
    common_command_names.PROTECTED_NAMES.update({"bl", "nick"})


def _catalog_root_sources() -> frozenset[str]:
    """Commandes racines publiées par utils/slash_catalog.py, la source unique du « / »."""
    try:
        from utils import slash_catalog
    except (ImportError, ModuleNotFoundError):
        return frozenset()
    return frozenset(
        entry.source.casefold() for entry in slash_catalog.CATALOG if " " not in entry.source
    )


def apply_surface(bot: commands.Bot) -> None:
    """Rend visibles uniquement les commandes directes, sans casser les anciennes +."""
    direct = NORMAL_DIRECT_COMMANDS | ADMIN_DIRECT_COMMANDS | PROOF_VISIBLE_COMMANDS | HELP_VISIBLE_EXTRA_COMMANDS
    # Une commande publiée en « / » par le catalogue doit aussi être visible dans
    # l'aide : sinon les deux surfaces se contredisent. C'est ce qui masquait
    # +tempban et +case, alors que /tempban et /case étaient publiées.
    catalogue = _catalog_root_sources()
    direct = direct | catalogue
    for command in bot.commands:
        name = command.name.casefold()
        if name in EXPLICITLY_REMOVED_COMMANDS or name in HIDDEN_FROM_HELP:
            command.hidden = True
        elif name in PRIVATE_OWNER_COMMANDS:
            command.hidden = True
        # 28/10/2026 (passage à 100 % « / ») : une commande fusionnée que le
        # catalogue publie explicitement (/tickets reopen, /protection blacklist…)
        # doit rester visible, sinon le catalogue la saute et le « / » n'existe pas.
        elif (name in MERGED_COMMAND_TARGETS and name not in HELP_VISIBLE_EXTRA_COMMANDS
              and name not in catalogue):
            # Les anciennes routes fusionnées restent exécutables avec +nom,
            # mais leur présence dans le catalogue slash ne doit pas les
            # réafficher par erreur dans +help.
            command.hidden = True
        elif name in direct:
            command.hidden = False
        elif name in PURE_DUPLICATE_COMMANDS:
            continue
        else:
            command.hidden = True

    # Préserver les commandes préfixées tout en respectant le plafond de 100
    # racines slash sur la surface intermédiaire utilisée par les audits.
    # /afk reste directement accessible, comme demandé.
    try:
        from discord import app_commands
        import discord
        tree = bot.tree
        roots = tree.get_commands(guild=None, type=discord.AppCommandType.chat_input)
        if len(roots) > 100:
            weather = tree.get_command("weather", type=discord.AppCommandType.chat_input)
            if weather is not None:
                tree.remove_command("weather", type=discord.AppCommandType.chat_input)
                logger.info("Surface intermédiaire : /weather masquée, +weather conservée.")
        roots = tree.get_commands(guild=None, type=discord.AppCommandType.chat_input)
        if len(roots) > 100:
            translation = tree.get_command("translate", type=discord.AppCommandType.chat_input)
            group = next((tree.get_command(name, type=discord.AppCommandType.chat_input)
                          for name in ("utility", "user")
                          if isinstance(tree.get_command(name, type=discord.AppCommandType.chat_input), app_commands.Group)
                          and len(tree.get_command(name, type=discord.AppCommandType.chat_input).commands) < 25
                          and tree.get_command(name, type=discord.AppCommandType.chat_input).get_command("translate") is None), None)
            if isinstance(translation, app_commands.Command) and group is not None:
                tree.remove_command("translate", type=discord.AppCommandType.chat_input)
                try:
                    group.add_command(translation)
                except Exception:
                    tree.add_command(translation)
                    logger.exception("Impossible de regrouper /translate.")
                else:
                    logger.info("Surface intermédiaire : /translate déplacée sous /%s.", group.name)
    except Exception:
        logger.exception("Normalisation des racines slash ignorée ; les commandes préfixées sont préservées.")

    help_command = bot.get_command("help")
    if help_command is not None:
        help_command.hidden = False
        command_checks = getattr(help_command, "checks", None)
        if isinstance(command_checks, list):
            command_checks.clear()
        app = getattr(help_command, "app_command", None)
        app_checks = getattr(app, "checks", None)
        if isinstance(app_checks, list):
            app_checks.clear()


def install(bot: commands.Bot) -> None:
    """Installe la politique puis la réapplique après chaque chargement de cog."""
    global _INSTALLED
    import main

    if not _INSTALLED:
        main.COMMANDS_REPLACED_BY_SETUP = frozenset()
        main.EXACT_DUPLICATE_COMMANDS = PURE_DUPLICATE_COMMANDS
        main.PRUNED_COMMANDS = PURE_DUPLICATE_COMMANDS | EXPLICITLY_REMOVED_COMMANDS
        main.PUBLIC_COMMANDS = main.PUBLIC_COMMANDS | {"help", "ticket", "giveaway"}
        main.KNOWN_PERMISSION_COMMANDS = (
            main.PUBLIC_COMMANDS
            | main.OWNER_ONLY_COMMANDS
            | main.CUSTOM_PERMISSION_COMMANDS
            | frozenset(main.DISCORD_PERMISSION_COMMANDS)
            | frozenset().union(*main.CATEGORY_COMMANDS.values())
            | {"giveaway", "ticket", "security", "panic"}
        )
        _install_short_command_names()
        _INSTALLED = True

    apply_surface(bot)
    logger.info(
        "Surface SentriX : %s commandes directes normales, %s admin visibles, %s owner privées, %s proof, %s jeux; "
        "anciennes commandes fusionnées conservées en + mais masquées.",
        len(NORMAL_DIRECT_COMMANDS), len(ADMIN_DIRECT_COMMANDS), len(PRIVATE_OWNER_COMMANDS),
        len(PROOF_VISIBLE_COMMANDS), len(GAME_COMMANDS),
    )

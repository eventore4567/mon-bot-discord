"""Langue par serveur pour les noms de commandes et les interfaces principales SentriX.

Objectifs :
- aucun doublon de commande dans +help : les traductions sont des alias du MEME objet commande ;
- choix Francais / English a l'arrivee du bot, puis modifiable dans +setup ;
- +help affiche uniquement les noms correspondant a la langue du serveur ;
- les anciens alias francais ajoutes globalement sont retires du registre visible ;
- les noms internes restent inchanges pour ne casser ni permissions, ni base, ni slash.

Limite Discord : un nom de commande slash est enregistre au niveau de l'application et ne
peut pas changer dynamiquement selon un reglage propre a chaque serveur. Le choix de langue
pilote donc les commandes prefixees (+), +help, +setup et les surfaces de demarrage. Les
slash continuent d'utiliser leurs noms publies par Discord.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from typing import Iterable

import discord
from discord.ext import commands

from utils import embeds
from utils import sentrix_panels as panels

logger = logging.getLogger("bot.language-runtime")

LANG_FR = "fr"
LANG_EN = "en"
DEFAULT_LANGUAGE = LANG_FR
_VALID_LANGUAGES = {LANG_FR, LANG_EN}

# Commandes dont une traduction automatique mot-a-mot serait peu naturelle.
EN_COMMAND_NAMES = {
    "bl": "blacklist",
    "blinfo": "blacklist-info",
    "unbl": "unblacklist",
    "editbl": "edit-blacklist",
    "rps": "rock-paper-scissors",
    "aidiag": "ai-diagnostic",
    "aisetup": "ai-setup",
    "banque": "bank",
    "suivi-bot": "bot-tracker",
    "serveur": "server",
}

FR_COMMAND_NAMES = {
    "help": "aide",
    "avatar": "avatar",
    "userinfo": "infos-utilisateur",
    "channelinfo": "infos-salon",
    "membercount": "membres",
    "poll": "sondage",
    "remind": "rappel",
    "reminder-list": "rappels",
    "reminder-cancel": "annuler-rappel",
    "translate": "traduire",
    "weather": "meteo",
    "suggest": "suggestion",
    "report-bug": "signaler-bug",
    "afk": "absent",
    "roll": "lancer-de",
    "choose": "choisir",
    "ai": "ia",
    "summarize": "resumer",
    "image-prompt": "prompt-image",
    "explain": "expliquer",
    "rewrite": "reformuler",
    "fact-check": "verifier-fait",
    "improve": "ameliorer",
    "correct": "corriger",
    "ai-translate": "traduire-ia",
    "balance": "solde",
    "economy": "economie",
    "daily": "quotidien",
    "weekly": "hebdomadaire",
    "work": "travailler",
    "rob": "voler",
    "pay": "payer",
    "economyleaderboard": "classement-argent",
    "shop": "boutique",
    "buy": "acheter",
    "inventory": "inventaire",
    "sell": "vendre",
    "gamble": "parier",
    "deposit": "deposer",
    "withdraw": "retirer",
    "stats": "statistiques",
    "level": "niveau",
    "leaderboard-levels": "classement-niveaux",
    "profile": "profil",
    "set-bio": "definir-bio",
    "repleaderboard": "classement-reputation",
    "voice-time": "temps-vocal",
    "rps": "pierre-feuille-ciseaux",
    "guess-number": "deviner-nombre",
    "tictactoe": "morpion",
    "hangman": "pendu",
    "math-quiz": "quiz-maths",
    "join": "rejoindre-vocal",
    "leave": "quitter-vocal",
    "play": "jouer",
    "resume": "reprendre",
    "skip": "suivant",
    "stop": "arreter",
    "queue": "file",
    "nowplaying": "en-cours",
    "loop": "boucle",
    "shuffle": "melanger",
    "remove-from-queue": "retirer-file",
    "clear-queue": "vider-file",
    "playlist-save": "sauvegarder-playlist",
    "playlist-load": "charger-playlist",
    "giveaway-list": "concours",
    "giveaway-create": "creer-concours",
    "giveaway-end": "terminer-concours",
    "giveaway-reroll": "retirer-gagnant",
    "giveaway-cancel": "annuler-concours",
    "event-join": "rejoindre-evenement",
    "event-leave": "quitter-evenement",
    "event-list": "evenements",
    "event-create": "creer-evenement",
    "event-cancel": "annuler-evenement",
    "tournament-join": "rejoindre-tournoi",
    "tournament-list": "tournois",
    "tournament-create": "creer-tournoi",
    "tournament-start": "demarrer-tournoi",
    "invite-leaderboard": "classement-invitations",
    "invited-by": "invite-par",
    "ban": "bannir",
    "tempban": "bannir-temporairement",
    "unban": "debannir",
    "kick": "expulser",
    "mute": "rendre-muet",
    "unmute": "retirer-muet",
    "warn": "avertir",
    "unwarn": "retirer-avertissement",
    "warnings": "avertissements",
    "clearwarnings": "effacer-avertissements",
    "case": "dossier",
    "modhistory": "historique-moderation",
    "quarantine": "quarantaine",
    "unquarantine": "retirer-quarantaine",
    "clear": "effacer-messages",
    "slowmode": "mode-lent",
    "lock": "verrouiller",
    "unlock": "deverrouiller",
    "hide": "cacher",
    "show": "afficher",
    "nickname": "surnom",
    "resetnick": "reinitialiser-surnom",
    "disconnect": "deconnecter",
    "giverole": "donner-role",
    "removerole": "retirer-role",
    "permission-audit": "audit-permissions",
    "security-check": "verifier-securite",
    "security-level": "niveau-securite",
    "server-backup": "sauvegarder-serveur",
    "server-restore": "restaurer-serveur",
    "setup": "configurer",
    "config-view": "voir-configuration",
    "config-reset": "reinitialiser-configuration",
    "create-server": "creer-serveur",
    "delete-channel": "supprimer-salon",
    "logs-status": "etat-logs",
    "logsetup": "configurer-logs",
    "create-logs": "creer-logs",
    "rolepanel": "panneau-roles",
    "rolepanel-refresh": "actualiser-roles",
    "verify-panel": "panneau-verification",
    "embed": "embed",
    "announce": "annoncer",
    "designsetup": "design",
    "bot-status": "etat-bot",
    "server-growth": "croissance-serveur",
    "command-stats": "statistiques-commandes",
    "diagnostic": "diagnostic",
    "bl": "liste-noire",
    "blinfo": "infos-liste-noire",
    "unbl": "retirer-liste-noire",
    "editbl": "modifier-liste-noire",
    "sync": "synchroniser",
    "syncguild": "synchroniser-serveur",
    "setstatus": "definir-statut",
    "status-rotate": "rotation-statut",
    "bot-servers": "serveurs-bot",
    "bot-leave": "quitter-serveur",
    "suivi-bot": "suivi-bot",
}

FR_TOKEN_MAP = {
    "set": "definir", "add": "ajouter", "remove": "retirer", "delete": "supprimer",
    "clear": "effacer", "create": "creer", "reset": "reinitialiser", "list": "liste",
    "status": "etat", "server": "serveur", "channel": "salon", "channels": "salons",
    "member": "membre", "members": "membres", "user": "utilisateur", "users": "utilisateurs",
    "role": "role", "roles": "roles", "welcome": "bienvenue", "goodbye": "depart",
    "message": "message", "messages": "messages", "level": "niveau", "levels": "niveaux",
    "suggest": "suggestion", "announce": "annonce", "ticket": "ticket", "tickets": "tickets",
    "form": "formulaire", "limit": "limite", "close": "fermer", "security": "securite",
    "backup": "sauvegarde", "restore": "restaurer", "whitelist": "liste-blanche",
    "blacklist": "liste-noire", "history": "historique", "permission": "permission",
    "permissions": "permissions", "economy": "economie", "money": "argent", "shop": "boutique",
    "profile": "profil", "voice": "vocal", "time": "temps", "game": "jeu", "games": "jeux",
    "guess": "deviner", "number": "nombre", "math": "maths", "play": "jouer", "queue": "file",
    "playlist": "playlist", "save": "sauvegarder", "load": "charger", "event": "evenement",
    "tournament": "tournoi", "invite": "invitation", "invites": "invitations",
    "notification": "notification", "notifications": "notifications", "help": "aide",
    "translate": "traduire", "weather": "meteo", "poll": "sondage", "reminder": "rappel",
    "cancel": "annuler", "info": "infos", "config": "configuration", "check": "verifier",
    "enable": "activer", "disable": "desactiver", "ignore": "ignorer", "unignore": "ne-plus-ignorer",
    "lockdown": "verrouillage", "unlock": "deverrouiller", "domain": "domaine",
}

EN_TOKEN_MAP = {
    "serveur": "server", "salon": "channel", "salons": "channels", "membre": "member",
    "membres": "members", "utilisateur": "user", "utilisateurs": "users", "niveau": "level",
    "niveaux": "levels", "banque": "bank", "securite": "security", "bienvenue": "welcome",
    "depart": "goodbye", "evenement": "event", "tournoi": "tournament", "vocal": "voice",
    "temps": "time", "historique": "history", "configuration": "config", "statistiques": "stats",
}

CATEGORY_I18N = {
    "ai": ("Intelligence artificielle", "Artificial intelligence"),
    "information": ("Informations", "Information"),
    "utility": ("Outils pratiques", "Utilities"),
    "economy": ("Economie et boutique", "Economy & shop"),
    "levels": ("Niveaux et reputation", "Levels & reputation"),
    "games": ("Mini-jeux", "Mini-games"),
    "music": ("Musique", "Music"),
    "events": ("Concours et evenements", "Giveaways & events"),
    "social": ("Invitations et notifications", "Invites & notifications"),
    "tickets": ("Tickets et support", "Tickets & support"),
    "sanctions": ("Sanctions et dossiers", "Sanctions & cases"),
    "moderation": ("Moderation du serveur", "Server moderation"),
    "security": ("AutoMod et securite", "AutoMod & security"),
    "configuration": ("Configuration et logs", "Configuration & logs"),
    "server": ("Serveur et structure", "Server & structure"),
    "roles": ("Roles et verification", "Roles & verification"),
    "embeds": ("Embeds, annonces et design", "Embeds, announcements & design"),
    "stats": ("Statistiques et diagnostic", "Statistics & diagnostics"),
    "owner": ("Proprietaire du bot", "Bot owner"),
    "other": ("Autres commandes", "Other commands"),
}

EN_SUMMARY = {
    "help": "Show the command center and detailed command help.",
    "setup": "Open the server configuration center.",
    "ban": "Ban a member from the server.", "tempban": "Temporarily ban a member.",
    "unban": "Unban a user.", "kick": "Kick a member from the server.",
    "mute": "Temporarily restrict a member from speaking.", "unmute": "Remove a member timeout.",
    "warn": "Add a warning to a member.", "warnings": "Show a member's warnings.",
    "clear": "Delete several messages from the current channel.",
    "ticket": "Open a support ticket.", "ticketsetup": "Configure the ticket system.",
    "balance": "Show your current balance.", "shop": "Open the server shop.",
    "daily": "Claim the daily reward.", "weekly": "Claim the weekly reward.",
    "level": "Show your current level and XP.", "profile": "Show your community profile.",
    "play": "Play music in your voice channel.", "queue": "Show the music queue.",
    "poll": "Create a Discord poll.", "weather": "Show the weather for a location.",
    "translate": "Translate text into another language.",
    "ai": "Talk with SentriX AI.", "sentrix": "Ask SentriX a question.",
    "image": "Generate an image from a prompt.",
    "bl": "Block a user from using SentriX globally.",
}

PARAM_FR = {
    "member": "membre", "membre": "membre", "user": "utilisateur", "utilisateur": "utilisateur",
    "role": "role", "channel": "salon", "salon": "salon", "reason": "raison", "raison": "raison",
    "duration": "duree", "duree": "duree", "amount": "montant", "montant": "montant",
    "text": "texte", "texte": "texte", "message": "message", "level": "niveau", "niveau": "niveau",
    "command": "commande", "commande": "commande", "name": "nom", "nom": "nom", "query": "recherche",
}
PARAM_EN = {
    "membre": "member", "member": "member", "utilisateur": "user", "user": "user",
    "role": "role", "salon": "channel", "channel": "channel", "raison": "reason", "reason": "reason",
    "duree": "duration", "duration": "duration", "montant": "amount", "amount": "amount",
    "texte": "text", "text": "text", "message": "message", "niveau": "level", "level": "level",
    "commande": "command", "command": "command", "nom": "name", "name": "name", "recherche": "query",
}

SETUP_EN_REPLACEMENTS = (
    ("Centre de configuration SentriX", "SentriX Configuration Center"),
    ("Configuration SentriX", "SentriX Configuration"),
    ("État des fonctionnalités", "Feature status"),
    ("Statut des fonctionnalités", "Feature status"),
    ("Actives (", "Enabled ("),
    ("Désactivées (", "Disabled ("),
    ("À terminer (", "Needs setup ("),
    ("Que veux-tu configurer ?", "What would you like to configure?"),
    ("Que souhaitez-vous configurer ?", "What would you like to configure?"),
    ("Choisir un module ou une fonction…", "Choose a module or feature…"),
    ("Choisir un module ou une fonction...", "Choose a module or feature..."),
    ("Langue du serveur", "Server language"),
    ("Disable cette catégorie", "Disable this category"),
    ("Désactiver cette catégorie", "Disable this category"),
    ("Activer cette catégorie", "Enable this category"),
    ("Chaque choix ouvre les réglages du module ; aucun changement sans action.",
     "Choose a module to view its settings. Nothing changes without confirmation."),
    ("modules actifs", "modules enabled"),
    ("Règlement et vérification", "Rules and verification"),
    ("Créer un embed", "Create an embed"),
    ("Commandes personnalisées", "Custom commands"),
    ("Messages enregistrés", "Saved messages"),
    ("Messages programmés", "Scheduled messages"),
    ("Préfixes officiels et personnalisés, séparés", "Separate official and custom prefixes"),
    ("Français ou English", "French or English"),
    ("Centre de controle", "Control Center"), ("Centre de contrôle", "Control Center"),
    ("Base du serveur", "Server basics"), ("Roles automatiques", "Automatic roles"),
    ("Rôles automatiques", "Automatic roles"), ("Tickets & support", "Tickets & support"),
    ("Salons utiles", "Useful channels"), ("Niveaux & recompenses", "Levels & rewards"),
    ("Niveaux & récompenses", "Levels & rewards"), ("Logs & surveillance", "Logs & monitoring"),
    ("Acces administrateurs", "Administrator access"), ("Accès administrateurs", "Administrator access"),
    ("Protection AutoMod", "AutoMod protection"), ("Verification finale", "Final check"),
    ("Vérification finale", "Final check"), ("Etat de la configuration", "Configuration status"),
    ("État de la configuration", "Configuration status"), ("A faire maintenant", "Next actions"),
    ("À faire maintenant", "Next actions"), ("Comment l'utiliser", "How to use it"),
    ("Ce que tu regles ici", "What you configure here"), ("Ce que tu règles ici", "What you configure here"),
    ("Conseil", "Tip"), ("Resume", "Summary"), ("Résumé", "Summary"),
    ("Historique", "History"), ("Fermer", "Close"), ("Ouvrir le dashboard web", "Open web dashboard"),
    ("Tout est enregistre", "Everything is saved"), ("Tout est enregistré", "Everything is saved"),
    ("Modifications en attente", "Unsaved changes"), ("Serveur", "Server"),
    ("Choisis ce que tu veux configurer", "Choose what you want to configure"),
    ("Selectionne une option", "Select an option"), ("Sélectionne une option", "Select an option"),
    ("Configure", "Configure"), ("configurer", "configure"), ("reglages", "settings"), ("réglages", "settings"),
    # ("serveur"/"membres"/"rôles") RETIRÉES : mots de PROSE, ils n'apparaissent
    # qu'à l'intérieur de phrases. Elles produisaient 36 mélanges mesurés, du type
    # « Ce server n'a aucun émoji personnalisé ». Les formes capitalisées restent :
    # ce sont de vraies étiquettes de champ.
    ("roles", "roles"),     )


# Traductions de surface communes. Elles restent ciblées sur le texte d'interface
# SentriX ; blocs de code, URLs et mentions Discord sont protégés.
SURFACE_EN_REPLACEMENTS = (
    # ------------------------------------------------------------------ 04/11/2026
    # Filtres du setup Sécurité (cogs/setup_control_center.AUTOMOD) : traduits mot à
    # mot ils donnaient « Anti-recent account », « Detection of mass member » et
    # laissaient « Anti-lien », « Anti-insultes » en français. Libellés ENTIERS d'abord.
    ("Détection de suppressions massives de membres", "Mass member removal detection"),
    ("Analyse des comportements suspects", "Suspicious behaviour analysis"),
    ("Protection du lien personnalisé", "Vanity link protection"),
    ("Filtre des nouvelles arrivées", "New arrivals filter"),
    ("Permissions dangereuses", "Dangerous permissions"),
    ("Anti-compte récent", "Anti new account"),
    ("Anti-majuscules", "Anti-caps"),
    ("Anti-invitation", "Anti-invite"),
    ("Anti-insultes", "Anti-insults"),
    ("Anti-lien", "Anti-link"),
    ("Cochez ou décochez les protections voulues.", "Tick or untick the protections you want."),
    ("### Modifier les filtres", "### Edit filters"),
    # ------------------------------------------------------------------ 23/10/2026
    # Cartes de sanction (utils/moderation_feedback.py). EN PREMIER, et avant
    # ("Bannissement", "Ban") plus bas : la traduction est une substitution de
    # sous-chaînes, donc la règle courte gagnait et produisait du franglais —
    # mesuré « Bannissement effectué » → « Ban effectué », « Action de
    # modération effectuée » → « Action de modération completed ».
    #
    # Les marqueurs gras font partie de l'ancre : ils rendent ces fragments
    # impossibles à confondre avec le texte d'un membre, ce qui autorise des
    # ancres courtes comme « Motif » sans mordre dans une donnée utilisateur.
    # 24/11/2026 : la confirmation tient en une phrase, coupée par la mention
    # du membre ; les fragments longs passent avant les courts.
    (" a été banni par identifiant.", " was banned by ID."),
    (" a été banni pour ", " was banned for "),
    (" a été banni.", " was banned."),
    (" a été débanni.", " was unbanned."),
    (" a été expulsé.", " was kicked."),
    (" est réduit au silence pour ", " is muted for "),
    (" est réduit au silence.", " is muted."),
    (" peut de nouveau parler.", " can speak again."),
    (" a reçu un avertissement.", " received a warning."),
    (" Motif : ", " Reason: "),
    ("Action effectuée sur ", "Action completed on "),
    ("❌ Impossible : ce membre a un rôle au-dessus de celui de SentriX.",
     "❌ Not possible: this member's role is above SentriX's."),
    ("❌ Impossible : ce rôle est au-dessus de celui de SentriX.",
     "❌ Not possible: this role is above SentriX's."),
    ("❌ Impossible : ce membre a un rôle égal ou supérieur au vôtre.",
     "❌ Not possible: this member's role is equal to or above yours."),
    ("**🚪 Expulsion effectuée**", "**🚪 Member kicked**"),
    ("**🔨 Bannissement effectué**", "**🔨 Member banned**"),
    ("**⏳ Bannissement temporaire effectué**", "**⏳ Member temporarily banned**"),
    ("**🔨 Bannissement par identifiant**", "**🔨 Banned by ID**"),
    ("**🔇 Timeout appliqué**", "**🔇 Timeout applied**"),
    ("**🔊 Timeout retiré**", "**🔊 Timeout removed**"),
    ("**⚠️ Avertissement enregistré**", "**⚠️ Warning recorded**"),
    ("**🔓 Bannissement levé**", "**🔓 Ban lifted**"),
    ("**🛡️ Action de modération effectuée**", "**🛡️ Moderation action completed**"),
    # Carte colorée du 04/11/2026 : titres en « ### », signature « 🛡️ Par ».
    ("### 🚪 Expulsion effectuée", "### 🚪 Member kicked"),
    ("### 🔨 Bannissement effectué", "### 🔨 Member banned"),
    ("### ⏳ Bannissement temporaire effectué", "### ⏳ Member temporarily banned"),
    ("### 🔨 Bannissement par identifiant", "### 🔨 Banned by ID"),
    ("### 🔇 Timeout appliqué", "### 🔇 Timeout applied"),
    ("### 🔊 Timeout retiré", "### 🔊 Timeout removed"),
    ("### ⚠️ Avertissement enregistré", "### ⚠️ Warning recorded"),
    ("### 🔓 Bannissement levé", "### 🔓 Ban lifted"),
    ("### 🛡️ Action de modération effectuée", "### 🛡️ Moderation action completed"),
    ("🛡️ Par ", "🛡️ By "),
    ("**📝 Motif**", "**📝 Reason**"),
    ("**⏱️ Durée**", "**⏱️ Duration**"),
    # « Par » seul mordrait dans « Paris » ou « Partage » ; l'ancre inclut donc
    # le préfixe de ligne discrète. Elle s'arrête AVANT la mention : le garde
    # anti-données découpe le texte sur les mentions Discord, donc une ancre
    # qui chevauche « <@ » ne rencontre jamais son fragment.
    ("-# Par ", "-# By "),
    ("Dossier non enregistré", "Case not recorded"),
    ("Dossier #", "Case #"),
    # Connu de EXACT_EN, mais EXACT_EN ne s'applique qu'à une chaîne ENTIÈRE :
    # au milieu du bloc « Motif », la phrase restait française.
    ("Aucune raison fournie", "No reason given"),

    ("Commande introuvable. Merci de consulter les commandes avec /help.", "Unknown command. Use /help to view available commands."),
    ("Commande introuvable", "Unknown command"),
    ("Merci de consulter les commandes avec /help", "Use /help to view available commands"),
    ("Vous n'avez pas la permission nécessaire", "You do not have the required permission"),
    ("Vous n'avez pas accès à cette commande", "You do not have access to this command"),
    ("Permission Administrateur requise", "Administrator permission required"),
    ("Cette commande doit être utilisée dans un serveur", "This command must be used in a server"),
    ("Cette configuration doit être utilisée sur un serveur", "This configuration must be used in a server"),
    ("Cette configuration est réservée au propriétaire ou aux administrateurs du serveur", "This configuration is restricted to the server owner or administrators"),
    ("Discord a refusé cette action. Vérifiez les permissions du bot.", "Discord refused this action. Check the bot permissions."),
    ("Cette commande a rencontré un problème technique.", "This command encountered a technical problem."),
    ("Cette commande est en recharge. Réessayez dans", "This command is on cooldown. Try again in"),
    ("Permissions manquantes", "Missing permissions"),
    ("Permission manquante", "Missing permission"),
    ("Impossible de", "Unable to"),
    ("Réessayez dans", "Try again in"),
    ("Réessaie dans", "Try again in"),
    ("Réessayez", "Try again"),
    ("Réessaie", "Try again"),

    ("Vous êtes déjà vérifié", "You are already verified"),
    ("Aucun rôle de vérification n'est configuré sur ce serveur", "No verification role is configured on this server"),
    ("Règlement accepté", "Rules accepted"),
    ("Lis et accepte d'abord le règlement", "Read and accept the rules first"),
    ("Le règlement a changé ou n'a pas encore été accepté", "The rules changed or have not been accepted yet"),
    ("Le règlement a changé", "The rules changed"),
    ("Retourne dans", "Go back to"),
    ("puis recommence", "then start again"),
    ("Continue maintenant dans", "Continue now in"),
    ("Continue la vérification renforcée dans", "Continue reinforced verification in"),
    ("Vérification renforcée", "Reinforced verification"),
    ("Vérification & Honeypot", "Verification & Honeypot"),
    ("Portail & Honeypot", "Portal & Honeypot"),
    ("Portail de vérification", "Verification portal"),
    ("Rôle vérifié", "Verified role"),
    ("Rôle Vérifié", "Verified role"),
    ("Non vérifié", "Unverified"),
    ("Vérifié", "Verified"),
    ("Règlement du serveur", "Server rules"),
    ("Règlement & accès", "Rules & access"),
    ("Panneau du règlement", "Rules panel"),
    ("Panneau public", "Public panel"),
    ("Règlement", "Rules"),
    ("Règles du serveur", "Server rules"),
    ("Toute modification future invalidera automatiquement les anciennes acceptations.", "Any future change will automatically invalidate previous acceptances."),
    ("Ce système gère le **règlement** séparément de la vérification renforcée.", "This system manages the **rules** separately from reinforced verification."),
    ("Les membres acceptent d'abord la version actuelle des règles.", "Members first accept the current rules version."),
    ("Si la vérification renforcée est active", "If reinforced verification is enabled"),
    ("ils passent ensuite par son challenge avant de recevoir le rôle final.", "they then complete its challenge before receiving the final role."),
    ("Le CAPTCHA ci-dessous sert uniquement de solution simple quand la vérification renforcée est désactivée.", "The CAPTCHA below is only a simple fallback when reinforced verification is disabled."),
    ("Écrire / modifier le règlement", "Write / edit rules"),
    ("Configurer l'image", "Configure image"),
    ("Enregistrer et publier", "Save and publish"),
    ("Règlement enregistré dans le configurateur.", "Rules saved in the configurator."),
    ("Règlement enregistré et panneau publié dans", "Rules saved and panel published in"),
    ("Aucun règlement écrit pour le moment.", "No rules written yet."),
    ("Votre règlement", "Your rules"),
    ("Image du règlement", "Rules image"),
    ("Salon du règlement", "Rules channel"),
    ("Choisir le salon du règlement", "Choose the rules channel"),
    ("Choisir le rôle Vérifié", "Choose the Verified role"),
    ("Choisissez d'abord un salon textuel valide.", "Choose a valid text channel first."),
    ("Écrivez votre règlement avant de publier.", "Write your rules before publishing."),
    ("Rôle de vérification invalide", "Invalid verification role"),
    ("Le rôle de SentriX doit être placé au-dessus du rôle de vérification", "The SentriX role must be placed above the verification role"),
    ("SentriX n'a pas la permission", "SentriX does not have the permission"),
    ("SentriX ne peut pas modifier vos rôles", "SentriX cannot modify your roles"),
    ("La configuration des rôles est incomplète", "The role configuration is incomplete"),
    ("Votre accès n'est pas marqué comme étant en attente de vérification.", "Your access is not marked as pending verification."),
    ("Vous devez d'abord accepter les **règles Discord du serveur**.", "You must first accept the **Discord server rules**."),
    ("Votre compte Discord est trop récent pour la vérification automatique.", "Your Discord account is too new for automatic verification."),
    ("Attends encore", "Wait another"),
    ("avant de commencer la vérification", "before starting verification"),
    ("Trop de tentatives incorrectes", "Too many incorrect attempts"),
    ("Une vérification vient déjà d'être générée.", "A verification challenge was just generated."),
    ("Attendez quelques secondes.", "Wait a few seconds."),
    ("Étape 1/2 — challenge anti-automatisation", "Step 1/2 — anti-automation challenge"),
    ("Compte Discord", "Discord account"),
    ("règles Discord", "Discord rules"),
    ("Cliquez dans cet ordre", "Click in this order"),
    ("Ensuite SentriX ouvrira une seconde vérification avec un code unique et un calcul.", "SentriX will then open a second verification with a unique code and a math challenge."),
    ("Le challenge expire dans", "The challenge expires in"),
    ("Challenge expiré ou invalide.", "Challenge expired or invalid."),
    ("Recommencez depuis le panneau de vérification.", "Restart from the verification panel."),
    ("Code ou calcul incorrect.", "Incorrect code or calculation."),
    ("Recommence depuis **Commencer la vérification**.", "Restart from **Start verification**."),
    ("La vérification a été désactivée.", "Verification has been disabled."),
    ("Les règles Discord du serveur ne sont plus validées.", "The Discord server rules are no longer accepted."),
    ("Acceptez-les puis recommencez.", "Accept them and start again."),
    ("La session de vérification n'est plus cohérente.", "The verification session is no longer valid."),
    ("Votre compte est encore trop récent pour être validé.", "Your account is still too new to be verified."),
    ("Vous avez été vérifié avec succès", "You have been successfully verified"),
    ("Membre vérifié — contrôle renforcé réussi", "Member verified — reinforced checks passed"),
    ("Vérification refusée — compte trop récent", "Verification denied — account too new"),
    ("Commencer la vérification", "Start verification"),
    ("Activer / réparer", "Enable / repair"),
    ("Mode kick", "Kick mode"),
    ("Désactiver", "Disable"),
    ("Sanction du piège", "Honeypot sanction"),
    ("Ce système est séparé du règlement.", "This system is separate from the rules."),
    ("Les membres doivent d'abord accepter les règles", "Members must accept the rules first"),
    ("puis réussir ce challenge.", "then pass this challenge."),
    ("Activer / réparer peut créer les rôles/salons manquants uniquement après ton clic.", "Enable / repair can create missing roles/channels only after your click."),
    ("Au démarrage, SentriX ne crée plus de nouveaux salons automatiquement.", "On startup, SentriX no longer creates new channels automatically."),
    ("NE PAS ENVOYER DE MESSAGE DANS CE SALON", "DO NOT SEND MESSAGES IN THIS CHANNEL"),
    ("Ce salon sert à détecter les **comptes automatisés et spam-bots**.", "This channel detects **automated accounts and spam bots**."),
    ("Tout message envoyé ici peut entraîner", "Any message sent here may result in"),
    ("Pour accéder au serveur, termine la vérification dans", "To access the server, complete verification in"),

    ("Automatisations", "Automations"),
    ("Réactions automatiques", "Automatic reactions"),
    ("Règles des salons", "Channel rules"),
    ("Règles de salons", "Channel rules"),
    ("Configurer un module en détail", "Configure a module in detail"),
    ("Paramètres avancés", "Advanced settings"),
    ("Écran simple", "Simple view"),
    ("Actualiser", "Refresh"),
    ("Activer", "Enable"),
    ("Désactiver", "Disable"),
    ("Non configuré", "Not configured"),
    ("vocal configuré", "voice configured"),
    ("Tracker d'invitations", "Invite tracker"),
    ("Invitations", "Invites"),
    ("Tracker public", "Public tracker"),
    ("Salon public des invitations", "Public invite channel"),
    ("Salon des logs d'invitations", "Invite logs channel"),
    ("Basculer l'affichage", "Toggle display"),
    ("Message de test envoyé.", "Test message sent."),
    ("Active d'abord le tracker dans un salon valide.", "Enable the tracker in a valid channel first."),
    ("Choisis d'abord le salon public des invitations.", "Choose the public invite channel first."),
    ("Logs techniques", "Technical logs"),
    ("Codes d'invitation", "Invite codes"),
    ("Afficher qui a invité chaque nouveau membre", "Show who invited each new member"),
    ("le total d'invitations", "the total invite count"),

    ("Protection vanity URL", "Vanity URL protection"),
    ("Détection member prune", "Member prune detection"),
    ("Permissions dangereuses", "Dangerous permissions"),
    ("Join Gate avancé", "Advanced Join Gate"),
    ("Risk score comportemental", "Behavioral risk score"),
    ("Bloquer les élévations critiques de rôles et salons.", "Block critical role and channel permission escalations."),
    ("Combiner âge du compte, avatar et vitesse d'arrivée.", "Combine account age, avatar and join velocity."),
    ("Combiner plusieurs signaux de risque avec décroissance temporelle.", "Combine multiple risk signals with time decay."),
    ("Choisir les rôles et salons qui doivent être ignorés.", "Choose roles and channels that should be ignored."),
    ("Vérifier permissions, hiérarchie et protections manquantes.", "Check permissions, hierarchy and missing protections."),

    ("Configurer SentriX par module.", "Configure SentriX by module."),
    ("Chaque page ne montre que ce qui concerne le réglage choisi.", "Each page only shows settings related to the selected option."),
    ("Choisis un module dans le menu ci-dessous.", "Choose a module from the menu below."),
    ("Choisir un module à configurer", "Choose a module to configure"),
    ("choisir un réglage", "choose a setting"),
    ("Ouvrir ce réglage", "Open this setting"),
    ("Configuration rapide", "Quick setup"),
    ("Créer ou réparer le salon de vérification.", "Create or repair the verification channel."),
    ("Configurer le parcours renforcé anti-automatisation.", "Configure the reinforced anti-automation flow."),
    ("Publier ou réparer les panneaux verification et stay-muted.", "Publish or repair the verification and stay-muted panels."),
    ("Choisir le rôle attribué après validation.", "Choose the role granted after verification."),
    ("Choisir le rôle reçu après la validation.", "Choose the role granted after verification."),
    ("Choisir le rôle reçu après vérification.", "Choose the role granted after verification."),

    ("Intelligence artificielle", "Artificial intelligence"),
    ("Réponses IA", "AI responses"),
    ("Génération d'images", "Image generation"),
    ("Profil & affichage", "Profile & display"),
    ("Rôle staff", "Staff role"),
    ("Salon de bienvenue", "Welcome channel"),
    ("Salon de départ", "Goodbye channel"),
    ("Rôle automatique", "Automatic role"),
    ("Rôle reçu après validation.", "Role granted after verification."),
    ("Avertissements", "Warnings"),
    ("Récompenses", "Rewards"),
    ("Réputation", "Reputation"),
    ("Monnaie", "Currency"),
    ("Banque", "Bank"),
    ("Boutique", "Shop"),
    ("Inventaire", "Inventory"),
    ("Économie", "Economy"),
    ("Niveaux", "Levels"),
    ("Membres", "Members"),
    ("Bienvenue", "Welcome"),
    ("Départ", "Goodbye"),
    ("Rôles", "Roles"),
    ("Salons", "Channels"),
    ("Sécurité", "Security"),
    ("Modération", "Moderation"),
    ("Vocal", "Voice"),
    ("Historique", "History"),
    ("Résumé", "Summary"),
    ("Accueil", "Home"),
    ("Précédent", "Previous"),
    ("Suivant", "Next"),
    ("Terminer", "Finish"),
    ("Fermer", "Close"),
    ("Enregistrer", "Save"),
    ("Annuler", "Cancel"),
    ("Supprimer", "Delete"),
    ("Retirer", "Remove"),
    ("Ajouter", "Add"),
    ("Créer", "Create"),
    ("Actualiser", "Refresh"),
    ("Tester", "Test"),
    ("Configurer", "Configure"),
    ("État", "Status"),
    ("ACTIF", "ACTIVE"),
    ("INACTIF", "INACTIVE"),
    ("Non configuré", "Not configured"),
    ("Non configurée", "Not configured"),
    ("Introuvable", "Missing"),

    # ------------------------------------------------------------------ 07/10/2026
    # Étiquettes relevées sur le texte RÉEL des panneaux Components V2, capturé en
    # instrumentant translate_view_in_place sur le bot booté. Choisies parce que ce
    # sont les surfaces que les membres voient le plus — +ping, +niveau, +solde,
    # tickets, musique — et non par ordre alphabétique.
    #
    # La substitution respecte désormais les frontières de mot, donc les pluriels
    # doivent être déclarés explicitement : sans ("Serveurs", "Servers"),
    # « **Serveurs** · 1 » restait français. Mesuré.
    ("Serveurs", "Servers"),
    ("Membres couverts", "Members covered"),
    ("Passerelle Discord", "Discord gateway"),
    ("Base de données", "Database"),
    ("Aucun palier configuré", "No tier configured"),
    ("connexion excellente", "excellent connection"),
    ("en reconnexion", "reconnecting"),
    ("opérationnelle", "operational"),
    ("Prochain rôle", "Next role"),
    # Fiche /stats (25/12/2026)
    ("Statistiques de", "Statistics for"),
    ("Compte créé", "Account created"),
    ("**Aujourd'hui**", "**Today**"),
    ("**7 jours**", "**7 days**"),
    ("**14 jours**", "**14 days**"),
    ("(aujourd'hui)", "(today)"),
    ("7 derniers jours", "last 7 days"),
    ("14 derniers jours", "last 14 days"),
    ("**Depuis toujours**", "**All time**"),
    ("Salons préférés : messages", "Top channels: messages"),
    ("Salons préférés : vocal", "Top channels: voice"),
    ("Détail par jour suivi depuis le", "Daily details tracked since"),
    ("Non classé", "Unranked"),
    ("Classement", "Ranking"),
    ("Avancement", "Completion"),
    ("Progression", "Progress"),
    ("Activité", "Activity"),
    ("Connexion", "Connection"),
    ("Latence", "Latency"),
    ("Qualité", "Quality"),
    ("Portée", "Reach"),
    ("Fragments", "Shards"),
    ("Niveaux", "Levels"),
    ("Niveau", "Level"),
    ("Palier", "Tier"),
    ("Restant", "Remaining"),

    # --- Économie, vue par tous les membres
    ("Portefeuille", "Wallet"),
    ("Banque", "Bank"),
    ("au total", "in total"),
    ("Récompense quotidienne", "Daily reward"),
    ("Récompense hebdomadaire", "Weekly reward"),
    ("Déjà récupéré", "Already claimed"),
    ("Revenez dans", "Come back in"),
    ("Transaction", "Transaction"),
    ("Solde insuffisant", "Not enough funds"),
    ("Boutique", "Shop"),
    ("Inventaire", "Inventory"),

    # --- Tickets et musique
    ("Ticket ouvert", "Ticket opened"),
    ("Ticket fermé", "Ticket closed"),
    ("Rouvrir", "Reopen"),
    ("Fermer", "Close"),
    ("Supprimer", "Delete"),
    ("File d'attente", "Queue"),
    ("Lecture en cours", "Now playing"),
    ("En pause", "Paused"),
    ("Aucune piste", "No track"),
    ("Ajouté à la file", "Added to queue"),

    # Formes adjectivales : le français accorde, l'anglais non. Déclarées après les
    # expressions plus longues, qui sont triées en premier de toute façon.
    ("excellente", "excellent"),
    ("désactivée", "disabled"),
    ("désactivés", "disabled"),
    ("activée", "enabled"),
    ("activés", "enabled"),
    ("vérifiée", "verified"),
    ("introuvable", "not found"),

    # --- +serverinfo et +userinfo : les deux fiches que les membres consultent le plus
    ("Informations serveur", "Server information"),
    ("Informations membre", "Member information"),
    ("Membre du serveur depuis", "Server member since"),
    ("rôle le plus élevé", "highest role"),
    ("Création du compte", "Account created"),
    # RÈGLE : une entrée ne doit pas enjamber un littéral protégé. Le nom du bot
    # et celui du serveur sont protégés, donc le fragment est COUPÉ autour d'eux :
    # « Arrivée de SentriX » arrivait au traducteur comme « **Arrivée de », et
    # l'entrée longue ne matchait jamais — on obtenait « Joined de SentriX ».
    # On traduit donc la partie qui précède le nom, et l'ordre des mots tient.
    ("Arrivée de", "Arrival of"),
    ("Sur ce serveur", "In this server"),
    ("Rôle principal", "Main role"),
    ("Identifiant", "ID"),
    ("Identité", "Identity"),
    ("Propriétaire", "Owner"),
    ("Utilisateur", "User"),
    ("Création", "Created"),
    ("Arrivée", "Joined"),
    ("Catégories", "Categories"),
    ("Textuels", "Text"),
    ("Vocaux", "Voice"),
    ("Humains", "Humans"),
    ("Rôles", "Roles"),
    ("Vérification", "Verification"),

    # --- Réponses de ticket
    ("Aucun panel de ticket n'est encore configuré sur ce serveur.",
     "No ticket panel is configured in this server yet."),
    ("Action effectuée", "Done"),

    # --- Fragments de phrase de +niveau
    ("avant le suivant", "to the next one"),
    # ("encore", "still") RETIRÉ : mot de liaison, donc il mordait au milieu des
    # phrases. « Cette récompense n'est pas encore disponible » devenait « n'est
    # pas still disponible ». Les phrases qui le contiennent sont traduites en
    # entier ci-dessous. Leçon : un mot-outil ne se traduit jamais isolément.
    ("niveau", "level"),

    # ------------------------------------------------------------------ 07/10/2026
    # Deuxième passe, même méthode : balayage de 19 commandes en anglais, relevé du
    # français RESTANT après traduction, puis capture des LIGNES entières pour les
    # traduire comme des phrases. Traduire « par », « les » ou « pour » isolément
    # produirait du franglais ; ce sont des mots de liaison DANS ces phrases.
    ("N'importe qui peut écrire immédiatement.", "Anyone can write immediately."),
    ("Ce rôle contourne tous les réglages de salon.", "This role bypasses all channel settings."),
    ("Toutes les statistiques de ce membre sur le serveur.", "All statistics for this member in the server."),
    ("La boutique est vide pour l'instant.", "The shop is empty for now."),
    ("Statistiques mises à jour à l'instant", "Statistics updated just now"),
    ("Récompense du jour encaissée par", "Daily reward claimed by"),
    ("Voir ce que le serveur propose", "See what the server offers"),
    ("Acheter avec votre solde", "Buy with your balance"),
    ("Double authentification", "Two-factor authentication"),
    ("Toutes les permissions", "All permissions"),
    ("Filtre des médias", "Media filter"),
    ("analyse des médias", "media scanning"),
    ("Exigée du staff", "Required for staff"),
    ("Membre depuis", "Member since"),
    ("Bonus de série", "Streak bonus"),
    ("À renseigner", "Required"),
    ("Mode AFK activé", "AFK mode enabled"),
    ("demandé par", "requested by"),
    ("Récompense", "Reward"),
    ("Capacités", "Capabilities"),
    ("Statistiques", "Statistics"),
    ("Gagné", "Earned"),

    # Étiquettes isolées, désormais sûres : la substitution respecte les
    # frontières de mot, et le nom du serveur, du bot ET de l'auteur sont
    # protégés — donc traduire « Membre » ne renomme plus personne.
    ("Membre", "Member"),
    ("Durée", "Duration"),
    ("Succès", "Success"),
    ("Erreur", "Error"),

    # +infos : la phrase est COUPÉE par ses segments en code (`+info serveur`),
    # qui sont protégés. On traduit donc chaque morceau entre les segments, et
    # non la phrase entière — qui n'arrive jamais d'un bloc au traducteur.
    ("pour le serveur ou", "for the server, or"),
    ("pour un rôle", "for a role"),
    ("Utilisez", "Use"),

    # Relevé au contrôle qualité du rendu, pas au comptage de mots : ces phrases
    # ne ressortaient pas comme « français restant » parce que la commande avait
    # emprunté un autre chemin (cooldown, profil complet).
    ("Cette récompense n'est pas encore disponible.", "This reward is not available yet."),
    ("Cette récompense n'est pas encore disponible", "This reward is not available yet"),
    ("Ces commandes existent aussi en slash", "These commands also exist as slash commands"),
    ("encore **100 XP** avant le suivant", "still **100 XP** to the next one"),
    ("Temps vocal", "Voice time"),
    ("Profil de", "Profile of"),
    ("Informations", "Information"),
    # Ancré au tiret : « — par défaut » est un suffixe d'ÉTIQUETTE. Le « par
    # défaut » nu a été retiré parce qu'il apparaît aussi en pleine phrase
    # (« Modèle par défaut sur ce serveur »), où le traduire seul faisait du
    # franglais.
    ("— par défaut", "— by default"),
    ("Débannissement", "Unban"),
    ("Bannissement", "Ban"),

    # ------------------------------------------------------------------ 07/10/2026
    # PHRASES ENTIÈRES, par fréquence décroissante dans le corpus mesuré. C'est la
    # seule unité qui gagne de la couverture sans risquer le franglais : les mots
    # ordinaires qui composent ces phrases ne peuvent pas être traduits isolément.
    ("Cette commande est réservée au propriétaire du serveur",
     "This command is restricted to the server owner"),
    ("Elle détruit des données de manière irréversible : le rôle Administrateur ne suffit pas.",
     "It destroys data irreversibly: the Administrator role is not enough."),
    ("Aucune clé OpenAI n'est configurée sur ce bot. Contactez un administrateur.",
     "No OpenAI key is configured on this bot. Contact an administrator."),
    ("SentriX n'est connecté à aucun salon vocal.",
     "SentriX is not connected to any voice channel."),
    ("Cette playlist n'existe pas.", "This playlist does not exist."),
    ("Aucun giveaway actif sur ce serveur.", "No active giveaway in this server."),
    ("Il faut 2 joueurs pour lancer.", "Two players are needed to start."),
    ("Empreinte du tirage — publiée AVANT le résultat.",
     "Draw fingerprint — published BEFORE the result."),
    ("Choisissez un rôle ci-dessous. Le prix est débité automatiquement et le résultat reste privé.",
     "Pick a role below. The price is charged automatically and the result stays private."),
    ("Ce serveur n'a aucun émoji personnalisé.", "This server has no custom emoji."),
    ("Anti-spam, anti-raid, vérification et protections du serveur.",
     "Anti-spam, anti-raid, verification and server protections."),
    ("Le bot ne pourra pas gérer les membres/rôles placés au-dessus de lui.",
     "The bot cannot manage members or roles ranked above it."),
    ("Les contrôles SentriX doivent alors se reposer uniquement sur les permissions Discord.",
     "SentriX checks must then rely on Discord permissions alone."),
    ("Déplacer au-dessus des rôles qu'il doit gérer.",
     "Move it above the roles it must manage."),
    ("vérifie aussi les deux hiérarchies de rôles.",
     "check both role hierarchies as well."),
    # La LIGNE entière, pas sa première phrase : traduire un préfixe laissait la
    # suite en français, donc un mélange. C'est l'unité de rendu qui compte.
    ("Un snapshot de sécurité sera créé juste avant. Aucun rôle/salon n'est supprimé par ce rollback.",
     "A security snapshot is taken just before. No role or channel is deleted by this rollback."),
    ("Merci, votre signalement a été enregistré.",
     "Thank you, your report has been recorded."),
    ("Événement inconnu. Lancez pour voir les clés.",
     "Unknown event. Run it to list the keys."),
    ("Créez et personnalisez votre message professionnel avec les options ci-dessous.",
     "Create and customise your professional message with the options below."),
    ("Ce à quoi vous pouvez jouer, maintenant, sur ce serveur",
     "What you can play, right now, in this server"),
    ("Premier(e) à répondre correctement dans ce salon gagne !",
     "First to answer correctly in this channel wins!"),
    ("Modèle par défaut sur ce serveur", "Default model in this server"),
    ("Créateur d'embed SentriX", "SentriX embed builder"),

    # ------------------------------------------------------------------ 07/10/2026
    # Quatrième passe : fragments MULTI-MOTS relevés sur les 307 phrases encore
    # entièrement françaises. Multi-mots par principe — un mot seul risque de
    # mordre dans une phrase, ce que la garde anti-mélange refuse désormais.

    # --- Noms de permissions Discord, affichés tels quels dans les diagnostics
    ("Gérer le serveur", "Manage Server"),
    ("Gérer les messages", "Manage Messages"),
    ("Gérer les pseudos", "Manage Nicknames"),
    ("Gérer les rôles", "Manage Roles"),
    ("Gérer les salons", "Manage Channels"),
    ("Exclure temporairement des membres", "Timeout Members"),
    ("Bannir des membres", "Ban Members"),
    ("Expulser des membres", "Kick Members"),

    # --- Confirmations d'action, préfixées « Terminé — »
    ("Terminé — ", "Done — "),
    ("Rôle attribué", "Role granted"),
    ("Rôle retiré", "Role removed"),
    ("Rappel défini", "Reminder set"),
    ("Volume réglé sur", "Volume set to"),
    ("Volume réglé", "Volume set"),
    ("Queue mélangée", "Queue shuffled"),
    ("Compteur infini arrêté", "Infinite counter stopped"),
    ("Panneau boutique publié", "Shop panel published"),
    ("Panneau de rôles publié", "Role panel published"),
    ("Prix de boutique modifié", "Shop price changed"),
    ("Accès aux embeds accordé", "Embed access granted"),
    ("Accès aux embeds retiré", "Embed access revoked"),
    ("Rôle de level configuré", "Level role configured"),
    ("XP accordée par le staff", "XP granted by staff"),
    ("Outils avancés", "Advanced tools"),
    ("Rôle SentriX trop bas", "SentriX role too low"),
    ("Auto-rôles intelligents", "Smart auto-roles"),
    ("Verification nécessaire", "Check needed"),

    # --- Économie et jeux
    ("Total crédité", "Total credited"),
    ("Total gagné", "Total earned"),
    ("crédités · réf", "credited · ref"),
    ("déposés en banque", "deposited to the bank"),
    # Réponses enrichies du 22/10/2026 (économie, check-in, AFK, erreurs avec suite).
    ("Dépôt effectué", "Deposit complete"),
    ("Retrait effectué", "Withdrawal complete"),
    ("Déposé :", "Deposited:"),
    ("Retiré :", "Withdrawn:"),
    ("L'argent en banque ne peut pas être volé avec rob.", "Money in the bank cannot be stolen with rob."),
    ("L'argent du portefeuille peut être volé : redéposez ce que vous ne dépensez pas.",
     "Wallet money can be stolen: deposit what you are not spending."),
    ("Montant invalide ou solde insuffisant.", "Invalid amount or insufficient balance."),
    ("Indiquez un nombre entier positif, ou « all » pour tout transférer.",
     "Enter a positive whole number, or “all” to transfer everything."),
    ("Check-in du jour", "Daily check-in"),
    ("pièces si la série continue.", "coins if your streak continues."),
    ("Prochain check-in", "Next check-in"),
    ("votre meilleure série", "your best streak"),
    ("Récompense en pièces :", "Coin reward:"),
    ("Jours de série :", "Streak days:"),
    ("Déjà récupéré aujourd'hui · jours de série :", "Already claimed today · streak days:"),
    ("dans cette boutique.", "in this shop."),
    ("Aucun article n°", "No item #"),
    ("montre les articles et leur numéro.", "lists the items and their number."),
    ("Vous ne possédez pas cet objet.", "You do not own this item."),
    ("montre ce que vous avez.", "shows what you own."),
    ("indisponible : déjà vendue, retirée ou inexistante.", "unavailable: already sold, withdrawn or never listed."),
    ("Annonce n°", "Listing #"),
    ("montre les annonces en cours.", "lists the active listings."),
    ("Événement introuvable.", "Event not found."),
    ("montre les événements et leur nom exact.", "lists the events and their exact name."),
    ("Ce salon n'est pas un ticket. Lancez la commande dans le salon du ticket concerné.",
     "This channel is not a ticket. Run the command inside the ticket's channel."),
    ("Cette commande autorise un **bot** à rejoindre le serveur malgré l'anti-bot.",
     "This command lets a **bot** join the server despite anti-bot."),
    ("n'est pas un bot.", "is not a bot."),
    ("Ceux qui vous mentionnent verront ce message et depuis quand vous êtes absent.",
     "Anyone who mentions you will see this message and how long you have been away."),
    ("Votre prochain message dans le serveur retire le statut AFK.",
     "Your next message in the server removes your AFK status."),
    ("est maintenant AFK :", "is now AFK:"),
    ("Mode AFK activé", "AFK mode on"),
    ("ajoutés au compte de", "added to the account of"),
    ("Manches jouées", "Rounds played"),
    ("succès débloqués", "achievements unlocked"),
    ("débloqué(s)", "unlocked"),
    ("Aucun historique de marché", "No market history"),
    ("Devine le nombre", "Guess the number"),
    ("Réactions emoji", "Emoji reactions"),

    # --- Journaux et modération
    ("Messages modifiés", "Messages edited"),
    ("Messages supprimés", "Messages deleted"),
    ("message(s) supprimé(s)", "message(s) deleted"),
    ("a été averti", "was warned"),
    ("Aucun exemple enregistré", "No example saved"),
    ("peut désormais utiliser", "can now use"),
    ("Vérifiez le code de langue", "Check the language code"),
    ("rôle(s) disponible(s)", "role(s) available"),
    ("badge(s)", "badge(s)"),

    # --- Compléments exigés par la garde anti-mélange : une ligne doit devenir
    #     ENTIÈREMENT anglaise. Traduire « Terminé — » sans « Attribution
    #     terminée » laissait « ## Done — Attribution terminée ».
    ("Attribution terminée", "Assignment complete"),
    ("Signalement enregistré", "Report recorded"),
    ("Shop mise à jour", "Shop updated"),
    ("Boutique mise à jour", "Shop updated"),
    ("et les gestionnaires du bot ont TOUJOURS accès",
     "and the bot managers ALWAYS have access"),
    ("Rôle attribué à", "Role granted to"),
    ("Rôle retiré à", "Role removed from"),
    ("membre(s)", "member(s)"),
    ("· prêt", "· ready"),
    ("classé(s) sur", "ranked in"),
    ("Question de culture générale", "General knowledge question"),
    ("en plus des rôles ci-dessous", "in addition to the roles below"),
    ("Préparez-vous...", "Get ready..."),

    # ------------------------------------------------------------------ 07/10/2026
    # Troisième passe, à l'échelle : tools/i18n_coverage_sweep.py a balayé les 325
    # commandes qui rendent du texte et relevé 394 mots français restants. Ces
    # entrées sont les ÉTIQUETTES les plus fréquentes de ce relevé.
    #
    # RETIRÉES après mesure (23 entrées) : « Aucune », « configurée », « clé »,
    # « rôle », « Salon », « Raison », « accès »… Ce ne sont pas des étiquettes mais
    # des mots ordinaires qui apparaissent DANS des phrases françaises, donc les
    # traduire produisait un mélange : « Aucune clé OpenAI n'est configurée » devenait
    # « None clé OpenAI n'est configured ». Mesuré contre un corpus de 339 phrases
    # réellement rendues par le bot, et désormais interdit par
    # test_aucune_entree_ne_produit_un_melange.
    # Les mots-outils du haut du classement (est, sur, pas, les, des, par…) ne
    # sont VOLONTAIREMENT pas ici : ils signalent des phrases non traduites, et
    # les traduire isolément produit du franglais — c'est la règle que
    # test_aucun_mot_outil_nest_traduit_isolement fait respecter.
    ("Élément", "Item"),
    ("Éléments", "Items"),
    ("Référence", "Reference"),
    ("Réussite", "Success"),
    ("effectuée", "completed"),
    ("enregistrée", "saved"),
    ("configurés", "configured"),
    ("supprimée", "deleted"),
    ("réfléchit", "is thinking"),
    ("résultats", "results"),
    ("réactions", "reactions"),
    ("Fusée", "Rocket"),
    ("prête", "ready"),
    ("Salons", "Channels"),
)

_UI_PROTECTED_RE = re.compile(
    r"(\x60\x60\x60.*?\x60\x60\x60|\x60[^\x60\n]*\x60|https?://[^\s)>]+|<@!?\d+>|<@&\d+>|<#\d+>|<t:\d+(?::[A-Za-z])?>|<a?:[A-Za-z0-9_]+:\d+>)",
    re.DOTALL,
)


def _remplacer_mot(texte: str, source: str, cible: str) -> str:
    """Substitue en respectant les frontières de mot.

    Un simple ``str.replace`` mordait à l'intérieur des mots : avec
    ("Membre", "Member"), « **Membres couverts** » devenait « **Members
    couverts** » — un mot anglais collé à un adjectif français. Mesuré sur
    ``+ping`` le 07/10/2026.

    La frontière n'est posée que là où le motif commence et finit par un
    caractère de mot : une expression comme « Modifications en attente » doit
    rester substituable telle quelle.
    """
    if not source:
        return texte
    debut = r"\b" if source[0].isalnum() else ""
    fin = r"\b" if source[-1].isalnum() else ""
    if not debut and not fin:
        return texte.replace(source, cible)
    return re.sub(debut + re.escape(source) + fin, cible.replace("\\", "\\\\"), texte)


def _translate_surface_fragment(value: str, *, setup: bool = False) -> str:
    text = str(value or "")
    replacements = [*SURFACE_EN_REPLACEMENTS]
    if setup:
        replacements = [*SETUP_EN_REPLACEMENTS, *replacements]
    for source, target in sorted(replacements, key=lambda pair: len(pair[0]), reverse=True):
        text = _remplacer_mot(text, source, target)
    return text


#: Traductions de CHAÎNE ENTIÈRE, par opposition à SURFACE_EN_REPLACEMENTS qui
#: substitue des sous-chaînes. Une correspondance exacte est sûre par construction :
#: elle ne peut pas écrire à l'intérieur d'un nom de serveur ou de membre, puisque
#: ces valeurs varient et ne figureront jamais dans ce dictionnaire.
#:
#: Priorité choisie par la MESURE, non par ordre alphabétique : ces chaînes viennent
#: des couches PARTAGÉES — utils/embeds.py pour les titres d'état et
#: utils/error_texts.py pour les refus — donc elles s'affichent sur l'ensemble des
#: commandes, pas sur une seule. Traduire ces quelques entrées change davantage ce
#: que voit un membre anglophone que traduire un cog entier.
EXACT_EN: dict[str, str] = {
    # --- Titres d'état, sur presque chaque réponse (utils/embeds.py)
    "Succès": "Success",
    "Erreur": "Error",
    "Information": "Information",
    "Vérification nécessaire": "Check needed",
    "État": "Status",
    "Action impossible": "Action unavailable",
    "Action refusée": "Action denied",
    "Permission manquante": "Missing permission",
    "Erreur de commande": "Command error",

    # --- Refus et erreurs d'usage (utils/error_texts.py)
    "Cette commande s'utilise dans un salon de serveur, pas en message privé.":
        "This command works in a server channel, not in direct messages.",
    "Cette commande s'utilise en message privé avec SentriX.":
        "This command works in direct messages with SentriX.",
    "Membre introuvable": "Member not found",
    "Utilisateur introuvable": "User not found",
    "Rôle introuvable": "Role not found",
    "Salon introuvable": "Channel not found",
    "Message introuvable": "Message not found",
    "Emoji introuvable": "Emoji not found",
    "Fil introuvable": "Thread not found",
    "Serveur introuvable": "Server not found",
    "Vous n'avez pas accès à cette commande.": "You do not have access to this command.",
    "Vous n'avez pas la permission d'utiliser cette commande.":
        "You do not have permission to use this command.",
    "Cette commande doit être utilisée sur un serveur.":
        "This command must be used in a server.",
    "Aucune raison fournie": "No reason given",
    "Permission requise : Administrateur": "Required permission: Administrator",

    # --- Intitulés de champ qui reviennent partout
    "Raison": "Reason",
    "Durée": "Duration",
    "Auteur": "Author",
    "Membre": "Member",
    "Salon": "Channel",
    "Rôle": "Role",
    "Serveur": "Server",
    "Identité": "Identity",
    "Progression": "Progress",
    "Connexion": "Connection",
    "Historique": "History",

    # --- Boutons de la fiche /stats
    "1 jour": "1 day",
    "7 jours": "7 days",
    "14 jours": "14 days",
    "👤 Profil": "👤 Profile",
}


def _protection_re(protect: tuple[str, ...]) -> re.Pattern[str]:
    """Le garde habituel, étendu à des littéraux à ne jamais traduire.

    Nécessaire parce que la traduction est une substitution de sous-chaînes :
    SETUP_EN_REPLACEMENTS contient ("Serveur", "Server"), appliqué par
    ``str.replace`` sur tout le fragment. Un serveur nommé « Serveur de Jayden »
    devenait donc « Server de Jayden » — on abîmait la donnée de l'utilisateur,
    pas seulement l'étiquette. Mesuré le 07/10/2026 sur ``+setup``.
    """
    littéraux = sorted({str(v) for v in protect if str(v or "").strip()}, key=len, reverse=True)
    if not littéraux:
        return _UI_PROTECTED_RE
    # Un SEUL groupe capturant, comme _UI_PROTECTED_RE : split() doit continuer à
    # rendre [texte, séparateur, texte, ...] pour que l'index pair reste du texte.
    return re.compile(
        "(" + "|".join(re.escape(v) for v in littéraux) + "|"
        + _UI_PROTECTED_RE.pattern[1:-1] + ")",
        re.DOTALL,
    )


def english_ui_text(
    value: object | None,
    *,
    setup: bool = False,
    protect: tuple[str, ...] = (),
) -> str | None:
    """Translate SentriX-owned UI text while preserving code, URLs and Discord mentions.

    ``protect`` liste des textes qui appartiennent à l'utilisateur — nom du
    serveur, surnom d'un membre — et que la traduction ne doit jamais toucher.
    """
    if value is None:
        return None
    brut = str(value)
    # Une chaîne entière connue est traduite d'un bloc : aucun risque d'écrire
    # dans une donnée utilisateur, et le résultat est une vraie phrase anglaise
    # au lieu d'un mélange des deux langues.
    nu = brut.strip()
    # La protection s'applique AUSSI ici. Sans ce garde, un serveur nommé
    # « Serveur » ou un membre surnommé « Membre » était renommé par la couche
    # exacte, qui court-circuitait le garde des sous-chaînes. Vérifié par test.
    if nu not in {str(v).strip() for v in protect}:
        exacte = EXACT_EN.get(nu)
        if exacte is not None:
            return exacte
    parts = _protection_re(protect).split(brut)
    for index in range(0, len(parts), 2):
        parts[index] = _translate_surface_fragment(parts[index], setup=setup)
    return "".join(parts)


def translate_embed_in_place(
    embed: discord.Embed,
    *,
    setup: bool = False,
    preserve_body: bool = False,
    protect: tuple[str, ...] = (),
) -> discord.Embed:
    from utils.panneau_perso import EmbedPerso

    if isinstance(embed, EmbedPerso):
        return embed
    if embed.title:
        embed.title = english_ui_text(embed.title, setup=setup, protect=protect)
    if embed.description and not preserve_body:
        embed.description = english_ui_text(embed.description, setup=setup, protect=protect)
    for index, field in enumerate(list(embed.fields)):
        name = english_ui_text(field.name, setup=setup, protect=protect) or field.name
        normalized = _strip_accents(str(field.name or "")).casefold()
        user_text_field = preserve_body or any(
            token in normalized
            for token in ("raison", "reason", "prompt", "contenu", "content", "bio")
        )
        value = field.value if user_text_field else (english_ui_text(field.value, setup=setup, protect=protect) or field.value)
        embed.set_field_at(index, name=name, value=value, inline=field.inline)
    if embed.footer and embed.footer.text:
        embed.set_footer(
            text=english_ui_text(embed.footer.text, setup=setup, protect=protect),
            icon_url=embed.footer.icon_url or None,
        )
    if embed.author and embed.author.name:
        embed.set_author(
            name=english_ui_text(embed.author.name, setup=setup, protect=protect) or embed.author.name,
            url=embed.author.url or None,
            icon_url=embed.author.icon_url or None,
        )
    return embed


def translate_view_in_place(view, *, setup: bool = False, protect: tuple[str, ...] = ()):
    """Translate labels and text in a discord.py View/LayoutView recursively.

    ``protect`` est indispensable ici et pas seulement sur les embeds : SentriX
    rend désormais presque tout en Components V2, donc le texte d'un panneau — nom
    du serveur compris — passe par cette fonction. Sans la protection, « Serveur
    test » devenait « Server test » dans +setup. Mesuré le 07/10/2026.
    """
    seen: set[int] = set()

    def walk(item):
        if item is None or id(item) in seen:
            return
        seen.add(id(item))

        try:
            content = getattr(item, "content", None)
            if isinstance(content, str):
                item.content = english_ui_text(content, setup=setup, protect=protect)
        except Exception:
            pass
        try:
            label = getattr(item, "label", None)
            if isinstance(label, str) and label:
                item.label = english_ui_text(label, setup=setup, protect=protect)
        except Exception:
            pass
        try:
            placeholder = getattr(item, "placeholder", None)
            if isinstance(placeholder, str) and placeholder:
                item.placeholder = english_ui_text(placeholder, setup=setup, protect=protect)
        except Exception:
            pass
        for option in list(getattr(item, "options", ()) or ()):
            try:
                option.label = english_ui_text(option.label, setup=setup, protect=protect) or option.label
            except Exception:
                pass
            try:
                if option.description:
                    option.description = english_ui_text(option.description, setup=setup, protect=protect)
            except Exception:
                pass
        for child in list(getattr(item, "children", ()) or ()):
            walk(child)
        accessory = getattr(item, "accessory", None)
        if accessory is not None:
            walk(accessory)
        # Un DynamicItem (boutons persistants : historique, débannissement)
        # n'EST pas le bouton, il l'enveloppe dans ``.item``. Son propre
        # ``label`` vaut None, donc la boucle ci-dessus ne voyait rien et ces
        # boutons restaient en français au milieu d'une carte anglaise —
        # mesuré sur « Historique » d'une carte de sanction.
        interne = getattr(item, "item", None)
        if interne is not None and interne is not item:
            walk(interne)

    walk(view)
    return view


def _strip_accents(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _slug(value: str) -> str:
    value = _strip_accents(value).casefold().strip().replace("_", "-")
    value = re.sub(r"[^a-z0-9-]+", "-", value)
    value = re.sub(r"-+", "-", value).strip("-")
    return value or "commande"


def _translate_tokens(name: str, mapping: dict[str, str]) -> str:
    pieces = str(name or "").replace("_", "-").split("-")
    translated = [mapping.get(_slug(piece), _slug(piece)) for piece in pieces if piece]
    return "-".join(translated) if translated else _slug(name)


def localized_component(command: commands.Command, language: str) -> str:
    name = str(getattr(command, "name", "") or "commande")
    if language == LANG_EN:
        if name in EN_COMMAND_NAMES:
            return _slug(EN_COMMAND_NAMES[name])
        # Les alias « preferes » existants sont deja propres en anglais pour les racines.
        if command.parent is None:
            try:
                from . import common_command_names
                preferred = common_command_names.PREFERRED_COMMAND_NAMES.get(name)
                if preferred:
                    return _slug(preferred)
            except Exception:
                logger.warning("Étape non critique ignorée dans localized_component", exc_info=True)
        return _translate_tokens(name, EN_TOKEN_MAP)

    if name in FR_COMMAND_NAMES:
        return _slug(FR_COMMAND_NAMES[name])
    return _translate_tokens(name, FR_TOKEN_MAP)


def localized_command_name(command: commands.Command, language: str) -> str:
    chain: list[commands.Command] = []
    current: commands.Command | None = command
    while current is not None:
        chain.append(current)
        current = getattr(current, "parent", None)
    chain.reverse()
    return " ".join(localized_component(item, language) for item in chain)


def _category_text(category, language: str) -> tuple[str, str]:
    names = CATEGORY_I18N.get(getattr(category, "key", "other"), CATEGORY_I18N["other"])
    name = names[1] if language == LANG_EN else names[0]
    summary = getattr(category, "summary", "")
    if language == LANG_EN:
        generic = {
            "ai": "AI, writing, translation and image tools.", "information": "Server, member and bot information.",
            "utility": "Everyday utilities and quick tools.", "economy": "Money, bank, shop and inventory.",
            "levels": "XP, profiles, leaderboards and reputation.", "games": "Quick games and multiplayer activities.",
            "music": "Playback, queue, volume and playlists.", "events": "Giveaways, events and tournaments.",
            "social": "Invites, welcome tools and notifications.", "tickets": "Support tickets and ticket configuration.",
            "sanctions": "Bans, timeouts, warnings and moderation cases.", "moderation": "Messages, channels, roles and voice moderation.",
            "security": "Anti-raid, anti-nuke, AutoMod and security tools.", "configuration": "Server setup, logs and bot settings.",
            "server": "Server structure and bulk management.", "roles": "Role panels, verification and role tools.",
            "embeds": "Embeds, announcements and appearance.", "stats": "Bot statistics and diagnostics.",
            "owner": "Global owner-only bot management.", "other": "Other active commands.",
        }
        summary = generic.get(getattr(category, "key", "other"), 'Activez SentriX commands.')
    return name, summary


async def _ensure_table(bot: commands.Bot) -> None:
    if getattr(bot, "_sentrix_language_table_ready", False):
        return
    await bot.db.execute(
        """
        CREATE TABLE IF NOT EXISTS guild_language_settings (
            guild_id INTEGER PRIMARY KEY,
            language TEXT NOT NULL DEFAULT 'fr',
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    bot._sentrix_language_table_ready = True
    if not hasattr(bot, "guild_language_cache"):
        bot.guild_language_cache = {}


async def get_language(bot: commands.Bot, guild_id: int | None) -> str:
    if guild_id is None:
        return DEFAULT_LANGUAGE
    await _ensure_table(bot)
    # Railway fait tourner un bot principal et un standby. Une sélection
    # English sauvegardée dans un processus était gardée indéfiniment en
    # mémoire par l'autre : setup et bienvenue pouvaient rester en français.
    # Revalider le cache en base à intervalle borné, sans requête à chaque rendu.
    checked = getattr(bot, "_sentrix_language_checked_at", None)
    if checked is None:
        checked = {}
        bot._sentrix_language_checked_at = checked
    gid = int(guild_id)
    cached = bot.guild_language_cache.get(gid)
    now_tick = time.monotonic()
    if (
        cached in _VALID_LANGUAGES
        and now_tick - checked.get(gid, -1e10) < 12
    ):
        return cached
    row = await bot.db.fetchone(
        "SELECT language FROM guild_language_settings WHERE guild_id = ?",
        (gid,),
    )
    language = str(row["language"]) if row and row["language"] in _VALID_LANGUAGES else DEFAULT_LANGUAGE
    bot.guild_language_cache[gid] = language
    checked[gid] = now_tick
    return language


def cached_language(bot: commands.Bot, guild_id: int | None) -> str:
    if guild_id is None:
        return DEFAULT_LANGUAGE
    return getattr(bot, "guild_language_cache", {}).get(int(guild_id), DEFAULT_LANGUAGE)


def text_for_language(language: str, fr: str, en: str) -> str:
    """Retourne une chaîne SentriX dans la langue canonique du serveur."""
    return en if language == LANG_EN else fr


async def localized_text(bot: commands.Bot, guild_id: int | None, fr: str, en: str) -> str:
    return text_for_language(await get_language(bot, guild_id), fr, en)


def cached_text(bot: commands.Bot, guild_id: int | None, fr: str, en: str) -> str:
    return text_for_language(cached_language(bot, guild_id), fr, en)


async def _refresh_language_bound_surfaces(bot: commands.Bot, guild_id: int) -> None:
    """Rafraîchit les surfaces persistantes qui ne passent pas par une commande.

    Les réponses de commandes sont déjà traduites par final_interaction_policy.
    Les panels persistants (tickets, etc.) doivent eux être réécrits quand la
    langue du serveur change, sinon un serveur peut rester moitié FR / moitié EN.
    """
    tickets = bot.get_cog("Tickets")
    refresh = getattr(tickets, "refresh_public_panels", None) if tickets is not None else None
    if callable(refresh):
        try:
            await refresh(int(guild_id))
        except Exception:
            logger.exception("Rafraîchissement des panels tickets impossible guild=%s", guild_id)


async def set_language(bot: commands.Bot, guild_id: int, language: str) -> None:
    language = language if language in _VALID_LANGUAGES else DEFAULT_LANGUAGE
    await _ensure_table(bot)
    try:
        from database.db import now
        timestamp = int(now())
    except Exception:
        timestamp = int(time.time())
    await bot.db.execute(
        """
        INSERT INTO guild_language_settings (guild_id, language, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(guild_id) DO UPDATE SET language = excluded.language, updated_at = excluded.updated_at
        """,
        (int(guild_id), language, timestamp),
    )
    bot.guild_language_cache[int(guild_id)] = language
    checked = getattr(bot, "_sentrix_language_checked_at", None)
    if checked is None:
        checked = {}
        bot._sentrix_language_checked_at = checked
    checked[int(guild_id)] = time.monotonic()

    # Ne bloque pas le clic de sélection de langue pendant la réédition de tous les
    # panels persistants du serveur.
    try:
        asyncio.create_task(
            _refresh_language_bound_surfaces(bot, int(guild_id)),
            name=f"sentrix-language-refresh-{int(guild_id)}",
        )
    except RuntimeError:
        pass


def _register_alias(bot: commands.Bot, command: commands.Command, alias: str) -> bool:
    alias = _slug(alias)
    if not alias or alias == command.name:
        return False
    parent = getattr(command, "parent", None)
    registry = parent.all_commands if parent is not None else bot.all_commands
    existing = registry.get(alias)
    if existing is not None:
        return existing is command
    registry[alias] = command
    aliases = getattr(command, "aliases", None)
    if isinstance(aliases, list) and alias not in aliases:
        aliases.append(alias)
    return True


def _remove_old_french_aliases(bot: commands.Bot) -> None:
    """Retire les alias FR de la passe precedente avant d'installer le vrai mode langue."""
    try:
        from . import common_command_names
    except Exception:
        return

    old_map = dict(getattr(common_command_names, "FRENCH_COMMAND_ALIASES", {}) or {})
    for root_name, aliases in old_map.items():
        command = bot.get_command(root_name)
        if command is None:
            continue
        for alias in aliases:
            key = str(alias).casefold().strip()
            if bot.all_commands.get(key) is command:
                bot.all_commands.pop(key, None)
            if isinstance(getattr(command, "aliases", None), list):
                while key in command.aliases:
                    command.aliases.remove(key)
    # Les prochains chargements de cogs ne doivent plus les recreer.
    common_command_names.FRENCH_COMMAND_ALIASES = {}

    # L'ancien listener @SentriX repondait toujours en francais : on le remplace plus bas.
    for listener in list(getattr(bot, "extra_events", {}).get("on_message", [])):
        if getattr(listener, "__module__", "") == "cogs.common_command_names" and "listener" in getattr(listener, "__qualname__", ""):
            bot.remove_listener(listener, "on_message")
    common_command_names._install_mention_listener = lambda _bot: None


def install_language_aliases(bot: commands.Bot) -> int:
    added = 0
    collisions: list[str] = []
    _remove_old_french_aliases(bot)
    for command in list(bot.walk_commands()):
        for language in (LANG_FR, LANG_EN):
            alias = localized_component(command, language)
            parent = getattr(command, "parent", None)
            registry = parent.all_commands if parent is not None else bot.all_commands
            existing = registry.get(alias)
            if existing is not None and existing is not command:
                collisions.append(f"{command.qualified_name}->{alias}")
                continue
            if _register_alias(bot, command, alias):
                added += 1
    if collisions:
        logger.warning("Alias langue ignores a cause de collisions : %s", ", ".join(collisions[:12]))
    return added


def _summary(command: commands.Command, language: str) -> str:
    root = str((command.root_parent or command).name)
    if language == LANG_EN:
        if root in EN_SUMMARY:
            return EN_SUMMARY[root]
        human = localized_command_name(command, LANG_EN).replace("-", " ")
        return f"Use this command to manage {human}."
    try:
        from . import command_clarity
        return command_clarity.friendly_summary(command)
    except Exception:
        text = str(getattr(command, "description", "") or "").strip()
        return text or "Utilise cette commande pour gerer cette fonction de SentriX."


def _title(command: commands.Command, language: str) -> str:
    if language == LANG_EN:
        return localized_command_name(command, LANG_EN).replace("-", " ").title()
    try:
        from . import command_clarity
        return command_clarity.friendly_title(command)
    except Exception:
        return localized_command_name(command, LANG_FR).replace("-", " ").capitalize()


def _param_name(name: str, language: str) -> str:
    key = _strip_accents(str(name or "value")).casefold().replace("-", "_")
    mapping = PARAM_EN if language == LANG_EN else PARAM_FR
    return mapping.get(key, key.replace("_", " "))


def _command_usage(command: commands.Command, prefix: str, language: str) -> str:
    parts = [f"{prefix}{localized_command_name(command, language)}"]
    for name, parameter in getattr(command, "clean_params", {}).items():
        if name in {"ctx", "context", "interaction", "self"}:
            continue
        display = _param_name(name, language)
        parts.append(f"<{display}>" if getattr(parameter, "required", False) else f"[{display}]")
    return " ".join(parts)


def _command_line(utility, command: commands.Command, prefix: str, language: str, number: int | None = None) -> str:
    index = f"`{number:02d}` " if number is not None else ""
    lock = "🔒 " if utility.is_staff_command(command) else ""
    usage = _command_usage(command, prefix, language)
    return f"{index}{lock}**`{usage}`**\n└ {_summary(command, language)}"


def _help_entries(bot: commands.Bot, is_staff: bool):
    from . import help_complete, utility
    return help_complete._category_entries(utility, bot, is_staff)


def _help_home(bot: commands.Bot, guild: discord.Guild | None, prefix: str, is_staff: bool, language: str) -> discord.Embed:
    entries = _help_entries(bot, is_staff)
    total = sum(len(items) for _, items in entries)
    server = guild.name if guild else ("this server" if language == LANG_EN else "ce serveur")
    if language == LANG_EN:
        e = embeds.brand(
            "✦ SentriX Command Center",
            f"Commands for **{server}** are displayed in English. Choose a category below or search for a command.\n\n"
            f"**{total} active commands** • prefix `{prefix}`",
        )
        section_names = {"essential": "⭐ Essentials", "community": "🎉 Community", "staff": "🛡️ Administration"}
        quick_name = "⌕ Quick navigation"
        quick_value = f"`{prefix}help ban` → command details\n**Search** → find a command by name\nLanguage: **English**"
    else:
        e = embeds.brand(
            "✦ Centre de commandes SentriX",
            f'Les commandes de **{server}** sont affichées en français. Choisissez une catégorie ou recherche une commande.\n\n**{total} commandes actives** • prefixe `{prefix}`',
        )
        section_names = {"essential": "⭐ Essentiels", "community": "🎉 Communaute", "staff": "🛡️ Administration"}
        quick_name = "⌕ Navigation rapide"
        quick_value = f"`{prefix}aide bannir` → détail d'une commande\n**Rechercher** → trouver une commande par nom\nLangue : **Français**"
    if bot.user:
        e.set_thumbnail(url=bot.user.display_avatar.url)
    for section in ("essential", "community", "staff"):
        rows = []
        for category, commands_list in entries:
            if getattr(category, "section", "") != section:
                continue
            name, _ = _category_text(category, language)
            rows.append(f"{category.emoji} **{name}** · `{len(commands_list)}`")
        if rows:
            e.add_field(name=section_names[section], value="\n".join(rows), inline=section != "staff")
    e.add_field(name=quick_name, value=quick_value, inline=False)
    return e


def _build_category_pages(bot: commands.Bot, prefix: str, language: str, category, commands_list) -> list[discord.Embed]:
    from . import utility
    name, summary = _category_text(category, language)
    chunks = [commands_list[i:i + 10] for i in range(0, len(commands_list), 10)] or [[]]
    pages = []
    for page_no, chunk in enumerate(chunks, start=1):
        lines = [_command_line(utility, cmd, prefix, language) for cmd in chunk]
        e = embeds.brand(f"{category.emoji} {name}", summary + "\n\n" + "\n\n".join(lines))
        if language == LANG_EN:
            e.set_footer(text=f"Page {page_no}/{len(chunks)} • {len(commands_list)} commands • <required> [optional]")
        else:
            e.set_footer(text=f"Page {page_no}/{len(chunks)} • {len(commands_list)} commandes • <obligatoire> [facultatif]")
        pages.append(e)
    return pages


def resolve_localized_command(bot: commands.Bot, query: str, language: str) -> commands.Command | None:
    query = " ".join(str(query or "").casefold().strip().split())
    direct = bot.get_command(query)
    if direct is not None:
        return direct
    normalized = _strip_accents(query)
    for command in bot.walk_commands():
        if _strip_accents(localized_command_name(command, language).casefold()) == normalized:
            return command
    return None


class LanguageHelpSearchModal(discord.ui.Modal):
    def __init__(self, bot: commands.Bot, prefix: str, is_staff: bool, language: str, author_id: int):
        super().__init__(title="Search a command" if language == LANG_EN else "Rechercher une commande")
        self.bot = bot
        self.prefix = prefix
        self.is_staff = is_staff
        self.language = language
        self.author_id = author_id
        self.query = discord.ui.TextInput(
            label="Name or keyword" if language == LANG_EN else "Nom ou mot-cle",
            placeholder="ticket, ban, music..." if language == LANG_EN else "ticket, bannir, musique...",
            max_length=60,
        )
        self.add_item(self.query)

    async def on_submit(self, interaction: discord.Interaction):
        from . import utility, help_complete
        needle = _strip_accents(str(self.query.value).casefold())
        results = []
        for command in help_complete._registered_commands(utility, self.bot, self.is_staff):
            haystack = " ".join((
                command.qualified_name,
                localized_command_name(command, self.language),
                localized_command_name(command, LANG_FR),
                localized_command_name(command, LANG_EN),
                _summary(command, self.language),
            ))
            if needle in _strip_accents(haystack.casefold()):
                results.append(command)
        if not results:
            text = "No command found." if self.language == LANG_EN else "Aucune commande trouvee."
            return await interaction.response.edit_message(
                embed=embeds.warning(text),
                view=LanguageHelpHomeView(self.bot, self.prefix, self.is_staff, self.language, self.author_id),
            )
        chunks = [results[i:i + 10] for i in range(0, len(results), 10)]
        pages = []
        for i, chunk in enumerate(chunks, start=1):
            lines = [_command_line(utility, cmd, self.prefix, self.language) for cmd in chunk]
            title = "⌕ Search results" if self.language == LANG_EN else "⌕ Resultats de recherche"
            e = embeds.brand(title, "\n\n".join(lines))
            e.set_footer(text=f"Page {i}/{len(chunks)} • {len(results)}")
            pages.append(e)
        home = _help_home(self.bot, interaction.guild, self.prefix, self.is_staff, self.language)
        await interaction.response.edit_message(
            embed=pages[0],
            view=LanguageHelpPagesView(self.bot, self.prefix, self.is_staff, self.language, self.author_id, pages, home),
        )


class LanguageHelpSelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, prefix: str, is_staff: bool, language: str, author_id: int):
        self.bot = bot
        self.prefix = prefix
        self.is_staff = is_staff
        self.language = language
        self.author_id = author_id
        self.entries = _help_entries(bot, is_staff)
        options = []
        for category, commands_list in self.entries:
            name, summary = _category_text(category, language)
            options.append(discord.SelectOption(
                label=f"{category.emoji} {name}"[:100],
                value=category.key,
                description=f"{len(commands_list)} • {summary}"[:100],
            ))
        super().__init__(
            placeholder="Choose a category..." if language == LANG_EN else 'Choisissez une catégorie...',
            options=options[:25],
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            text = "Only the person who opened help can use this menu." if self.language == LANG_EN else "Seule la personne qui a ouvert l'aide peut utiliser ce menu."
            return await interaction.response.send_message(text, ephemeral=True)
        selected = self.values[0]
        matching = next(((cat, cmds) for cat, cmds in self.entries if cat.key == selected), None)
        if not matching:
            return await interaction.response.defer()
        pages = _build_category_pages(self.bot, self.prefix, self.language, *matching)
        home = _help_home(self.bot, interaction.guild, self.prefix, self.is_staff, self.language)
        await interaction.response.edit_message(
            embed=pages[0],
            view=LanguageHelpPagesView(self.bot, self.prefix, self.is_staff, self.language, self.author_id, pages, home),
        )


class LanguageHelpHomeView(discord.ui.View):
    def __init__(self, bot: commands.Bot, prefix: str, is_staff: bool, language: str, author_id: int):
        super().__init__(timeout=180)
        self.bot = bot
        self.prefix = prefix
        self.is_staff = is_staff
        self.language = language
        self.author_id = author_id
        self.add_item(LanguageHelpSelect(bot, prefix, is_staff, language, author_id))
        search = discord.ui.Button(
            label="⌕ Search" if language == LANG_EN else "⌕ Rechercher",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        async def search_callback(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                return await interaction.response.send_message("Not your menu." if language == LANG_EN else "Ce menu ne t'appartient pas.", ephemeral=True)
            await interaction.response.send_modal(LanguageHelpSearchModal(bot, prefix, is_staff, language, author_id))
        search.callback = search_callback
        self.add_item(search)


class LanguageHelpPagesView(discord.ui.View):
    def __init__(self, bot: commands.Bot, prefix: str, is_staff: bool, language: str, author_id: int, pages: list[discord.Embed], home_embed: discord.Embed):
        super().__init__(timeout=180)
        self.bot = bot
        self.prefix = prefix
        self.is_staff = is_staff
        self.language = language
        self.author_id = author_id
        self.pages = pages
        self.home_embed = home_embed
        self.index = 0
        self.add_item(LanguageHelpSelect(bot, prefix, is_staff, language, author_id))
        prev = discord.ui.Button(label="◀", style=discord.ButtonStyle.secondary, row=1)
        home = discord.ui.Button(label="Home" if language == LANG_EN else "Accueil", emoji="🏠", style=discord.ButtonStyle.primary, row=1)
        nxt = discord.ui.Button(label="▶", style=discord.ButtonStyle.secondary, row=1)
        search = discord.ui.Button(label="Search" if language == LANG_EN else "Rechercher", emoji="🔎", style=discord.ButtonStyle.secondary, row=2)

        async def previous(interaction: discord.Interaction):
            if interaction.user.id != author_id:
                return await interaction.response.send_message("Not your menu." if language == LANG_EN else "Ce menu ne t'appartient pas.", ephemeral=True)
            self.index = max(0, self.index - 1)
            await interaction.response.edit_message(embed=self.pages[self.index], view=self)
        async def go_home(interaction: discord.Interaction):
            if interaction.user.id != author_id:
                return await interaction.response.send_message("Not your menu." if language == LANG_EN else "Ce menu ne t'appartient pas.", ephemeral=True)
            await interaction.response.edit_message(embed=self.home_embed, view=LanguageHelpHomeView(bot, prefix, is_staff, language, author_id))
        async def next_page(interaction: discord.Interaction):
            if interaction.user.id != author_id:
                return await interaction.response.send_message("Not your menu." if language == LANG_EN else "Ce menu ne t'appartient pas.", ephemeral=True)
            self.index = min(len(self.pages) - 1, self.index + 1)
            await interaction.response.edit_message(embed=self.pages[self.index], view=self)
        async def do_search(interaction: discord.Interaction):
            if interaction.user.id != author_id:
                return await interaction.response.send_message("Not your menu." if language == LANG_EN else "Ce menu ne t'appartient pas.", ephemeral=True)
            await interaction.response.send_modal(LanguageHelpSearchModal(bot, prefix, is_staff, language, author_id))
        prev.callback = previous; home.callback = go_home; nxt.callback = next_page; search.callback = do_search
        self.add_item(prev); self.add_item(home); self.add_item(nxt); self.add_item(search)


async def _localized_help_callback(cog, ctx: commands.Context, *, commande: str = None):
    bot = cog.bot
    language = await get_language(bot, ctx.guild.id if ctx.guild else None)
    conf = await bot.db.get_guild_config(ctx.guild.id) if ctx.guild else None
    prefix = conf["prefix"] if conf and conf["prefix"] else "+"
    is_staff = await cog._user_is_staff(ctx)

    if commande:
        from . import utility, help_complete
        cmd = resolve_localized_command(bot, commande, language)
        if cmd is None or (utility.is_staff_command(cmd) and not is_staff):
            if language == LANG_EN:
                text = f"I can't find `{commande}` or you don't have access to it. Use `{prefix}help` to return to the command center."
            else:
                text = f"Je ne trouve pas `{commande}` ou tu n'as pas acces a cette commande. Utilise `{prefix}aide` pour revenir au catalogue."
            return await panels.envoyer(ctx, panels.depuis_embed(embeds.error(text)))

        category = help_complete._category_for(cmd)
        category_name, _ = _category_text(category, language)
        e = embeds.brand(f"📘 {_title(cmd, language)}", _summary(cmd, language))
        if bot.user:
            e.set_thumbnail(url=bot.user.display_avatar.url)
        if language == LANG_EN:
            e.add_field(name="⌨️ Syntax", value=f"`{_command_usage(cmd, prefix, language)}`", inline=False)
            params = []
            for name, parameter in getattr(cmd, "clean_params", {}).items():
                if name in {"ctx", "context", "interaction", "self"}: continue
                params.append(f"• **{_param_name(name, language)}** — {'required' if getattr(parameter, 'required', False) else 'optional'}")
            e.add_field(name="🧩 Parameters", value="\n".join(params) if params else "No parameters.", inline=False)
            e.add_field(name="🔐 Access", value=f"{category.emoji} {category_name} • {'Staff only' if utility.is_staff_command(cmd) else 'Members'}", inline=False)
            e.set_footer(text="Only one command name is displayed for the language selected on this server.")
        else:
            e.add_field(name="⌨️ Syntaxe", value=f"`{_command_usage(cmd, prefix, language)}`", inline=False)
            params = []
            for name, parameter in getattr(cmd, "clean_params", {}).items():
                if name in {"ctx", "context", "interaction", "self"}: continue
                params.append(f"• **{_param_name(name, language)}** — {'obligatoire' if getattr(parameter, 'required', False) else 'facultatif'}")
            e.add_field(name="🧩 Parametres", value="\n".join(params) if params else "Aucun parametre.", inline=False)
            e.add_field(name="🔐 Acces", value=f"{category.emoji} {category_name} • {'Staff uniquement' if utility.is_staff_command(cmd) else 'Membres'}", inline=False)
            e.set_footer(text="Un seul nom est affiche pour chaque commande selon la langue du serveur.")
        return await panels.envoyer(ctx, panels.depuis_embed(e))

    home = _help_home(bot, ctx.guild, prefix, is_staff, language)
    return await panels.envoyer(ctx, panels.avec_composants(panels.depuis_embed(home), LanguageHelpHomeView(bot, prefix, is_staff, language, ctx.author.id)))


def _install_help_patch(bot: commands.Bot) -> None:
    help_command = bot.get_command("help")
    if help_command is None or getattr(help_command, "_sentrix_language_help", False):
        return
    original = help_command.callback
    _localized_help_callback.__name__ = getattr(original, "__name__", "help_cmd")
    _localized_help_callback.__doc__ = getattr(original, "__doc__", None)
    help_command.callback = _localized_help_callback
    help_command._sentrix_language_help = True
    logger.info("+help localise installe : un seul nom de commande affiche selon la langue du serveur.")


def _english_setup_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value)
    for source, target in SETUP_EN_REPLACEMENTS:
        text = text.replace(source, target)
    return text


def _translate_setup_embed(embed: discord.Embed) -> discord.Embed:
    embed.title = _english_setup_text(embed.title)
    embed.description = _english_setup_text(embed.description)
    for index, field in enumerate(list(embed.fields)):
        embed.set_field_at(index, name=_english_setup_text(field.name), value=_english_setup_text(field.value), inline=field.inline)
    if embed.footer and embed.footer.text:
        embed.set_footer(text=_english_setup_text(embed.footer.text), icon_url=embed.footer.icon_url or None)
    return embed


def _install_setup_patch(bot: commands.Bot) -> None:
    try:
        from . import configuration
    except Exception:
        return
    view_cls = getattr(configuration, "SetupView", None)
    if view_cls is None or getattr(view_cls, "_sentrix_language_patch", False):
        return

    original_build = view_cls.build_embed
    original_render = view_cls.render_page

    async def build_embed(self):
        embed = await original_build(self)
        language = await get_language(self.bot, self.guild_id)
        if language == LANG_EN:
            _translate_setup_embed(embed)
        if getattr(self, "page", None) == -1:
            label = "English" if language == LANG_EN else "Francais"
            embed.add_field(
                name="🌐 Language" if language == LANG_EN else "🌐 Langue",
                value=(f"Current language: **{label}**" if language == LANG_EN else f"Langue actuelle : **{label}**"),
                inline=False,
            )
        return embed

    def render_page(self):
        original_render(self)
        language = cached_language(self.bot, self.guild_id)
        if language == LANG_EN:
            for item in self.children:
                if isinstance(item, discord.ui.Button):
                    item.label = _english_setup_text(item.label)
                elif isinstance(item, discord.ui.Select):
                    item.placeholder = _english_setup_text(item.placeholder)
                    for option in item.options:
                        option.label = _english_setup_text(option.label)
                        option.description = _english_setup_text(option.description)
        if getattr(self, "page", None) != -1:
            return
        selector = discord.ui.Select(
            placeholder="🌐 Language / Langue",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="🇫🇷 Français", value=LANG_FR, description="Noms de commandes et interfaces en français"),
                discord.SelectOption(label="🇬🇧 English", value=LANG_EN, description="Command names and interfaces in English"),
            ],
            row=3,
        )
        async def language_callback(interaction: discord.Interaction):
            if not interaction.user.guild_permissions.administrator and interaction.user.id != interaction.guild.owner_id:
                return await interaction.response.send_message(
                    "Administrator permission required. / Permission Administrateur requise.", ephemeral=True
                )
            await set_language(self.bot, self.guild_id, selector.values[0])
            self.render_page()
            await interaction.response.edit_message(embed=await self.build_embed(), view=self)
        selector.callback = language_callback
        self.add_item(selector)

    view_cls.build_embed = build_embed
    view_cls.render_page = render_page
    view_cls._sentrix_language_patch = True
    logger.info("Selecteur de langue ajoute a +setup.")


class LanguageChoiceView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

        fr = discord.ui.Button(label="Français", emoji="🇫🇷", style=discord.ButtonStyle.primary, custom_id="sentrix:language:fr")
        en = discord.ui.Button(label="English", emoji="🇬🇧", style=discord.ButtonStyle.secondary, custom_id="sentrix:language:en")

        async def choose(interaction: discord.Interaction, language: str):
            if interaction.guild is None:
                return
            member = interaction.user
            if not isinstance(member, discord.Member) or (not member.guild_permissions.administrator and member.id != interaction.guild.owner_id):
                return await interaction.response.send_message(
                    "Administrateur uniquement. / Administrators only.", ephemeral=True
                )
            await set_language(self.bot, interaction.guild.id, language)
            if language == LANG_EN:
                e = embeds.success("English is now the server language. SentriX commands, panels, errors, setup, verification, security and other supported interfaces are displayed in English.", title="🇬🇧 Language selected")
            else:
                e = embeds.success("Le français est maintenant la langue du serveur. Les noms dans `+help` et l'interface de configuration sont affichées en français.", title="🇫🇷 Langue sélectionnée")
            await panels.editer(interaction.response, panels.depuis_embed(e))

        async def fr_callback(interaction: discord.Interaction): await choose(interaction, LANG_FR)
        async def en_callback(interaction: discord.Interaction): await choose(interaction, LANG_EN)
        fr.callback = fr_callback; en.callback = en_callback
        self.add_item(fr); self.add_item(en)


async def _find_prompt_channel(guild: discord.Guild) -> discord.TextChannel | None:
    candidates: Iterable[discord.TextChannel] = []
    if guild.system_channel:
        candidates = [guild.system_channel, *guild.text_channels]
    else:
        candidates = guild.text_channels
    seen = set()
    for channel in candidates:
        if channel.id in seen:
            continue
        seen.add(channel.id)
        me = guild.me
        if me is None:
            continue
        perms = channel.permissions_for(me)
        if perms.view_channel and perms.send_messages and perms.embed_links:
            return channel
    return None


# Le choix de langue à l'arrivée est intégré au message d'accueil (cogs/guild_arrival.py,
# boutons Français / English) : plus de second message « Choose your language ».


def _nom_reellement_utilisable(bot: commands.Bot, prefere: str, secours: str) -> str:
    """Le nom préféré s'il résout vraiment sur ce bot, sinon le nom canonique.

    Un libellé écrit en dur finit toujours par mentir : la surface des
    commandes est nettoyée au boot, et les alias linguistiques n'y survivent
    pas tous. On demande donc au bot, au moment d'écrire la phrase.
    """
    try:
        vise = bot.get_command(prefere)
        canonique = bot.get_command(secours)
        if vise is not None and (canonique is None or vise is canonique):
            return prefere
    except Exception:
        logger.debug("Résolution du nom de commande impossible, repli sur %s.", secours, exc_info=True)
    return secours


async def texte_accueil_mention(bot: commands.Bot, guild) -> tuple[str, str]:
    """(titre, texte) de la réponse à une mention nue, dans la langue du serveur.

    Vit ici parce que la langue et la résolution des noms de commandes y vivent
    déjà ; l'unique appelant est le pipeline V5, seule autorité pour ce cas.
    """
    guild_id = getattr(guild, "id", None)
    language = await get_language(bot, guild_id)
    prefix = "+"
    if guild_id is not None:
        try:
            conf = await bot.db.get_guild_config(guild_id)
            if conf and conf["prefix"]:
                prefix = conf["prefix"]
        except Exception:
            logger.debug("Préfixe du serveur illisible, repli sur « + ».", exc_info=True)
    aide = _nom_reellement_utilisable(bot, "aide" if language != LANG_EN else "help", "help")
    config = _nom_reellement_utilisable(bot, "configurer" if language != LANG_EN else "setup", "setup")
    if language == LANG_EN:
        return (
            "👋 Need help?",
            f"My prefix here is **`{prefix}`**. Use **`{prefix}{aide}`** for commands "
            f"or **`{prefix}{config}`** for server setup.",
        )
    return (
        "👋 Besoin d'aide ?",
        f"Mon préfixe ici est **`{prefix}`**. Utilisez **`{prefix}{aide}`** pour les commandes "
        f"ou **`{prefix}{config}`** pour configurer le serveur.",
    )


async def _mention_help(bot: commands.Bot, message: discord.Message) -> None:
    if message.author.bot or bot.user is None:
        return
    content = str(message.content or "").strip()
    if content not in {f"<@{bot.user.id}>", f"<@!{bot.user.id}>"}:
        return
    key = int(message.author.id)
    now = time.monotonic()
    stamps = getattr(bot, "_sentrix_language_mention_stamps", {})
    if now - stamps.get(key, 0.0) < 5.0:
        return
    stamps[key] = now
    bot._sentrix_language_mention_stamps = stamps
    language = await get_language(bot, message.guild.id if message.guild else None)
    prefix = "+"
    if message.guild:
        conf = await bot.db.get_guild_config(message.guild.id)
        if conf and conf["prefix"]:
            prefix = conf["prefix"]
    # Les noms sont résolus SUR LE BOT, jamais écrits en dur. Ce message
    # annonçait « +aide » et « +configurer » : mesuré sur le bot booté, les deux
    # sont introuvables — help et setup n'ont aucun alias une fois la surface
    # nettoyée. Envoyer quelqu'un vers une commande qui n'existe pas est pire
    # que de ne rien dire, et un nom écrit en dur recommencera au prochain
    # changement de surface.
    help_name = _nom_reellement_utilisable(bot, "aide" if language != LANG_EN else "help", "help")
    setup_name = _nom_reellement_utilisable(bot, "configurer" if language != LANG_EN else "setup", "setup")
    if language == LANG_EN:
        title = "👋 Need help?"
        text = f"My prefix here is **`{prefix}`**. Use **`{prefix}{help_name}`** for commands or **`{prefix}{setup_name}`** for server setup."
    else:
        title = "👋 Besoin d'aide ?"
        # Vouvoiement : registre unique du dépôt (tests/test_registre_editorial).
        text = f"Mon préfixe ici est **`{prefix}`**. Utilisez **`{prefix}{help_name}`** pour les commandes ou **`{prefix}{setup_name}`** pour configurer le serveur."
    try:
        await panels.envoyer(message.channel, panels.depuis_embed(embeds.neutral(title, text)), allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.HTTPException):
        pass


def _install_listeners(bot: commands.Bot) -> None:
    if getattr(bot, "_sentrix_language_listeners", False):
        return

    async def ready():
        try:
            await _ensure_table(bot)
            for guild in bot.guilds:
                await get_language(bot, guild.id)
        except Exception:
            logger.exception("Prechargement des langues impossible.")

    # Plus de réponse séparée à une mention nue. Elle en produisait une DEUXIÈME,
    # après celle du pipeline V5 — mesuré sur le bot booté : « Je suis là… »
    # suivi de l'embed « Besoin d'aide ? ». cogs/common_command_names avait déjà
    # neutralisé sa propre copie pour cette raison ; celle-ci avait survécu.
    # V5 appelle maintenant texte_accueil_mention() pour garder le contenu utile
    # — préfixe, commandes réellement chargées, langue du serveur.
    bot.add_listener(ready, "on_ready")
    try:
        bot.add_view(LanguageChoiceView(bot))
    except Exception:
        logger.debug("Vue langue persistante deja enregistree ou indisponible.", exc_info=True)
    bot._sentrix_language_listeners = True


async def install(bot: commands.Bot) -> None:
    """Installation idempotente, rappelee apres chaque extension chargee."""
    await _ensure_table(bot)
    _install_listeners(bot)
    added = install_language_aliases(bot)
    _install_help_patch(bot)
    _install_setup_patch(bot)
    if added:
        logger.info("%s alias linguistiques lies aux commandes existantes (aucun doublon d'objet commande).", added)

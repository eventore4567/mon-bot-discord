"""Commandes masquées de /help et du menu « / » faute d'usage — une seule liste.

Décision de Jayden du 16/10/2026, sur l'usage réel de production (rapport
``cogs/command_usage_report``, journal ``command_logs``) : du 05/08 au 16/10/2026,
1 855 exécutions sur 44 serveurs ; 164 commandes utilisées sur 440, 273 jamais.

Masquer n'est PAS supprimer : chaque commande d'ici reste utilisable en préfixe
(``+nom``), avec exactement les mêmes contrôles d'accès, et ``+help nom`` affiche
toujours sa fiche. Elle disparaît seulement des pages de l'aide et du menu « / ».
Pour en remettre une : la retirer de ``MASQUEES``.

La sélection actuelle contient exactement 132 routes du catalogue slash, dont 26 routes de jeux ; 40 routes de jeux restent visibles. Une source
qui n'avait déjà aucune route dans le catalogue ne compte pas dans ce total : en
particulier, un paramètre comme ``nombre=100`` de ``/clear`` n'est évidemment pas
une commande. Les commandes essentielles de modération, sécurité, journaux,
tickets, musique et les jeux représentatifs restent dans le menu slash.

Parmi les commandes jamais utilisées, n'ont PAS été masquées :
* modération, sécurité et urgence (53) — ne pas servir en temps calme ne les
  rend pas inutiles pendant un raid (panic, quarantine, tempban, antinuke…) ;
  plus ``note`` et ``watch`` (outils staff) et ``feedback`` (le retour des membres) ;
* commandes de moins d'un mois (46) : pas encore eu le temps de servir ;
* compléments d'une fonction utilisée (76) : ``play`` sert, donc ``music skip``
  reste ; ``giveaway create`` sert, donc ``giveaway end`` reste, etc. ;
* découvertes depuis moins d'un mois (18) : events et tournois rendus visibles le
  26/09 (852aae7d), sticky, schedule et starboard publiés le 08/10 (7a36366d).
  « Jamais utilisée » ne vaut rien pour une commande que personne ne voyait.
  Celles rendues visibles le 09/09 (8dd4b484 : buy, sell, pay…) ont eu 37 jours.
"""
from __future__ import annotations

#: SUPPRIMÉES le 21/12/2026 (Jayden : « supprime au minimum 50 commandes »).
#: Relevé de production du 21/12 : aucune exécution depuis le 05/08/2026 (3 116
#: exécutions, 93 serveurs). Chacune est un doublon, un outil interne ou un réglage
#: qui a son écran ; les données restent en base.
#: Gardées malgré zéro usage : urgence et sécurité, musique du lecteur, économie de
#: base, jeux du panneau public, et les « giveaway-… » que « giveaway … » appelle.
SUPPRIMEES_2026_12_21: frozenset[str] = frozenset({
    # Réactions sociales : « fun <action> @membre » les fait toutes
    "compliment", "dance", "hug", "poke", "roast", "ship", "slap", "tickle", "wave",
    # Événements jamais créés
    "event-create", "event-cancel", "event-join", "event-leave", "event-list",
    # Modèles d'embed (embed create / edit / send / list / delete / message restent)
    "embed duplicate", "embed export", "embed import", "embed preview", "embed rename",
    # Doublons de « rolepanel » et du panneau ouvert par « sticky »
    "reactionrole-add", "reactionrole-list", "reactionrole-remove",
    "sticky add", "sticky edit", "sticky list", "sticky remove",
    # Réputation : « rep » et « reputation » restent
    "repadd", "repconfig", "rephistory", "repremove", "represet",
    # Outils du propriétaire global
    "alias", "set-nickname", "syncbl", "unsyncbl", "command-stats", "economy-audit",
    # Tickets : « ticket-reopen » et « ticketstats » restent
    "reopenticket", "ticketreopenwindow", "ticketstaffstats",
    # Suite staff : « staff », « member », « note », « case » et « modhistory » restent
    "handover", "staff-audit", "staff-diagnostic", "staff-history", "staff-proof", "staff-reminder",
    # Divers
    "verification-calibration", "verification-review",
    "invitebonushistory", "sync-invites",
    "mots-interdits-ajouter", "mots-interdits-retirer",
    "music playlist clear", "music playlist rename", "music playlist show",
})

#: SUPPRIMÉES le 23/12/2026 (Jayden : « supprimer les commandes inutiles, obsolètes
#: ou redondantes »). Aucune fonction perdue : chacune a déjà son écran ou son bouton.
SUPPRIMEES_2026_12_23: frozenset[str] = frozenset({
    # /leaderboard réunit niveaux, économie, messages, vocal et invitations
    "leaderboard-levels", "economyleaderboard",
    # Récompenses et interrupteur : /setup et le dashboard, page Niveaux
    "set-level-role", "remove-level-role", "level-system",
    # Diagnostic d'un ancien bug : « set-xp » remet niveau et XP d'accord
    "levelcheck", "levelrepair",
    # Jeux lancés depuis le panneau d'activités (cogs/economy_panel_builder.py)
    "connect4", "guessrace", "lastmessage", "numberduel",
    "quizduel", "reactionduel", "tictactoe", "triviastart", "gametop",
    # Boutique de rôles : /setup → Économie (cogs/economy_setup.py)
    "shoprole list", "shoprole price", "shoprole remove",
})

RELEVE = "2026-10-20"
PERIODE = ("2026-08-05", "2026-10-16")

MASQUEES: frozenset[str] = frozenset({
    # Masquées du menu slash, jamais supprimées de leurs commandes préfixées +.
    "achievements",
    "add-xp",
    "adventure",
    "ai memory",
    "ai model",
    "announce",
    "archery",
    "bot-leave",
    "bot-servers",
    "bot-status",
    "buy",
    "challenges",
    "changelog",
    "channelinfo",
    "choose",
    "code",
    "collec",
    "colorquiz",
    "command-stats",
    "config-history",
    "correct",
    "crown",
    "detective",
    "economy",
    "economyleaderboard",
    "embed duplicate",
    "embed export",
    "embed import",
    "embed message",
    "embed rename",
    "emoji-list",
    "emojiquiz",
    "event-leave",
    "event-list",
    "explore",
    "fact-check",
    "footer",
    "gamble",
    "gamestats",
    "ghost",
    "give-money",
    "giveaway blacklist",
    "giveaway list",
    "giveaway unblacklist",
    "highlow",
    "hunt",
    "ice",
    "image-prompt",
    "improve",
    "infinit resume",
    "infinit status",
    "invite-codes",
    "invite-history",
    "invite-info",
    "invite-label",
    "invite-rank",
    "invite-retention",
    "invite-search",
    "invite-sources",
    "invite-stats",
    "invite-unlabel",
    "invitebonushistory",
    "lava",
    "logevent",
    "logevent off",
    "logevent on",
    "market",
    "market-buy",
    "market-cancel",
    "market-find",
    "market-history",
    "market-my",
    "market-sell",
    "minesweeper",
    "mining",
    "notifs-list",
    "notifs-status",
    "pay",
    "permissions liste",
    "potion",
    "profilecard",
    "reactionrole-list",
    "reminder-cancel",
    "reminder-list",
    "remove-level-role",
    "removebonusinvites",
    "rephistory",
    "repleaderboard",
    "reset-economy",
    "reset-invites",
    "reset-levels",
    "rob",
    "rolepanel-refresh",
    "roll",
    "safe",
    "say",
    "schedule-list",
    "scramble",
    "sell",
    "sentrixpro badges",
    "sentrixpro goal",
    "sentrixpro live",
    "sentrixpro season",
    "server-audit",
    "server-growth",
    "server-health",
    "server-managed",
    "set-bio",
    "set-bot",
    "set-level-role",
    "set-xp",
    "setstatus",
    "shoprole add",
    "shoprole list",
    "shoprole price",
    "shoprole remove",
    "starboard-off",
    "status-rotate",
    "sticky-every",
    "suggestion-status",
    "summarize",
    "sync-invites",
    "syncbl",
    "systemstatus",
    "theme",
    "tournament-join",
    "tournament-list",
    "treasure",
    "voice-limit",
    "voice-name",
    "voice-time",
    "voice-transfer",
    "weekly",
    "wordgame",
    "zombie",
}) | SUPPRIMEES_2026_12_21 | SUPPRIMEES_2026_12_23


def masquee(nom: str) -> bool:
    """Hors de l'aide et du menu « / » : seules les commandes supprimées.

    Le 28/10/2026, Jayden décide de passer à 100 % « / » : « transforme les
    commandes qui n'ont pas encore d'équivalent / pour ne perdre aucune
    fonctionnalité ». Une masquée gardée n'existait plus qu'en « + » ; elle
    revient dans le menu, sinon le retrait du préfixe la rendrait inaccessible.
    ``MASQUEES`` reste le relevé d'usage du 16/10.
    """
    nom = str(nom or "").strip().casefold()
    # « logevent on » : sous-commande d'une racine supprimée, disparue avec elle.
    return nom in MASQUEES and (nom in SUPPRIMEES or nom.split(" ")[0] in SUPPRIMEES)


__all__ = ["MASQUEES", "masquee", "RELEVE", "PERIODE"]


#: SUPPRIMÉES (Jayden, 28/10/2026 : « n'ajoute pas de commandes, rends-les
#: identiques et supprime des commandes, minimum 50 »). Toutes viennent de
#: MASQUEES — jamais utilisées en production, déjà absentes de l'aide et du
#: menu « / » — et n'existaient donc qu'en « + » : les retirer rapproche les
#: deux surfaces. Les données (marché, invitations, profils…) restent en base.
#: Restent volontairement : sécurité, modération, tickets, économie de base,
#: compléments de fonctions utilisées et tous les jeux cités dans le brief V6.
SUPPRIMEES: frozenset[str] = frozenset({
    # Jeux hors de la liste du brief
    "adventure", "archery", "collec", "colorquiz", "crown", "detective", "emojiquiz",
    "explore", "highlow", "hunt", "ice", "lava", "potion", "safe", "scramble",
    "treasure", "wordgame",
    # Marché entre membres
    "market", "market-buy", "market-cancel", "market-find", "market-history",
    "market-my", "market-sell",
    # Variantes d'invitations (+invites et +invite-leaderboard restent)
    "invite-codes", "invite-history", "invite-info", "invite-label", "invite-rank",
    "invite-retention", "invite-search", "invite-sources", "invite-stats", "invite-unlabel",
    # Rapports serveur et sous-commandes « pro »
    "server-audit", "server-growth", "server-health", "server-managed",
    "sentrixpro badges", "sentrixpro goal", "sentrixpro live", "sentrixpro season",
    # Divers
    "achievements", "challenges", "changelog", "choose", "emoji-list", "roll", "theme",
    "footer", "say", "systemstatus", "logevent", "notifs-list", "notifs-status", "profilecard",
}) | SUPPRIMEES_2026_12_21 | SUPPRIMEES_2026_12_23


#: OUTILS DU PROPRIÉTAIRE GLOBAL retirés (Jayden, 29/10/2026 : « supprime les
#: trucs owner pour le moment »), avant le passage à 100 % « / ». Les données
#: restent en base (liste noire globale comprise) et le blocage des utilisateurs
#: déjà en liste noire continue de s'appliquer ; seules les commandes partent.
#: « footer » et « theme » étaient déjà dans SUPPRIMEES.
OUTILS_PROPRIETAIRE_RETIRES: frozenset[str] = frozenset({
    "bl", "blinfo", "editbl", "unbl",
    "sync", "syncguild", "health", "reset-logs-all", "wipe-server",
    "bot-leave", "bot-servers", "set-bot", "setstatus", "status-rotate",
})

# Cahier des charges — SentriX

| | |
|---|---|
| **Produit** | SentriX, bot Discord tout-en-un et son dashboard web |
| **Propriétaire** | Jayden (propriétaire global du bot) |
| **Version du document** | 1.0 — 12/12/2026 |
| **Statut** | Décrit l'existant et fixe les règles pour la suite |

Ce document dit **ce que SentriX doit faire**, **comment il doit se comporter** et **à quelles règles obéit son développement**. Il sert de référence pour accepter ou refuser un changement. Le détail technique (couches, patches, audits) reste dans les autres fichiers de `docs/`.

---

## 1. Contexte et objectifs

### 1.1 Contexte

Un serveur Discord a besoin de modération, de sécurité, de logs, de tickets, d'animation et d'outils de gestion. D'habitude, ces fonctions sont réparties entre plusieurs bots qui se marchent dessus. SentriX les regroupe dans un seul bot, configurable serveur par serveur, avec un dashboard web pour ceux qui ne veulent pas retenir des commandes.

### 1.2 Objectifs

1. **Protéger** le serveur : bloquer spam, liens dangereux, insultes, raids et destructions (nuke) avant qu'ils fassent des dégâts, et réparer ce qui a été cassé.
2. **Tracer** tout ce qui compte : chaque action importante laisse un log lisible qui dit **qui**, **quoi**, **où** et **quand**.
3. **Simplifier** la gestion : un seul centre de configuration (`/setup`), un dashboard web, des réponses claires en français.
4. **Animer** la communauté : niveaux, économie, jeux, giveaways, événements, notifications sociales.
5. **Ne jamais perdre de données** : désactiver un module ou redémarrer le bot ne supprime rien.

### 1.3 Indicateurs de réussite

| Indicateur | Cible |
|---|---|
| Commandes cassées au balayage (`tools/command_sweep.py --strict`) | **0** |
| Suite de tests | 100 % verte, aucun test désactivé |
| Délai entre une destruction (nuke) et la sanction de son auteur | quelques secondes, jamais plusieurs minutes |
| Action importante sans log | **0** (`tools/log_trace_sweep.py --strict`) |
| Disponibilité | une instance de secours prête à prendre le relais |

---

## 2. Acteurs

| Acteur | Ce qu'il fait |
|---|---|
| **Propriétaire global** | Possède le bot. A accès aux commandes réservées (`+panels restart`, outils de diagnostic). N'est jamais sanctionné par les protections automatiques. |
| **Propriétaire du serveur** | Contrôle total sur son serveur, configuration comprise. Immunisé contre l'anti-nuke de son propre serveur. |
| **Administrateur** | Configure les modules (`/setup`, dashboard), gère la whitelist et les accès. |
| **Modérateur** | Sanctionne (warn, mute, kick, ban), consulte les logs, gère les tickets. |
| **Membre** | Utilise les commandes publiques : niveaux, économie, jeux, tickets, IA si activée. |
| **Bot ou compte de confiance** | Inscrit sur la whitelist de sécurité, ignoré par l'AutoMod, l'anti-raid et l'anti-nuke. |
| **Attaquant** | Compte ou bot qui raide, spamme ou détruit. Doit être stoppé et apparaître dans le rapport. |

---

## 3. Périmètre fonctionnel

Chaque module peut être **ACTIF** ou **INACTIF** depuis `/setup`. Un module inactif garde sa configuration et ses données.

### 3.1 Centre de configuration (`/setup`, `+setup`)

- Affiche l'état réel de chaque module.
- Sépare deux choses : les **permissions du bot** et l'**accès aux commandes** des membres.
- Avant de réactiver un module, vérifie les salons, les rôles et les permissions nécessaires. S'il manque quelque chose, il refuse en disant quoi corriger.
- La **réinitialisation** est séparée de la désactivation et demande de taper `RESET`. Elle garde les données des membres : XP, niveaux, soldes, historiques.
- **Règle produit :** toute nouvelle fonction va dans `/setup` ou dans une commande existante. **On ne crée pas de nouvelle commande.**

### 3.2 Accès aux commandes

- La même règle s'applique aux commandes `+` et `/`.
- Commandes publiques pour les membres, commandes de modération pour les rôles de modération, gestion réservée aux administrateurs et au propriétaire.
- Un rôle peut recevoir une autorisation ou un refus sur une commande précise.
- SentriX ne contourne jamais la hiérarchie des rôles Discord.
- Si une commande est refusée, le message dit pourquoi : module coupé, accès, permission du membre, permission du bot ou hiérarchie.

### 3.3 Modération

- **Sanctions :** warn, unwarn, clearwarns, mute et timeout, unmute, kick, ban, tempban, hackban, unban.
- **Gestion des salons :** clear, lock, unlock, lockdown, slowmode, hide.
- **Rôles et pseudos :** giverole, delrole, massrole, roleall, nickname.
- Chaque sanction :
  - vérifie la hiérarchie : on ne sanctionne ni le propriétaire, ni un rôle égal ou supérieur, ni le bot ;
  - envoie un MP au membre sanctionné quand c'est possible ;
  - crée **un seul** log de modération avec le modérateur, la cible, la raison et la durée.
- Historique : warnings, history, sanctionmsg, modcenter.

### 3.4 Sécurité

#### AutoMod

- **Filtres activables un par un :** liens externes, invitations, arnaques et phishing, flood et messages répétés, bots non autorisés, mots bloqués, mentions de masse.
- **Modération par IA des insultes, en tenant compte du contexte.** Une menace de violence de groupe, par exemple « faire une purge des enfants », est traitée comme une menace, même sans insulte.
- Chaque déclenchement produit un log Sécurité : membre, filtre, message, action prise.

#### Anti-raid

- Repère les vagues d'arrivées, les comptes trop récents et les comptes doubles (alts).
- Peut passer le serveur en mode raid ou en lockdown, et activer la vérification.

#### Anti-nuke

- Surveille les créations, suppressions et modifications de salons et de rôles, les permissions de salons, les attributions de rôles, les bans en masse, les webhooks créés et les changements du serveur.
- **Qui l'a fait :** il lit le journal d'audit de Discord.
  - Si Discord limite les requêtes (erreur 429), les lectures se partagent entre les détections et ne bloquent pas la file.
  - Si l'auteur ne peut pas être identifié, la détection ne tombe pas en mode permissif : elle réessaie.
- **Sanction :** l'auteur est banni ou perd ses rôles, sauf s'il est whitelisté, propriétaire du serveur ou propriétaire global.
- **Réparation :**
  - ce qui a été supprimé est recréé à partir des instantanés (filet de sécurité).
  - chaque salon revient dans sa catégorie d'origine, y compris quand la catégorie a été supprimée avant lui.
- **Rapport :**
  - **un seul « Rapport de raid »**, envoyé quand le calme revient (20 s sans nouvelle étape, au plus 180 s après le début) ;
  - il contient les comptes en cause, la chronologie avec l'heure de chaque étape et le résultat de chaque sanction ;
  - une sanction **ratée** est signalée **tout de suite**, sans attendre le rapport.
- **Whitelist :** gérée dans `/setup` ou avec `+whitelist` et `+unwhitelist`.

#### Vérification

- Vérification à l'arrivée (bouton, captcha, salon piège), avec un rôle donné une fois la vérification réussie.
- Preuves : proofsetup, proofpanel, proof.

### 3.5 Logs

Un interrupteur global, puis **une route par type**, chacune avec son salon et son bouton de test.

| Type | Contenu attendu |
|---|---|
| Messages | Supprimés et modifiés (avant/après), pièces jointes et images récemment supprimées, suppressions multiples regroupées en **une** carte avec leur auteur. |
| Membres | Arrivées (date de création du compte), départs, changements de pseudo, rôles ajoutés ou retirés, **par qui**. |
| Modération | Warn, timeout (durée et **raison**), kick, ban, unban, avec le modérateur. |
| Rôles | Création, suppression, modification (avant/après), par qui. |
| Salons | « Le salon **vocal #lien dans Catégorie** a été créé/modifié/supprimé par @modo », avec les changements et les permissions modifiées. |
| Vocal | Entrée, sortie, **déplacé de #A à #B par @modo**, **déconnecté par @modo**, **rendu muet / mis en sourdine par @modo**. Les changements faits par le membre lui-même sont formulés comme tels. |
| Tickets | Ouverture, prise en charge, fermeture, transcript. |
| Sécurité | AutoMod, anti-spam, anti-raid, rapport anti-nuke. |
| Serveur | Nom, icône, paramètres, emojis, stickers, invitations, webhooks. |

**Règles de lisibilité, obligatoires :**

- une phrase en français qui se lit d'un coup : sujet, action, cible, auteur ;
- toutes les mentions sont cliquables (`@membre`, `#salon`, `@&rôle`) quand l'objet existe encore ;
- pas d'information en double ;
- si l'auteur est introuvable dans le journal d'audit, le log le dit au lieu d'accuser quelqu'un à tort ;
- un type de log désactivé reste désactivé après redémarrage ;
- une rafale d'événements donne **une carte groupée**, jamais des centaines de notifications.

### 3.6 Tickets

- Panels, types de tickets, rôles support, catégories, formulaires (`/tickets`, `+ticketsetup`).
- Cycle de vie : ouverture, prise en charge, fermeture, réouverture (`+reopen`), transcript (`+transcript`).
- Couper le module bloque les nouvelles ouvertures sans supprimer l'existant.

### 3.7 Bienvenue et départ

- Salon, titre, texte, bannière, avatar, nombre de membres, autorôle, test sans ping.
- Un modèle propre est utilisé par défaut.
- **SentriX ne crée jamais automatiquement de salon de bienvenue.** Sans salon choisi, il utilise le salon système s'il est accessible.

### 3.8 Rôles

- Panels de rôles par réaction ou par bouton (reaction role, rolepanel), rôles de notification.
- Sticky roles : rendus au membre qui revient.
- Règles de rôles automatiques.

### 3.9 Niveaux et économie

- **Niveaux :**
  - XP par message, rôles de récompense (set-level-role), classement (`/leaderboard`, top-levels), succès et défis ;
  - commandes staff : addxp, setxp, resetxp, toujours journalisées.
- **Économie :**
  - solde, banque (deposit, withdraw), daily, weekly, work, boutique (shop, buy, sell, shoprole), marché, inventaire ;
  - monnaie personnalisable : nom au singulier, au pluriel, symbole.
- Couper ces modules n'efface jamais les données.

### 3.10 Jeux et animation

- **Mini-jeux :** blackjack, slots, coinflip, connect4, tictactoe, pendu, démineur, trivia, courses (mots, maths, emojis), duels, combat de boss, pêche, minage, et d'autres.
- Mises liées à l'économie, avec contrôle du solde.
- Giveaways avec protection contre les comptes doubles, événements, tournois, sondages, suggestions, rappels, messages programmés et récurrents, compteur infini.

### 3.11 Notifications sociales

- Sources indépendantes (YouTube, Twitch, TikTok, etc.). Chacune a son salon, son rôle, son texte et son image.
- Ajouter une source ne remplace pas les autres. Liste paginée au-delà de 25 sources.

### 3.12 IA

- Interrupteur principal et sous-fonctions indépendantes : conversation, commandes IA (traduire, corriger, résumer, expliquer du code, vérifier un fait), analyse d'images, génération d'images.
- Sans clé API configurée, le bot l'indique clairement au lieu d'échouer en silence.

### 3.13 Vocal et musique

- Salons vocaux temporaires, musique (play, music), panneau vocal.

### 3.14 Outils serveur et dashboard

- Infos : serverinfo, userinfo, channelinfo, botinfo, avatar, stats, invites.
- Embeds, emojis, sauvegarde et restauration (backup, restore), audit de sécurité.
- **Configuration de la structure du serveur** depuis le dashboard uniquement : elle modifie le serveur actuel et réutilise l'existant.
  - La maintenance automatique est **INACTIVE par défaut**.
  - Un redémarrage ne doit jamais modifier un serveur.
- **Dashboard web :**
  - connexion OAuth Discord ;
  - configuration de tous les modules ;
  - pages publiques (`/`, `/sentrix`, `/dashboard-sentrix`) et pages d'administration privées, non indexées.

---

## 4. Exigences non fonctionnelles

### 4.1 Langue et ton

- Toutes les réponses sont en **français**, en **vouvoyant** l'utilisateur.
- Les messages d'erreur disent ce qui s'est passé et comment corriger, sans jargon technique.

### 4.2 Fiabilité

- **Aucune perte de données :**
  - désactiver, réinitialiser la configuration, sanctionner un membre ou redémarrer ne supprime ni XP, ni solde, ni historique ;
  - les volumes de données (`/data`) ne sont jamais supprimés.
- Toute interaction répond dans les 3 secondes, ou fait patienter l'utilisateur avec `defer`.
- Une erreur dans un écouteur ne doit pas faire perdre le log entier : on retire l'information manquante, on garde le reste.

### 4.3 Performance et montée en charge

- Les limites de débit de Discord (erreurs 429) ne doivent jamais bloquer une protection.
- Les rafales (raid, purge, ban avec suppression des messages) sont regroupées pour ne pas saturer le salon de logs ni Discord.

### 4.4 Disponibilité

- Deux instances : `mon-bot-discord` (principale) et `sentrix-standby` (secours).
- Une seule session Discord est active à la fois. Le choix entre les deux instances passe par Redis. Les instantanés de la base sont stockés dans Postgres (voir `docs/SENTRIX_FAILOVER_RAILWAY.md`).
- La branche `standby-stable` n'est déplacée que par le workflow GitHub.

### 4.5 Sécurité

- **Secrets :** le token Discord, les clés API et le secret OAuth restent dans les variables d'environnement. Ils ne sont jamais commités, jamais affichés et jamais recopiés.
- **Intents :** seuls ceux nécessaires sont demandés (membres, contenu des messages).
- **Permissions :** chaque commande sensible vérifie côté serveur les droits de celui qui l'utilise.
- **Immunités :** le propriétaire global et le propriétaire du serveur ne sont jamais sanctionnés par les protections automatiques.

### 4.6 Données

- SQLite en mode WAL, par serveur et par membre. Instantanés vers Postgres pour la reprise.
- Les données d'un serveur ne sont jamais visibles depuis un autre.

---

## 5. Architecture (résumé)

| Élément | Choix |
|---|---|
| Langage | Python, `discord.py` |
| Commandes | Slash (`/`) et préfixe (`+` par défaut), avec la même règle d'accès |
| Organisation | Cogs dans `cogs/`, utilitaires dans `utils/`, cœur dans `core/`, dashboard dans `web/` |
| Données | SQLite (WAL), avec instantanés dans Postgres |
| Coordination | Redis pour choisir l'instance active (leader) |
| Hébergement | Railway, projet `selfless-tenderness` |
| Logs | `utils/log_service` pour l'envoi, `utils/wide_logs` pour les phrases |

Le détail des couches est dans `docs/CARTE_DES_COUCHES.md`.

---

## 6. Règles de développement et de livraison

### 6.1 Cycle d'un changement

1. Développer le changement.
2. Écrire les tests ciblés et **prouver que chaque nouveau test échoue sur l'ancien code**.
3. Lancer la suite complète, puis `tools/command_sweep.py --strict` (0 commande cassée).
4. Commiter et pousser **uniquement** sur `claude/clever-wozniak-lttwgt`.
5. Ouvrir une PR vers `dashboard-refonte-2026-09`.
6. **Attendre l'avis de Codex** et corriger chacune de ses remarques avant de merger.
7. Merger, puis vérifier les déploiements de `mon-bot-discord` et de `sentrix-standby`.
8. Fournir une liste de tests numérotée, en français, pour le propriétaire.

### 6.2 Interdits

- Désactiver, sauter ou mettre en quarantaine un test pour obtenir une suite verte. Un test qui décrit un ancien comportement est **mis à jour, avec une explication**.
- Faire un force push, ou pousser sur une autre branche que celle prévue.
- Créer une nouvelle commande.
- Pousser de nouveaux commits pendant qu'une PR du pipeline attend son merge.
- Mettre un secret dans le code, un commit ou un message.
- Supprimer un volume Railway.
- Contourner un refus d'accès à un outil (par exemple la lecture des variables Railway).

### 6.3 Qualité

- Le changement le plus petit qui résout complètement le problème. Pas de code « pour plus tard ».
- Un bug se corrige une fois, à sa source, dans le code partagé.
- Toute logique non triviale (branche, sécurité, argent, données) a son test.

---

## 7. Critères d'acceptation

Un changement est accepté quand **toutes** ces conditions sont remplies :

1. La suite complète passe, sans aucun test désactivé.
2. Le balayage des commandes trouve 0 commande cassée.
3. Codex n'a plus de remarque non traitée.
4. Les deux déploiements sont en succès.
5. Le propriétaire a reçu la liste des tests à faire, et ce qui n'a pas été vérifié est dit clairement.

---

## 8. Hors périmètre

- Créer un nouveau serveur Discord : un bot ne peut pas le faire à la place de l'utilisateur.
- Les commandes de création de serveur (`+create…`) : retirées, remplacées par le dashboard.
- Modifier un serveur automatiquement au démarrage.
- Les actions financières réelles : l'économie du bot est fictive.

---

## 9. Points ouverts

| Sujet | État |
|---|---|
| Cause exacte du retard de l'anti-nuke lors du raid du 12/12/2026 | Cause plausible corrigée (file d'audit bloquée par les erreurs 429), non prouvée |
| Logs AutoMod, tickets, jeux et économie | Pas encore revus pour la lisibilité |
| MP au propriétaire pendant un raid | Encore un MP par bot sanctionné, à regrouper si besoin |
| Kicks en masse : pas encore surveillés par l'anti-nuke | À décider |
| Bannière et republication des autres types de panels | En attente |

---

## Annexe A — Commandes existantes

Liste issue du balayage du 11/12/2026 (`reports/command_sweep.md`) : 259 commandes et sous-commandes testées.

**Préfixe `+` :**
addemoji, addxp, afk, ai, aitrad, antibot, antilink, antinuke, antiraid, antiscam, antispam, audit, avatar, backup, badges, balance, ban, banque, bio, blackjack, bomb, bossfight, botinfo, bugreport, buy, cancelreminder, carte, challenges, channelinfo, checklevel, checkup, classement, clear, clearwarns, code, coinflip, connect4, correct, daily, delemoji, delrole, deposit, disconnect, dm, doors, dragon, duel, duelnum, duelquiz, duelreac, eco-system, embed, emogi, emojiorder, emojirace, event, events, factcheck, fasttype, fishing, gamble, gametop, ghost, give, giveaway, giverole, gprofil, greroll, gstats, guess, guessrace, hackban, hangman, help, hide, history, image, improve, infini, info, inventory, invited-by, invited-list, invites, joinevent, jointournament, kick, lastmsg, leaveevent, level, level-system, lock, lockdown, logsearch, maintenance, market, massrole, mathquiz, mathrace, mbuy, mcancel, members, mfind, mhisto, minesweeper, mining, mmine, modcenter, msell, music, mute, nickname, notif, panels, panic, pay, permissions, ping, play, poll, pro, progress, prompt, proof, proofadd, proofdel, prooflist, proofpanel, proofreset, proofsetup, proofstatus, raidprotect, remind, reminders, remove-level-role, reopen, rep, rephistory, report, reputation, reseteco, resetxp, restore, rob, role, roleall, roles, rps, sanctionmsg, saudit, schedule-cancel, schedule-list, schedule-send, security, security-repair, sell, sentrix, serverinfo, set-level-role, setmodrole, setprefix, setup, setxp, shop, shoppanel, shoprole, show, slots, slowmode, snipe, snippet, stats, sticky, sticky-off, sticky-set, suggest, suggestion-panel, suggestion-setup, suggestion-status, summarize, syncbl, sysinfo, target, tempban, test-events, ticket, tictactoe, top-levels, topeco, toprep, tournaments, trace, transcript, translate, trivia, triviastart, unban, unlock, unlockdown, unmute, unnotif, unwarn, userinfo, verification, vocal, warn, warnings, watch, weather, weekly, withdraw, wordrace, work, zombie.

**Slash `/` :**
afk, ai, balance, ban, bot, clear, counter, duel, economy, embeds, giveaway, help, info, invites, kick, leaderboard, level, logs, moderation, music, notifications, ping, play, poll, presentation, profile, protection, remind, rep, role, schedule, security, setup, shop, staff, sticky, suggestions, tickets, timeout, translate, unban, untimeout, verification, warn, weather.

## Annexe B — Documents liés

- `README.md` : installation et fonctionnement général
- `docs/CARTE_DES_COUCHES.md` : architecture interne
- `docs/SENTRIX_FAILOVER_RAILWAY.md` : instance principale et instance de secours
- `docs/https-surfaces.md` : domaines du dashboard et de l'API
- `reports/command_sweep.md` : état de chaque commande

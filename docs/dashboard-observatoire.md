# SentriX Observatoire

L’interface est servie par le document unifié de `/app`. La page publique, les routes OAuth, le bot, ses données et les scripts de démarrage restent inchangés. Aucun service supplémentaire, compte tiers ou outil de compilation front-end n’est nécessaire.

## Aperçu local

Avec Python 3.11 ou 3.12 et les dépendances de `requirements.txt`, exécuter depuis la racine du dépôt dans un environnement de développement sans secrets de production.

```sh
python tools/dashboard_preview.py --demo --serve
```

Ouvrir [l’aperçu sur la machine locale](http://127.0.0.1:8765/preview). Le serveur HTTP écoute sur la boucle locale uniquement. Le harnais remplace le transport Discord, neutralise les accès sortants du client aiohttp et utilise SQLite dans un répertoire temporaire. Une session locale aléatoire donne accès au serveur fictif Astral Club. Les modifications de test persistent jusqu’à l’arrêt du processus. Les préférences du navigateur restent locales. Le raccourci de session `/preview` existe uniquement dans cet outil. Ne jamais exposer cet outil sur Internet ou le démarrer avec des identifiants réels.

## Parcours à vérifier

- Dans la vue d’ensemble, comparer les sept dernières tranches de 24 heures aux sept précédentes. Changer de mesure ou de durée. Le bouton tableau ouvre les valeurs de toutes les séries. L’API conserve les séries de longueur fixe et signale les séries illisibles dans `unavailable`.
- Ouvrir la recherche avec ⌘K ou Ctrl+K, chercher « anti-raid » et valider. Les exceptions et l’activation de la règle ont des opérations d’écriture distinctes. Les réglages de la règle ne sont appliqués qu’après enregistrement. Les actions d’urgence conservent leurs contrôles et confirmations côté serveur.
- Dans Accueil et Départs, modifier le message, le relire, annuler ou enregistrer puis vérifier après actualisation. L’aperçu sur la page ne publie rien. Le bouton de test garde sa confirmation explicite.
- Épingler une page puis changer de serveur. Cinq raccourcis au maximum sont mémorisés par compte et serveur dans le navigateur. Les épingles ne donnent aucun droit.
- Depuis le profil, changer de thème ou rouvrir un serveur. Le thème Observatoire est le choix initial des nouveaux navigateurs.

## Validation

```sh
python -m pip install playwright pytest-xdist pyyaml
python -m playwright install chromium
python tools/dashboard_observatory_e2e.py
python -m pytest -n 8 --dist=worksteal tests
python tools/command_sweep.py --strict
```

Le parcours navigateur utilise le port local 8766. Il vérifie l’accès à une guilde, les refus d’accès, la protection CSRF, la confirmation de sortie, les raccourcis, le filtrage, la sauvegarde et la relecture. Le simulateur ne valide ni OAuth avec un compte réel ni les permissions effectives dans Discord. Le banc de test ne constitue pas un environnement de déploiement.

## Mise en service ultérieure

La branche de référence à la création était `dashboard-refonte-2026-09`. Le primaire Railway suit cette branche et le secours suit `standby-stable`. Vérifier de nouveau les sources et les révisions avant toute mise en service. Les opérations de fusion, de déploiement, de synchronisation du secours et de validation OAuth sur un serveur dédié sont distinctes de cet aperçu. Aucune migration de données n’est nécessaire. Le retour à la version précédente consiste à rétablir les fichiers de cette branche dans le processus de livraison habituel.

#!/usr/bin/env python3
"""Audit runtime de la surface de commandes et des permissions SentriX."""
from __future__ import annotations

import asyncio
import discord
import inspect
import os
import pathlib
import sys
import tempfile
from collections import Counter

# PR #762 : routes retirées par décision produit mais encore présentes dans
# les listes historiques du catalogue. On n'exempte aucune autre absence.
_CATALOG_RETIREMENTS_2026_12 = frozenset({
    "antiaccount", "anticaps", "antiemoji", "antiinvite", "antilink-strict",
    "antimention", "dailygames", "dice", "dungeon", "editsnipe",
    "gamehistory", "luckyroll", "memory", "modview", "race", "reaction",
    "rocket", "sequence",
})


ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def run() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    with tempfile.TemporaryDirectory(prefix="sentrix-command-audit-") as temp_dir:
        os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")
        os.environ["DATABASE_PATH"] = str(pathlib.Path(temp_dir) / "sentrix-ci.db")

        import main
        import sentrix_command_surface_v110 as surface_v110
        from cogs import (
            command_catalog_cleanup,
            commandes_retirees,
            command_response_guard,
            help_complete,
            slash_command_budget,
        )
        from utils.unused_commands import OUTILS_PROPRIETAIRE_RETIRES, SUPPRIMEES

        bot = main.BotAllInOne()
        await bot.db.connect()

        loaded: list[str] = []
        for extension in main.EXTENSIONS:
            try:
                await bot.load_extension(extension)
                loaded.append(extension)
            except Exception as exc:
                errors.append(f"extension {extension}: {type(exc).__name__}: {exc}")

        if len(loaded) != len(main.EXTENSIONS):
            errors.append(f"extensions chargées: {len(loaded)}/{len(main.EXTENSIONS)}")

        if not command_catalog_cleanup._INSTALLED:
            errors.append("politique canonique du catalogue non installée")

        # La surface historique comptait 97 commandes directes après le passage de la
        # musique en groupe /music. Une suppression produit explicitement documentée doit
        # réduire ce nombre, sans obliger à réintroduire une commande juste pour satisfaire
        # un compteur de CI. Au 13/09/2026, blacklist-add et blacklist-users sont retirées.
        explicit_removed = set(
            getattr(command_catalog_cleanup, "EXPLICITLY_REMOVED_COMMANDS", frozenset())
        )
        # Contrat actuel : 97 commandes directes historiques moins les deux retraits
        # produit blacklist-add/blacklist-users = 95. L'ancien alias `me` est aussi
        # marqué retiré, mais n'appartenait pas à ces 97 commandes directes : sa surface
        # canonique est désormais `stats`, qui reste directe.
        # 121 depuis le 10/11/2026 : +classement, qui réunit les cinq classements
        # (niveaux, messages, vocal, invitations, économie) jusqu'ici éparpillés et
        # introuvables. Ce compte est figé volontairement : ajouter une commande à la
        # surface directe doit être un geste explicite, pas un effet de bord.
        expected_normal_direct = 121
        if len(command_catalog_cleanup.NORMAL_DIRECT_COMMANDS) != expected_normal_direct:
            errors.append(
                "la surface normale doit contenir exactement "
                f"{expected_normal_direct} commandes directes après retraits produit, "
                f"obtenu: {len(command_catalog_cleanup.NORMAL_DIRECT_COMMANDS)}"
            )
        # 45 depuis l'ajout de +collec, la collection de prises des expéditions.
        # Ce compte est figé volontairement : ajouter un jeu à la surface directe
        # doit être un geste explicite, pas un effet de bord.
        expected_games = 60
        if len(command_catalog_cleanup.GAME_COMMANDS) != expected_games:
            errors.append(
                f"les {expected_games} jeux doivent rester directs, "
                f"obtenu: {len(command_catalog_cleanup.GAME_COMMANDS)}"
            )

        expected_pruned = command_catalog_cleanup.PURE_DUPLICATE_COMMANDS | frozenset(explicit_removed)
        if main.PRUNED_COMMANDS != expected_pruned:
            errors.append(
                "les commandes prunées doivent être les vrais doublons ou des retraits produit explicites: "
                + ", ".join(sorted(main.PRUNED_COMMANDS ^ expected_pruned))
            )

        bot._prune_redundant_commands()
        command_catalog_cleanup.apply_surface(bot)
        slash_command_budget.finalize(bot)
        # Le runtime exécute une deuxième passe de retrait une fois prêt :
        # l'audit hors connexion doit aussi appliquer cette passe après
        # les couches qui ont restauré certaines commandes historiques.
        commandes_retirees.retirer(bot)

        active = list(bot.walk_commands())
        qualified = [command.qualified_name.casefold() for command in active]
        if not active:
            errors.append("aucune commande enregistrée")
        if len(qualified) != len(set(qualified)):
            duplicates = sorted({name for name in qualified if qualified.count(name) > 1})
            errors.append("commandes dupliquées: " + ", ".join(duplicates))

        for command in active:
            callback = getattr(command, "callback", None)
            if callback is None or not inspect.iscoroutinefunction(callback):
                errors.append(f"callback non asynchrone/invalide: {command.qualified_name}")
            try:
                _ = command.signature
            except Exception as exc:
                errors.append(
                    f"signature impossible pour {command.qualified_name}: {type(exc).__name__}: {exc}"
                )

        removed_from_runtime = SUPPRIMEES | _CATALOG_RETIREMENTS_2026_12
        expected_direct = command_catalog_cleanup.NORMAL_DIRECT_COMMANDS - removed_from_runtime
        missing_direct = sorted(name for name in expected_direct if bot.get_command(name) is None)
        if missing_direct:
            errors.append("commandes directes normales absentes: " + ", ".join(missing_direct))

        hidden_direct = sorted(
            name for name in expected_direct - command_catalog_cleanup.HIDDEN_FROM_HELP
            if (command := bot.get_command(name)) is not None and command.hidden
        )
        if hidden_direct:
            errors.append("commandes directes anormalement masquées: " + ", ".join(hidden_direct))

        expected_admin = (
            command_catalog_cleanup.ADMIN_DIRECT_COMMANDS
            - removed_from_runtime
            - OUTILS_PROPRIETAIRE_RETIRES
        )
        missing_admin = sorted(name for name in expected_admin if bot.get_command(name) is None)
        if missing_admin:
            errors.append("commandes admin directes absentes: " + ", ".join(missing_admin))

        # Un retrait explicitement prévu et revenu par mégarde reste bloquant.
        restored = sorted(name for name in removed_from_runtime if bot.get_command(name) is not None)
        if restored:
            errors.append("commandes supprimées réapparues: " + ", ".join(restored))

        missing_proof = sorted(
            name for name in command_catalog_cleanup.PROOF_VISIBLE_COMMANDS
            if bot.get_command(name) is None
        )
        hidden_proof = sorted(
            name for name in command_catalog_cleanup.PROOF_VISIBLE_COMMANDS
            if (command := bot.get_command(name)) is not None and command.hidden
        )
        if missing_proof:
            errors.append("commandes proof absentes: " + ", ".join(missing_proof))
        if hidden_proof:
            errors.append("commandes proof masquées dans +help: " + ", ".join(hidden_proof))

        removed_still_present = sorted(
            name for name in expected_pruned
            if bot.get_command(name) is not None
        )
        if removed_still_present:
            errors.append(
                "doublons/retraits produit encore enregistrés: "
                + ", ".join(removed_still_present)
            )

        # Depuis le 28/10/2026 (passage à 100 % « / »), une fusionnée que le catalogue
        # publie (/tickets reopen, /protection trust…) est la route officielle : visible.
        publiees_en_slash = command_catalog_cleanup._catalog_root_sources()
        merged_visible = sorted(
            name for name in command_catalog_cleanup.MERGED_COMMANDS
            if name not in command_catalog_cleanup.HELP_VISIBLE_EXTRA_COMMANDS
            and name not in publiees_en_slash
            and (command := bot.get_command(name)) is not None and not command.hidden
        )
        if merged_visible:
            errors.append("anciennes commandes fusionnées encore visibles: " + ", ".join(merged_visible))

        for required in ("ticket", "giveaway", "giveaway-reroll", "help", "security"):
            if bot.get_command(required) is None:
                errors.append(f"racine essentielle absente: {required}")

        help_command = bot.get_command("help")
        if help_command is not None:
            if help_command.hidden:
                errors.append("+help est masqué alors qu'il doit être public")
            if getattr(help_command, "checks", []):
                errors.append("+help possède encore un check local staff")
        if "help" not in main.PUBLIC_COMMANDS:
            errors.append("+help n'est pas classé PUBLIC_COMMANDS")

        if not {"proof", "proofstatus"} <= set(main.PUBLIC_COMMANDS):
            errors.append("proof/proofstatus doivent être publics dans la politique centrale")
        proof_admin = command_catalog_cleanup.PROOF_VISIBLE_COMMANDS - {"proof", "proofstatus"}
        if not proof_admin <= set(main.CATEGORY_COMMANDS.get("configuration", ())):
            errors.append("les commandes proof de gestion doivent rester dans configuration/admin")

        owner_expected = {
            "bl", "blinfo", "unbl", "editbl", "sync", "syncguild", "setstatus",
            "status-rotate", "footer", "theme", "set-bot", "bot-servers", "bot-leave",
        }
        if not owner_expected <= set(main.OWNER_ONLY_COMMANDS):
            errors.append("certaines commandes propriétaire ne sont plus owner-only")

        # Les commandes supprimées par choix produit ne sont plus tenues d'appartenir à
        # une catégorie d'exécution. On vérifie séparément qu'elles ont réellement disparu.
        protected_security = {"panic", "syncbl"}
        public_security = sorted(protected_security & set(main.PUBLIC_COMMANDS))
        if public_security:
            errors.append("commandes sécurité sensibles classées publiques: " + ", ".join(public_security))
        if not protected_security <= set(main.CATEGORY_COMMANDS.get("securite", ())):
            errors.append("commandes sécurité directes absentes de la catégorie protégée securite")
        removed_security_present = sorted(
            name for name in explicit_removed if bot.get_command(name) is not None
        )
        if removed_security_present:
            errors.append(
                "commandes sécurité retirées encore enregistrées: "
                + ", ".join(removed_security_present)
            )
        for name in ("quarantine", "unquarantine"):
            if main.DISCORD_PERMISSION_COMMANDS.get(name) != "moderate_members":
                errors.append(f"{name} doit exiger moderate_members")
        for name in ("nickname", "resetnick"):
            if main.DISCORD_PERMISSION_COMMANDS.get(name) != "manage_nicknames":
                errors.append(f"{name} doit exiger manage_nicknames")
        for name in ("giverole", "removerole"):
            if main.DISCORD_PERMISSION_COMMANDS.get(name) != "manage_roles":
                errors.append(f"{name} doit exiger manage_roles")

        if not getattr(bot, "_sentrix_permission_guard_installed", False):
            errors.append("le verrou global de permissions slash n'est pas installé")

        # L'audit doit regarder le même arbre final que celui synchronisé chez Discord.
        # Les couches historiques chargées avant la sync peuvent reconstruire/transitoirement
        # évincer des racines ; V110 est réaffirmée juste avant la publication réelle.
        try:
            surface_v110.reassert_standard_slash_surface(bot)
            slash_command_budget.finalize(bot)
        except Exception as exc:
            errors.append(f"réaffirmation V110 impossible: {type(exc).__name__}: {exc}")

        app_roots = list(bot.tree.get_commands(type=discord.AppCommandType.chat_input))
        app_root_names = {str(command.name).casefold() for command in app_roots}

        # V110 est l'autorité sur les racines slash publiques. L'ancien audit comparait
        # toutes les commandes + directes au tree slash, ce qui signalait à tort les jeux
        # ou centres volontairement groupés, tout en rejetant /profile, /shop et /weekly
        # alors que V110 les expose explicitement. On vérifie désormais la surface choisie
        # réellement pour Discord, y compris la racine groupée /role.
        v110_public_roots = {
            str(public_name).casefold()
            for public_name in surface_v110.STANDARD_DIRECT_SLASH.values()
        }
        v110_public_roots.update(
            str(root_name).casefold()
            for root_name, _leaf_name in surface_v110.STANDARD_GROUPED_SLASH.values()
        )
        missing_v110_roots = sorted(v110_public_roots - app_root_names)
        if missing_v110_roots:
            errors.append("slash V110 standards absents: " + ", ".join(missing_v110_roots))

        if len(app_roots) > slash_command_budget.GLOBAL_CHAT_INPUT_BUDGET:
            errors.append(f"trop de racines slash: {len(app_roots)}/100")

        missing_proof_slash = sorted(set(slash_command_budget.PROOF_SLASH_PREFERRED) - app_root_names)
        if missing_proof_slash:
            errors.append("slash proof essentiels absents: " + ", ".join(missing_proof_slash))

        admin_slash = sorted(app_root_names & set(command_catalog_cleanup.ADMIN_DIRECT_COMMANDS))
        if admin_slash:
            errors.append("commandes admin historiques présentes en slash: " + ", ".join(admin_slash))

        # MERGED_COMMANDS reste la politique historique des commandes préfixées. Une
        # racine réutilisée volontairement par V110 n'est donc pas un ancien doublon slash.
        # Le filtre ci-dessous continue de rejeter toutes les autres racines legacy.
        legacy_merged_roots = set(command_catalog_cleanup.MERGED_COMMANDS) - v110_public_roots
        merged_slash = sorted(app_root_names & legacy_merged_roots)
        if merged_slash:
            errors.append("anciennes commandes fusionnées encore en slash: " + ", ".join(merged_slash))

        if not command_response_guard._INSTALLED:
            errors.append("le filet de sécurité de réponse des commandes n'est pas installé")

        required_listeners = {
            "on_command": "départ des commandes +",
            "on_command_completion": "fin des commandes +",
            "on_command_error": "erreurs des commandes +",
            "on_interaction": "départ des commandes slash",
            "on_app_command_completion": "fin des commandes slash",
        }
        for event_name, label in required_listeners.items():
            if not bot.extra_events.get(event_name, []):
                errors.append(f"listener absent: {label} ({event_name})")

        if getattr(bot, "_sentrix_help_owner", None) != "cogs.help":
            errors.append("l'aide canonique officielle n'est pas installée")

        category_counts: Counter[str] = Counter()
        uncategorized: list[str] = []
        for command in active:
            if getattr(command, "hidden", False):
                continue
            category = help_complete._category_for(command)
            category_counts[category.key] += 1
            if category.key == "other":
                uncategorized.append(command.qualified_name)
        if uncategorized:
            warnings.append(
                f"{len(uncategorized)} commandes utilisent la catégorie de repli Fonctionnalités avancées"
            )

        print(f"SentriX audit: {len(active)} commandes texte/hybrides chargées")
        print(f"SentriX audit: {len(app_roots)}/100 racines slash enregistrées")
        print(f"SentriX audit: {len(command_catalog_cleanup.NORMAL_DIRECT_COMMANDS)} commandes normales directes")
        print(f"SentriX audit: {len(command_catalog_cleanup.ADMIN_DIRECT_COMMANDS)} commandes admin directes + uniquement")
        print(f"SentriX audit: {len(command_catalog_cleanup.PROOF_VISIBLE_COMMANDS)} commandes proof visibles")
        print(f"SentriX audit: {len(command_catalog_cleanup.GAME_COMMANDS)} jeux directs")
        print(
            "Slash V110 standards: "
            + ", ".join(sorted(v110_public_roots & app_root_names))
        )
        if missing_v110_roots:
            print("Slash V110 absents: " + ", ".join(missing_v110_roots))
        print("Slash proof essentiels: " + ", ".join(sorted(set(slash_command_budget.PROOF_SLASH_PREFERRED) & app_root_names)))
        print(f"Extensions: {len(loaded)}/{len(main.EXTENSIONS)} chargées")
        print("Catégories visibles +help:")
        for category in help_complete.CATEGORIES:
            count = category_counts.get(category.key, 0)
            if count:
                print(f"  {category.key}: {count}")
        if explicit_removed:
            print("Retraits produit confirmés: " + ", ".join(sorted(explicit_removed)))
        if len(app_roots) < 100:
            warnings.append(f"catalogue slash sous le plafond: {len(app_roots)}/100")
        for warning in warnings:
            print(f"[WARN] {warning}")
        for error in errors:
            print(f"[ERROR] {error}")

        current = asyncio.current_task()
        pending = [task for task in asyncio.all_tasks() if task is not current and not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        close_db = getattr(bot.db, "close", None)
        if close_db:
            result = close_db()
            if inspect.isawaitable(result):
                await result

    if errors:
        print(f"ECHEC: {len(errors)} problème(s) détecté(s)")
        return 1
    print("OK: catalogue, retraits produit, +help, V110, proof et permissions préfixe/slash conformes")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))

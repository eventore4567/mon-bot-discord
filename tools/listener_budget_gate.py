"""Porte de budget des listeners Discord.

Charge reellement le bot et refuse qu'un evenement gagne des handlers en silence.

Pourquoi : on_message est le chemin le plus chaud d'un bot Discord. Chaque handler
ajoute s'execute pour CHAQUE message de CHAQUE serveur. Passer de 20 a 25 handlers
sans s'en rendre compte, c'est +25 % de travail sur l'evenement le plus frequent.

Cette porte ne juge pas : elle constate. Si un ajout est legitime, on releve le
budget dans BUDGETS en connaissance de cause.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import pathlib
import re
import sys
import tempfile

os.environ.setdefault("DISCORD_TOKEN", "gate")
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from database.db import Database  # noqa: E402


async def _close_runtime(bot) -> None:
    """Annule les tâches de fond restées vivantes et ferme la base — sans ça,
    le process ne se termine jamais. Même correctif que
    tools/permission_coverage_gate.py et tools/dead_module_gate.py."""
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

# Budgets constates le 2026-09-01, quatre releves le 2026-09-24 apres verification
# evenement par evenement. Un depassement doit rester un choix, pas une derive.
#
# on_message garde son budget de 20 : c'est LE chemin chaud, chaque handler tourne
# pour chaque message de chaque serveur. Il est a 19 — une place a ete liberee en
# retirant le listener de mention en double de cogs/language_runtime.
#
# Les quatre releves portent sur des evenements rares, ou le cout d'un handler de
# plus est sans commune mesure :
#   on_ready               une fois par connexion a la gateway
#   on_member_join         a chaque arrivee
#   on_member_remove       a chaque depart
#   on_command_completion  a chaque commande terminee
# Relevés le 24/10/2026 pour des fonctions ajoutées depuis : snipe (message,
# suppression, suppression brute), suite staff (message, suppression), règles de
# salon, preuves, logs unifiés V6 (suppression) et leurs démarrages. Prochaine
# étape : fusionner les doublons (deux répondeurs IA, plusieurs logs de
# suppression) plutôt que relever encore.
# Relevés le 26/10/2026, un de plus chacun, par choix : /staff watch doit voir
# un membre surveillé arriver ou partir (contournement de ban), et ces deux
# événements n'existent pas dans le journal d'audit. Les bans surveillés, eux,
# passent par on_audit_log_entry_create : on_member_ban n'a pas bougé.
BUDGETS: dict[str, int] = {
    # 24 → 25 (30/10/2026) : PlatformV4.on_message (commandes personnalisées)
    # était chargé au démarrage du dashboard, hors de ce relevé ; il est
    # maintenant chargé avec le bot (cogs/custom_commands).
    "on_message": 25,
    # +1 le 30/10/2026 : cogs/sentrix_name_style (lance une tâche, coût négligeable).
    # 26/12/2026, 39 -> 40 : cogs/levels reprend le suivi vocal sur la présence réelle, à
    # chaque (re)connexion ; une lecture de réglages par serveur, puis du calcul en mémoire.
    "on_ready": 40,
    "on_member_join": 18,
    "on_command_completion": 14,
    "on_member_remove": 9,
    "on_member_ban": 6,
    "on_guild_join": 9,
    "on_guild_role_update": 6,
    "on_guild_channel_create": 6,
    "on_message_delete": 4,
    # 30/12/2026, 3 -> 4 : le coffre à messages note qu'un message du règlement a été retiré,
    # pour ne pas le faire revenir après un raid. Une recherche en mémoire ; la base n'est
    # touchée que dans les salons copiés.
    "on_raw_message_delete": 4,
}


async def main() -> int:
    # Déplacé hors import : au niveau module, ce désactivait TOUTE journalisation
    # pour le reste du process — y compris pour n'importe quel test qui importe
    # ce fichier sans passer par main() (rend assertLogs silencieusement muet ensuite).
    logging.disable(logging.CRITICAL)

    config.DATABASE_PATH = str(pathlib.Path(tempfile.mkdtemp()) / "listeners.db")
    import main as bot_main

    bot = bot_main.BotAllInOne()
    bot.db = Database(config.DATABASE_PATH)
    await bot.db.connect()

    try:
        extensions = list(bot_main.EXTENSIONS)
        boot = (ROOT / "railway_boot.py").read_text(encoding="utf-8")
        for name in re.findall(r'bot_main\.EXTENSIONS\.append\("(cogs\.[a-z0-9_]+)"\)', boot):
            if name not in extensions:
                extensions.append(name)
        for extension in extensions:
            try:
                await asyncio.wait_for(bot.load_extension(extension), timeout=30)
            except Exception:  # pragma: no cover - diagnostic
                pass

        # bot.extra_events contient DEJA les listeners de cogs : ne pas reparcourir les
        # cogs, cela compterait chaque handler deux fois.
        compte = {name: len(callbacks) for name, callbacks in bot.extra_events.items()}

        depassements: list[str] = []
        for evenement, budget in sorted(BUDGETS.items()):
            actuel = compte.get(evenement, 0)
            marque = "  " if actuel <= budget else "!!"
            print(f"{marque} {evenement:<32} {actuel:>3} / {budget}")
            if actuel > budget:
                depassements.append(f"{evenement} : {actuel} handlers pour un budget de {budget}")

        inconnus = {
            nom: n for nom, n in compte.items()
            if n >= 10 and nom not in BUDGETS
        }
        if inconnus:
            print("\nEvenements a fort trafic hors budget :")
            for nom, n in sorted(inconnus.items(), key=lambda x: -x[1]):
                print(f"   {nom:<32} {n}")

        total = sum(compte.values())
        print(f"\nlisteners totaux : {total}")

        if depassements:
            print("\nBUDGET DEPASSE :")
            for ligne in depassements:
                print("  ", ligne)
            print("\nSi l'ajout est voulu, relevez le budget dans tools/listener_budget_gate.py")
            print("en sachant ce que cela coute sur l'evenement concerne.")
            return 1

        print("\nBudget des listeners : OK")
        return 0
    finally:
        # Même bug que tools/permission_coverage_gate.py avait : sans cleanup, le
        # process ne se termine jamais après avoir imprimé son verdict.
        await _close_runtime(bot)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

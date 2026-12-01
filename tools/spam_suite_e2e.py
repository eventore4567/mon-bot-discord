"""Suite de messages sans réponse : 11 « w » envoyés doucement (01/12/2026).

Aucun palier de vitesse n'était atteint (1 message / 4 s). Une suite de 10
messages d'un même membre sans que personne d'autre ne parle est du spam ;
une vraie conversation, elle, ne l'est jamais.

    python3 tools/spam_suite_e2e.py
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import sentrix_e2e_harness as h  # noqa: E402
from spam_lent_e2e import message_a, reaction_pour  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402


async def main() -> int:
    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    await bot.db.execute("INSERT INTO automod_settings (guild_id) VALUES (?) ON CONFLICT(guild_id) DO NOTHING", (h.GID,))
    await bot.db.execute("UPDATE automod_settings SET antispam=1 WHERE guild_id=?", (h.GID,))
    automod = bot.get_cog("Automod")
    automod.automod_cache.clear()

    async def serie(auteurs, ecart, texte="w", tous=None):
        debut = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=len(auteurs) * ecart)
        ids, reaction = {}, None
        for i, auteur in enumerate(auteurs):
            avant = len(h.CALLS)
            message = message_a(bot, guild, texte, auteur, debut + dt.timedelta(seconds=i * ecart))
            ids.setdefault(auteur, []).append(message.id)
            await automod.on_message(message)
            await h.settle(idle=1.0, maximum=3)
            if reaction is None and any(reaction_pour(h.CALLS[avant:], a, v) for a, v in ids.items()):
                reaction = i + 1
        if tous is not None:
            tous.extend(v for vs in ids.values() for v in vs)
        return reaction

    seul = await serie([h.TARGET_ID] * 11, 4)
    check(seul is not None and seul <= 10, "11 « w » à 4 s d'écart sans réponse : arrêté au 10e au plus", str(seul))

    # Revue Codex : une suite étalée sur plus de 30 s (fenêtre du compteur de
    # rafales) part en entier à la récidive, pas seulement ses 3 derniers messages.
    automod.incidents.clear()  # l'incident de la 1re suite est clos (fenêtre écoulée)
    recidive, avant = [], len(h.CALLS)
    await serie([h.TARGET_ID] * 10, 12, texte="ww", tous=recidive)
    supprimes = {
        int(x) for m, p, js in h.CALLS[avant:]
        for x in ((js or {}).get("messages", []) if p.endswith("bulk-delete") else
                  [p.rsplit("/", 1)[-1]] if m == "DELETE" and "/messages/" in p else [])
    }
    check(set(recidive) <= supprimes, "récidive à 12 s d'écart : les 10 messages de la suite sont supprimés",
          f"{len(set(recidive) & supprimes)}/10")

    a, b = h.SECOND_ID, h.TARGET_ID + 50
    conversation = await serie([a, a, a, b, a, a, b, b, a, a, a, b, a, a], 4, texte="oui je vois")
    check(conversation is None, "une conversation à deux, lente, n'est jamais prise pour du spam", str(conversation))

    commandes = await serie([h.MOD_ID] * 11, 4, texte="+daily")
    check(commandes is None, "11 commandes à la suite ne forment pas une suite de messages", str(commandes))

    failed = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} étapes réussies.")
    sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BaseException:
        import traceback

        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)

#!/usr/bin/env python3
"""@everyone / @here supprimé par SentriX : une carte dans les logs (30/11/2026).

Jayden : « il ne met pas dans les logs quand tu supprimes le @everyone ou
@here ». Avant : message supprimé et membre averti, mais aucune carte.

    python3 tools/log_everyone_e2e.py
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import sentrix_e2e_harness as h  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402


async def main() -> int:
    from cogs import setup_v2_core as core
    from utils import log_service

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    await core.set_module_enabled(bot, guild.id, "logs", True, actor_id=h.ADMIN_ID)
    await log_service.set_log_channel(bot, guild.id, "automod", h.LOGCID)
    await log_service.set_log_enabled(bot, guild.id, "automod", True)
    await bot.db.set_automod(h.GID, "antimention", 1)
    automod = bot.get_cog("Automod")
    automod.automod_cache.clear()

    message = h.build_message(bot, guild, "@everyone venez voir", author_id=100000000000000701, author_name="membre")
    message.mention_everyone = True
    debut = len(h.CALLS)
    await automod.on_message(message)
    await h.settle(idle=1.5, maximum=8)
    appels = h.CALLS[debut:]
    check(any(m == "DELETE" and p.endswith(f"/messages/{message.id}") for m, p, _ in appels),
          "le @everyone du membre est supprimé")
    cartes = [x for x in appels if x[0] == "POST" and x[1] == f"/channels/{h.LOGCID}/messages"]
    texte = h.visible_text(cartes)
    check(bool(cartes), "une carte arrive dans le salon de logs AutoMod")
    check("venez voir" in texte and "avertissement" in texte, "la carte montre le message et la sanction", texte[-400:])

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

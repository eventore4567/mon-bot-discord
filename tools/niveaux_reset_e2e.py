#!/usr/bin/env python3
"""XP à 0, remise à zéro et module coupé, sur le bot démarré (23/12/2026).

    python3 tools/niveaux_reset_e2e.py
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

ADMIN = dict(author_id=h.ADMIN_ID, author_roles=(h.ADMIN_ROLE_ID,))


async def main() -> int:
    from cogs import setup_v2_core as core

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    cog = bot.get_cog("Levels")

    async def etat():
        ligne = await bot.db.get_level(h.GID, h.TARGET_ID)
        return ligne["level"], ligne["xp"]

    async def mettre(niveau: int):
        await bot.db.ensure_level(h.GID, h.TARGET_ID)
        await bot.db.execute("UPDATE levels SET level = ?, xp = 3 WHERE guild_id = ? AND user_id = ?",
                             (niveau, h.GID, h.TARGET_ID))

    async def lancer(action) -> tuple[str, list]:
        depuis = len(h.CALLS)
        await asyncio.wait_for(action, 20)
        await h.settle(idle=0.4, maximum=3)
        return h.visible_text(h.CALLS[depuis:]), h.CALLS[depuis:]

    await core.set_module_enabled(bot, h.GID, "levels", True, actor_id=h.ADMIN_ID)
    await bot.db.execute("INSERT INTO level_roles (guild_id, level, role_id) VALUES (?, 5, ?)", (h.GID, h.MEMBER_ROLE_ID))

    await mettre(9)
    texte, appels = await lancer(h.run_prefix(bot, guild, f"+set-xp <@{h.TARGET_ID}> 0", **ADMIN))
    check(await etat() == (0, 0), "+set-xp 0 ramène au niveau 0", await etat())
    check("niveau **0**" in texte, "la réponse annonce le niveau 0", texte[-250:])
    print("     appels rôles :", [(m, p[-60:]) for m, p, _ in appels if "/roles" in p])

    await mettre(9)
    texte, _ = await lancer(h.run_slash(bot, guild, f"level setxp membre={h.TARGET_ID} xp=0"))
    check(await etat() == (0, 0), "/level setxp 0 fait pareil", f"{await etat()} {texte[-250:]}")

    await core.set_module_enabled(bot, h.GID, "levels", False, actor_id=h.ADMIN_ID)
    await mettre(4)
    await bot.db.execute("UPDATE levels SET last_message_time = 0 WHERE guild_id = ?", (h.GID,))
    texte, appels = await lancer(h.run_prefix(bot, guild, "bonjour tout le monde", author_id=h.TARGET_ID))
    check(await etat() == (4, 3) and not appels, "module coupé : ni XP, ni rôle, ni message, données gardées",
          f"{await etat()} {[(m, p) for m, p, _ in appels]}")
    await core.set_module_enabled(bot, h.GID, "levels", True, actor_id=h.ADMIN_ID)

    class Ctx:
        author = guild.get_member(h.ADMIN_ID)
    Ctx.guild = guild
    await cog.reinitialiser(Ctx)
    await asyncio.gather(*cog._taches)
    check(await etat() == (0, 0), "la remise à zéro du serveur passe la garde anti-suppression", await etat())

    rates = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(rates)}/{len(RESULTS)} étapes réussies.")
    sys.stdout.flush()
    os._exit(1 if rates else 0)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BaseException:
        import traceback

        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)

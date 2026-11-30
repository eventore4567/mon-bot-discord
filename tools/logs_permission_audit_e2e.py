#!/usr/bin/env python3
"""/setup → Logs : prévenir quand SentriX n'a pas « Voir les logs du serveur » (30/11/2026).

Sans cette permission, les logs affichent « Introuvable » au lieu de dire qui a
supprimé un message ou changé des permissions.

    python3 tools/logs_permission_audit_e2e.py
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

import discord  # noqa: E402
import sentrix_e2e_harness as h  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402


async def main() -> int:
    from cogs import setup_experience_v74 as v74

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    perms = discord.Permissions.all()
    perms.administrator = False
    type(guild.me).guild_permissions = property(lambda _self: perms)

    async def page_logs() -> str:
        view = v74.SentriXSetupV74(bot, guild, h.ADMIN_ID)
        await view.prepare()
        view.page = "logs"
        view.clear_items()
        await view._build_page("logs")
        return "\n".join(i.content for i in view.walk_children() if isinstance(i, discord.ui.TextDisplay))

    perms.view_audit_log = False
    check("Voir les logs du serveur" in await page_logs(), "sans la permission : avertissement affiché")
    perms.view_audit_log = True
    check("Voir les logs du serveur" not in await page_logs(), "avec la permission : pas d'avertissement")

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

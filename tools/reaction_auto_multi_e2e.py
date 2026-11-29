#!/usr/bin/env python3
"""Réaction automatique avec plusieurs emojis (28/11/2026).

    python3 tools/reaction_auto_multi_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import sentrix_e2e_harness as h  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402
from welcome_e2e import admin_interaction  # noqa: E402


async def main() -> int:
    from cogs import setup_v2_ui as ui

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    await ui.ensure_automation_schema(bot)

    async def reactions_sur(texte, auteur):
        message = h.build_message(bot, guild, texte, author_id=auteur, author_name="m")
        debut = len(h.CALLS)
        bot.dispatch("message", message)
        await h.settle(idle=0.8, maximum=5)
        return [p for m, p, _ in h.CALLS[debut:] if m == "PUT" and f"/messages/{message.id}/reactions/" in p]

    # Ancienne règle enregistrée avec des emojis collés (un seul jeton).
    await bot.db.execute(
        "INSERT INTO sentrix_dashboard_auto_reaction "
        "(guild_id,channel_id,emojis_json,enabled,mode,keyword,ignore_bots,created_by,created_at,updated_at) "
        "VALUES (?,?,?,1,'all','',1,?,0,0)",
        (h.GID, h.CID, json.dumps(["👍👎🔥"], ensure_ascii=False), h.ADMIN_ID),
    )
    poses = await reactions_sur("salut tout le monde", h.TARGET_ID)
    check(len(poses) == 3, "une ancienne règle « 👍👎🔥 » pose les 3 réactions", f"{len(poses)} réaction(s)")

    # Nouvelle règle créée par le formulaire /setup avec des emojis collés.
    await bot.db.execute("DELETE FROM sentrix_dashboard_auto_reaction WHERE guild_id=?", (h.GID,))
    owner = SimpleNamespace(bot=bot, guild=guild, channel_id=h.CID, mode="all")
    modal = ui.AutoReactionModal(owner)
    modal.emojis._value = "🎉❤️👍🏽"
    modal.keyword._value = ""
    try:
        await modal.on_submit(admin_interaction(bot))
    except Exception:  # noqa: BLE001 — la réponse éphémère n'est pas testée ici
        pass
    regle = await bot.db.fetchone("SELECT emojis_json FROM sentrix_dashboard_auto_reaction WHERE guild_id=?", (h.GID,))
    enregistres = json.loads(regle["emojis_json"]) if regle else []
    check(enregistres == ["🎉", "❤️", "👍🏽"], "le formulaire enregistre 3 emojis séparés", str(enregistres))
    poses = await reactions_sur("encore un message", h.SECOND_ID)
    check(len(poses) == 3, "le message reçoit les 3 réactions", f"{len(poses)} réaction(s)")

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

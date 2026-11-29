#!/usr/bin/env python3
"""Log « Message supprimé » : emojis, GIFs et stickers visibles (29/11/2026).

Jayden : « les emoji ne s'affichent pas dans les logs, GIFs aussi et sticker ».
La carte montrait « — » à la place du contenu.

    python3 tools/log_suppression_emoji_e2e.py
"""
from __future__ import annotations

import asyncio
import json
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


def _message(bot, guild, content: str, **extra) -> discord.Message:
    data = h.message_payload(h.next_id(), h.CID, content, h.TARGET_ID, "membre")
    data["member"] = h.member_payload(h.TARGET_ID, "membre", [h.MEMBER_ROLE_ID])
    data.update(extra)
    return discord.Message(state=bot._connection, channel=guild.get_channel(h.CID), data=data)


async def _carte(bot, logs, message) -> str:
    debut = len(h.CALLS)
    await logs.on_message_delete(message)
    await h.settle(idle=1.0, maximum=6)
    cartes = [js for m, p, js in h.CALLS[debut:] if m == "POST" and p == f"/channels/{h.LOGCID}/messages"]
    return json.dumps(cartes, ensure_ascii=False)


async def main() -> int:
    from cogs import setup_v2_core as core
    from utils import log_service

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    await core.set_module_enabled(bot, guild.id, "logs", True, actor_id=h.ADMIN_ID)
    await log_service.set_log_channel(bot, guild.id, "messages", h.LOGCID)
    await log_service.set_log_enabled(bot, guild.id, "messages", True)
    logs = bot.get_cog("Logs")

    emoji = "<:pepe_cry:123456789012345678>"
    rendu = await _carte(bot, logs, _message(bot, guild, emoji))
    check(emoji in rendu, "un emoji personnalisé (avec « _ ») reste un emoji", rendu[-300:])

    anime = "<a:chat_danse:223456789012345678> 🔥"
    rendu = await _carte(bot, logs, _message(bot, guild, anime))
    check(anime in rendu, "emoji animé + emoji Unicode affichés", rendu[-300:])

    gif = "https://tenor.com/view/cat-dance-gif-123456"
    video = "https://media.tenor.com/abc/AAAPo/cat-dance.mp4"
    rendu = await _carte(bot, logs, _message(bot, guild, gif, embeds=[{
        "type": "gifv", "url": gif, "video": {"url": video},
        "thumbnail": {"url": "https://media.tenor.com/abc/AAAAe/cat-dance.png"}}]))
    check(gif in rendu, "le lien du GIF est dans la carte", rendu[-300:])
    check('"type": 12' in rendu and video in rendu, "le GIF est affiché en aperçu", rendu[-400:])

    sticker = _message(bot, guild, "", sticker_items=[
        {"id": "323456789012345678", "name": "chat_qui_danse", "format_type": 1}])
    rendu = await _carte(bot, logs, sticker)
    check("chat_qui_danse" in rendu.replace("\\\\", ""), "le nom du sticker est affiché", rendu[-300:])
    check('"type": 12' in rendu and "stickers/323456789012345678.png" in rendu,
          "l'image du sticker est affichée", rendu[-400:])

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

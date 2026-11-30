#!/usr/bin/env python3
"""Notifications YouTube/Twitch/TikTok : du /setup jusqu'au message (30/11/2026).

Jayden : « le système de notifs ne marche pas » et « où je configure les
notifs dans le setup ? je ne vois pas ». La page Notifications du /setup
montre « Ajouter une chaîne » ; une chaîne ajoutée là est surveillée et une
nouvelle vidéo est annoncée dans le salon choisi, avec le rôle.

    python3 tools/notifications_parcours_e2e.py
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import sentrix_e2e_harness as h  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402


def _interaction():
    return SimpleNamespace(
        user=SimpleNamespace(id=h.ADMIN_ID),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


async def main() -> int:
    from cogs import notifications as notif_mod
    from cogs import setup_experience_v74 as v74
    from cogs import setup_v2_ui

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    view = v74.SentriXSetupV74(bot, guild, h.ADMIN_ID)
    await view.prepare()
    view.page = "notifications"
    view.clear_items()
    await view._build_page(view.page)
    boutons = {i.label: i for i in view.walk_children() if isinstance(i, discord.ui.Button)}
    check("Ajouter une chaîne" in boutons, "la page Notifications du /setup montre « Ajouter une chaîne »", str(list(boutons)))
    if "Ajouter une chaîne" in boutons:
        clic = _interaction()
        await boutons["Ajouter une chaîne"].callback(clic)
        modal = clic.response.send_modal.await_args.args[0] if clic.response.send_modal.await_count else None
        check(isinstance(modal, setup_v2_ui.NotificationSourceModal), "le bouton ouvre le formulaire du lien")

    videos = iter([{"id": "ancienne1"}, {"id": "nouvelle2", "title": "Nouvelle vidéo"}])
    actuelle = {"item": None}

    async def extraire(_url):
        return actuelle["item"]

    # Le cog chargé par le bot peut être une autre copie du module : on remplace
    # la lecture réseau dans les deux.
    for module in (notif_mod.__dict__, type(bot.get_cog("Notifications"))._check_subscription.__globals__):
        module["_extract_latest"] = extraire
        module["_extract_details"] = AsyncMock(return_value=None)
    actuelle["item"] = next(videos)
    brouillon = setup_v2_ui.NotificationDraftView(view, h.ADMIN_ID, "https://www.tiktok.com/@chaine", None, None)
    brouillon.channel_id, brouillon.role_id = h.CID, h.PING_ROLE_ID
    await brouillon.save.callback(_interaction())
    ligne = await bot.db.fetchone("SELECT * FROM social_notifications WHERE guild_id=?", (guild.id,))
    check(ligne is not None and ligne["enabled"] == 1, "la chaîne est enregistrée et active")

    cog = bot.get_cog("Notifications")
    await cog._check_subscription(ligne)  # premier passage : mémorise la dernière vidéo
    actuelle["item"] = next(videos)
    debut = len(h.CALLS)
    await cog._check_subscription(await bot.db.fetchone("SELECT * FROM social_notifications WHERE id=?", (ligne["id"],)))
    await h.settle(idle=1.0, maximum=6)
    envois = [x for x in h.CALLS[debut:] if x[0] == "POST" and x[1] == f"/channels/{h.CID}/messages"]
    texte = h.visible_text(envois)
    check(bool(envois), "une nouvelle publication est annoncée dans le salon choisi", texte[-300:])
    check(str(h.PING_ROLE_ID) in str(envois), "l'annonce mentionne le rôle choisi")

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

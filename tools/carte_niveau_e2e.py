#!/usr/bin/env python3
"""La carte de niveau se règle dans /setup et dans le dashboard, puis part vraiment (23/12/2026).

    python3 tools/carte_niveau_e2e.py
"""
from __future__ import annotations

import asyncio
import io
import os
import pathlib
import sys
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
from PIL import Image  # noqa: E402

import sentrix_e2e_harness as h  # noqa: E402

RESULTS: list[bool] = []


def check(ok: bool, label: str, detail: object = "") -> None:
    RESULTS.append(bool(ok))
    print(("OK   " if ok else "ÉCHEC ") + label + (f" — {str(detail)[:400]}" if not ok else ""), flush=True)


async def page_niveaux(bot, guild):
    from cogs import setup_experience_v74 as v74

    vue = v74.SentriXSetupV74(bot, guild, h.ADMIN_ID)
    await vue.prepare()
    vue.page = "levels"
    vue.clear_items()
    await vue._build_page("levels")
    vue.refresh = mock.AsyncMock()
    return vue


async def main() -> int:
    from aiohttp import web

    from utils import event_backgrounds
    from web import dashboard
    from web.dashboard_api_community import register as register_community_routes

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    membre = guild.get_member(h.TARGET_ID)

    async def annonce() -> str:
        """Fait gagner un niveau à un membre et rend ce qui part dans le salon."""
        since = len(h.CALLS)
        cog = bot.get_cog("Levels")
        message = SimpleNamespace(guild=guild, author=membre, channel=guild.get_channel(h.CID))
        with mock.patch.object(cog, "_apply_xp_delta", mock.AsyncMock(return_value=(500, 3, True))):
            await cog._process_xp(message, await bot.db.get_stats_settings(guild.id), await bot.db.get_guild_config(guild.id))
        await h.settle(idle=0.3, maximum=4)
        return h.visible_text(h.CALLS[since:])

    check("niveau" not in await annonce(), "aucune annonce tant que personne ne l'a demandée")

    vue = await page_niveaux(bot, guild)
    sections = [s for s in vue.walk_children() if isinstance(s, discord.ui.Section)
                and "passage de niveau" in "".join(getattr(t, "content", "") for t in s.children)]
    menus = [m for m in vue.walk_children() if isinstance(m, discord.ui.Select)
             and "Fond de la carte" in str(m.placeholder)]
    check(len(sections) == len(menus) == 1, "/setup → Niveaux propose la carte et son fond")
    check(vue.total_children_count <= 40, "la page tient dans la limite de Discord", vue.total_children_count)
    if sections and menus:
        await sections[0].accessory.callback(mock.MagicMock())
        menus[0]._values = ["preset:dark"]
        with mock.patch.object(type(menus[0]), "values", ["preset:dark"]):
            await menus[0].callback(mock.MagicMock())
        check((await bot.db.get_guild_config(guild.id))["level_image_url"] == "preset:dark", "le fond choisi est enregistré")
        interaction = mock.MagicMock()
        interaction.response.send_modal = mock.AsyncMock()
        interaction.response.defer = mock.AsyncMock()
        interaction.guild, interaction.user = guild, guild.get_member(h.ADMIN_ID)
        with mock.patch.object(type(menus[0]), "values", ["preset:custom"]):
            await menus[0].callback(interaction)
        fenetre = interaction.response.send_modal.await_args.args[0]
        image = io.BytesIO()
        Image.new("RGB", (40, 20), (255, 0, 0)).save(image, "PNG")
        fenetre.fichier = SimpleNamespace(values=[
            SimpleNamespace(size=100, read=mock.AsyncMock(return_value=image.getvalue()))])
        await fenetre.on_submit(interaction)
        check(await event_backgrounds.lire(bot, guild.id, "level") and vue.refresh.await_count == 3,
              "« Votre image » envoyée depuis /setup devient le fond")

        texte = await annonce()
        check("vous passez au niveau **3**" in texte, "activée dans /setup, l'annonce part", texte)

    app = web.Application()
    app["bot"] = bot
    register_community_routes(app, dashboard)
    put = next(r.handler for r in app.router.routes() if r.method == "PUT" and r.resource.canonical.endswith("/levels"))
    session = {"user": {"id": str(h.ADMIN_ID)}}
    for actif in (False, True):
        requete = SimpleNamespace(match_info={"guild_id": str(guild.id)}, app=app,
                                  json=mock.AsyncMock(return_value={"level_announce_enabled": actif}))
        with mock.patch.multiple(dashboard, _manageable_guild=mock.AsyncMock(return_value=(session, guild, None)),
                                 _require_csrf=lambda *_a: None):
            await put(requete)
        check(("vous passez au niveau" in await annonce()) is actif,
              f"dashboard : l'interrupteur {'activé' if actif else 'coupé'} est respecté")

    print(f"\n{sum(RESULTS)}/{len(RESULTS)} étapes réussies.", flush=True)
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    except BaseException:
        import traceback
        traceback.print_exc()
        code = 1
    sys.stdout.flush()
    os._exit(code)

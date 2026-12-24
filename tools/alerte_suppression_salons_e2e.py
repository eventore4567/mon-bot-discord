#!/usr/bin/env python3
"""Suppression de salons : des messages courts, qui disent qui et quoi (24/12/2026).

Avant : une ligne « Salon · x — Emplacement · textuel x » par salon, sans responsable ;
un MP en trois paragraphes sans aucun nom de salon ; une règle et un motif identiques.

    python3 tools/alerte_suppression_salons_e2e.py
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
    from cogs import setup_v2_core as core
    from utils import log_service

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    await log_service.set_log_channel(bot, guild.id, "channels", h.LOGCID)
    await log_service.set_log_enabled(bot, guild.id, "channels", True)
    for module in ("logs", "security"):
        await core.set_module_enabled(bot, guild.id, module, True, actor_id=h.ADMIN_ID)
    await bot.db.set_automod(guild.id, "antinuke", 1)
    bot.get_cog("Automod").automod_cache.clear()

    auteurs: dict[int, int] = {}

    async def audit(self, *, action=None, **_kwargs):
        if action is discord.AuditLogAction.channel_delete:
            for salon_id, auteur_id in reversed(auteurs.items()):
                entree = type("Entree", (), {})()
                entree.id, entree.action = salon_id + 5, action
                entree.user, entree.user_id = guild.get_member(auteur_id), auteur_id
                entree.target, entree._target_id = discord.Object(salon_id), salon_id
                entree.reason = entree.extra = None
                entree.created_at = discord.utils.utcnow()
                yield entree

    discord.Guild.audit_logs = audit
    suivant = iter(range(300000000000000001, 300000000000001000))

    async def supprimer(auteur_id: int, nombre: int, *, pause: float = 0.0):
        debut = len(h.CALLS)
        salons = []
        for i in range(nombre):
            salon = discord.TextChannel(state=bot._connection, guild=guild, data={
                "id": str(next(suivant)), "type": 0, "name": f"salon-{i}", "position": 20 + i,
                "permission_overwrites": [], "parent_id": None, "nsfw": False, "topic": None})
            guild._add_channel(salon)
            salons.append(salon)
        for salon in salons:
            auteurs[salon.id] = auteur_id
            guild._remove_channel(salon)
            bot.dispatch("guild_channel_delete", salon)
            await asyncio.sleep(pause)
        await h.settle(idle=8, maximum=25)
        envois = [(p, h.visible_text([(m, p, js)])) for m, p, js in h.CALLS[debut:]
                  if m == "POST" and p.endswith("/messages")]
        logs = [t for p, t in envois if p == f"/channels/{h.LOGCID}/messages" and "supprimé" in t]
        return logs, [t for p, t in envois if p != f"/channels/{h.LOGCID}/messages"]

    logs, mps = await supprimer(h.AUTHOR_ID, 6)
    check(len(logs) == 1 and "6 salons supprimés" in logs[0], "propriétaire : une carte, avec le nombre", str(logs)[:400])
    check(f"Par :** <@{h.AUTHOR_ID}>" in logs[0] and logs[0].count(str(h.AUTHOR_ID)) == 1
          and "Emplacement" not in logs[0] and "Salon :" not in logs[0],
          "le responsable est nommé une fois, sans ligne répétée", logs[0][:400])
    check(all(f"salon-{i}" in logs[0] for i in range(6)) and not mps, "tous les noms, aucun MP", str(mps)[:200])

    logs, mps = await supprimer(h.AUTHOR_ID, 4, pause=3.0)
    check(len(logs) == 1 and "4 salons supprimés" in logs[0], "supprimés à la main, un par un : une seule carte", str(logs)[:400])

    logs, _ = await supprimer(h.AUTHOR_ID, 1)
    check(len(logs) == 1 and "Salon supprimé" in logs[0] and "salon-0" in logs[0], "un seul salon : sa carte habituelle", str(logs)[:300])

    logs, _ = await supprimer(h.AUTHOR_ID, 150)
    texte = "\n".join(logs)
    check(all(f"`salon-{i}`" in texte for i in range(150)), "150 salons : aucun nom perdu", f"{len(logs)} carte(s)")

    logs, mps = await supprimer(h.ADMIN_ID, 6)
    check(len(mps) == 1 and all(f"salon-{i}" in mps[0] for i in range(3)) and str(h.ADMIN_ID) in mps[0],
          "admin : le MP dit qui et quels salons", str(mps)[:500])
    check(bool(mps) and "Sanctionner aussi les admins" in mps[0] and mps[0].count("###") <= 2 and len(mps[0]) < 420,
          "admin : le MP reste court et garde le réglage", str(mps)[:500])

    _, mps = await supprimer(h.TARGET_ID, 6)
    raid = next((t for t in mps if "Anti-nuke" in t), "")
    check("Suppression massive de salons" in raid and "banni" in raid and "Règle" not in raid and "Date" not in raid,
          "raid : le MP garde motif et action, sans ligne en double", raid[:500])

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

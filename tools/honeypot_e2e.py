#!/usr/bin/env python3
"""Salon piège (honeypot) : texte, image seule et commande sont tous attrapés.

27/10/2026, Jayden : « le honeypot marche pas quand on met des images et quand on
lance des commandes ». Le piège ne vise que les comptes « non vérifié » : un test fait
avec un compte membre, vérifié, staff ou placé au-dessus de SentriX ne déclenche
rien — par conception, mais en silence. La raison est maintenant tracée.

    python3 tools/honeypot_e2e.py
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402

import sentrix_e2e_harness as h  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402

NON_VERIFIE = 100000000000000301
IMAGE = {"id": "9001", "filename": "spam.png", "size": 10, "url": "https://cdn.discordapp.com/x/spam.png",
         "proxy_url": "https://media.discordapp.net/x/spam.png", "content_type": "image/png"}


async def main() -> int:
    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    state = bot._connection
    guild._add_role(discord.Role(guild=guild, state=state, data={
        "id": str(NON_VERIFIE), "name": "Non vérifié", "permissions": "0", "position": 1, "color": 0,
        "hoist": False, "managed": False, "mentionable": False}))
    v71 = sys.modules["cogs.security_verification_v71"]
    await v71.ensure_schema(bot)
    await bot.db.execute(
        "INSERT INTO honeypot_verification (guild_id, enabled, trap_channel_id, unverified_role_id, verified_role_id, sanction, created_at) "
        "VALUES (?,1,?,?,?,'kick',?) ON CONFLICT(guild_id) DO UPDATE SET enabled=1, trap_channel_id=excluded.trap_channel_id, "
        "unverified_role_id=excluded.unverified_role_id, verified_role_id=excluded.verified_role_id",
        (h.GID, h.CID, NON_VERIFIE, h.MEMBER_ROLE_ID, int(time.time())))
    await v71.settings(bot, h.GID)
    await bot.db.execute("UPDATE sentrix_security_v71 SET honeypot_enabled=1, honeypot_action='kick', "
                         "honeypot_delete_message=1 WHERE guild_id=?", (h.GID,))

    async def poster(uid: int, roles: tuple, contenu: str, image: bool = False) -> list:
        guild._add_member(discord.Member(data=h.member_payload(uid, f"c{uid % 1000}", list(roles)), guild=guild, state=state))
        msg = h.build_message(bot, guild, contenu, author_id=uid, author_name=f"c{uid % 1000}", author_roles=roles)
        if image:
            msg.attachments = [discord.Attachment(data=IMAGE, state=state)]
        since = len(h.CALLS)
        bot.dispatch("message", msg)
        await h.settle(idle=0.5, maximum=4)
        return [(m, p) for m, p, _ in h.CALLS[since:] if m == "DELETE"]

    for nom, uid, contenu, image in (("texte", 100000000000000501, "nitro gratuit ici", False),
                                     ("image seule", 100000000000000502, "", True),
                                     ("commande", 100000000000000503, "+ping", False)):
        actes = await poster(uid, (NON_VERIFIE,), contenu, image)
        check(any("/messages/" in p for _m, p in actes) and any(p.endswith(f"/members/{uid}") for _m, p in actes),
              f"compte non vérifié, {nom} : message supprimé et compte sanctionné", str(actes))

    # 05/11/2026 : un membre vérifié peut être piraté : le piège le prend aussi.
    actes = await poster(100000000000000504, (h.MEMBER_ROLE_ID,), "salut")
    check(any(p.endswith("/members/100000000000000504") for _m, p in actes),
          "un membre vérifié qui écrit dans le piège est sanctionné", str(actes))

    # 04/11/2026 : un membre ordinaire (ni staff, ni vérifié, sans le rôle « non
    # vérifié ») qui écrit dans le salon piège est pris lui aussi.
    actes = await poster(100000000000000505, (), "salut")
    check(any(p.endswith("/members/100000000000000505") for _m, p in actes),
          "un membre ordinaire non vérifié qui écrit dans le piège est sanctionné", str(actes))

    # 30/11/2026 : un softban doit purger le spam (24 h) ; il n'effaçait rien (0).
    await bot.db.execute("UPDATE sentrix_security_v71 SET honeypot_action='softban' WHERE guild_id=?", (h.GID,))
    purges: list = []
    ban_original = discord.Guild.ban

    async def ban_espion(self, user, **kwargs):
        purges.append(kwargs.get("delete_message_seconds"))
        return await ban_original(self, user, **kwargs)

    discord.Guild.ban = ban_espion
    msg = h.build_message(bot, guild, "spam spam", author_id=100000000000000506, author_name="c506",
                          author_roles=(NON_VERIFIE,))
    # Après build_message (qui réécrit la fiche) : arrivé à l'instant, profil de bot.
    fiche = h.member_payload(100000000000000506, "c506", [NON_VERIFIE])
    fiche["joined_at"] = discord.utils.utcnow().isoformat()
    recent = discord.Member(data=fiche, guild=guild, state=state)
    guild._add_member(recent)
    msg.author = recent
    bot.dispatch("message", msg)
    await h.settle(idle=0.5, maximum=4)
    discord.Guild.ban = ban_original
    check(purges and all(p == 86400 for p in purges), "softban d'un compte récent : 24 h de messages effacés", str(purges))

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

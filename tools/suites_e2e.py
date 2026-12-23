#!/usr/bin/env python3
"""Les suites SentriX : sous une sanction, les gestes logiques d'après, en boutons.

Un bouton n'est qu'une commande pré-remplie, exécutée au nom de celui qui clique :
même décision de permission, même hiérarchie, même log, sa propre référence.

    python3 tools/suites_e2e.py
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
from suggestions_e2e import RESULTS, _buttons, check, click  # noqa: E402

ADMIN = dict(author_id=h.ADMIN_ID, author_roles=(h.ADMIN_ROLE_ID,))


def ids_in(since: int, channel_id: int) -> list[str]:
    found = []
    for m, p, js in h.CALLS[since:]:
        if m == "POST" and p == f"/channels/{channel_id}/messages":
            found += [b.get("custom_id", "") for b in _buttons({"components": (js or {}).get("components", [])})]
    return found


def ids_anywhere(since: int) -> list[str]:
    found = []
    for m, p, js in h.CALLS[since:]:
        data = (js or {}).get("data") if isinstance((js or {}).get("data"), dict) else (js or {})
        if isinstance(data, dict):
            found += [b.get("custom_id", "") for b in _buttons({"components": data.get("components", [])})]
    return found


def timeouts(since: int, user_id: int) -> list:
    return [js.get("communication_disabled_until") for m, p, js in h.CALLS[since:]
            if m == "PATCH" and p == f"/guilds/{h.GID}/members/{user_id}" and isinstance(js, dict)
            and "communication_disabled_until" in js]


async def main() -> int:
    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    bot.get_cog("Moderation").SANCTION_DUPLICATE_TTL = 0

    # 1 — Un avertissement propose ses suites.
    since = len(h.CALLS)
    await asyncio.wait_for(h.run_prefix(bot, guild, f"+warn <@{h.SECOND_ID}> spam", **ADMIN), 15)
    await h.settle(idle=0.4, maximum=3)
    ids = ids_in(since, h.CID)
    timeout = next((i for i in ids if ":timeout:" in i), None)
    # 04/11/2026 : plus de bouton « Historique » sous les sanctions.
    check(not any(":history:" in i for i in ids) and timeout is not None and f":{h.SECOND_ID}:SX-" in timeout,
          "+warn : bouton Exclure 10 min (sans Historique), lié au membre et à la référence", str(ids))
    # Un ancien message déjà publié garde son bouton Historique : il doit marcher.
    history = (timeout or "").replace(":timeout:", ":history:")

    # 2 — Un simple membre clique « Exclure 10 min » : même refus que s'il avait tapé la commande.
    since = await click(bot, timeout or "", h.next_id(), "membre")
    await h.settle(idle=0.4, maximum=3)
    check(not timeouts(since, h.SECOND_ID), "un membre qui clique n'exclut personne")
    check("accès" in h.visible_text(h.CALLS[since:]).lower(), "il reçoit le refus de permission", h.visible_text(h.CALLS[since:])[:160])

    # 3 — L'administrateur clique : l'exclusion part, tracée comme un geste par bouton.
    since = await click(bot, timeout or "", h.next_id(), "admin")
    await h.settle(idle=0.6, maximum=4)
    check(any(timeouts(since, h.SECOND_ID)), "l'administrateur qui clique exclut le membre 10 min", str(timeouts(since, h.SECOND_ID)))
    row = await bot.db.fetchone("SELECT command, transport, outcome, actor_id, target_id, detail FROM sentrix_traces "
                                "ORDER BY created_at DESC, rowid DESC LIMIT 1")
    check(row is not None and row["command"] == "mute" and row["transport"] == "bouton" and row["outcome"] == "ok"
          and row["actor_id"] == h.ADMIN_ID and row["target_id"] == h.SECOND_ID,
          "trace : mute, par bouton, par l'administrateur, sur le membre", str(dict(row) if row else None))
    origin = (timeout or "").rsplit(":", 1)[-1]
    check(row is not None and row["detail"] == f"suite de {origin}",
          "la trace de l'exclusion note l'avertissement dont elle est la suite", str(dict(row) if row else None))
    logs = [c for c in h.CALLS[since:] if c[1] == f"/channels/{h.LOGCID}/messages"]
    check(len(logs) == 1, "l'exclusion par bouton a sa carte de log", f"{len(logs)} carte(s)")
    flags = [((js or {}).get("data") or {}).get("flags") for m, p, js in h.CALLS[since:] if p.endswith("/callback")]
    check(any((f or 0) & 64 for f in flags), "la réponse au clic est privée (éphémère)", str(flags))

    # 3 bis — 23/12/2026 (Jayden) : plus de « Lever l'exclusion » sous une exclusion.
    # Le bouton d'une carte déjà publiée doit encore marcher.
    check(not any("untimeout" in i for i in ids_anywhere(since)), "l'exclusion ne propose plus « Lever l'exclusion »",
          str(ids_anywhere(since)))
    since = await click(bot, f"sx:suite:mute:untimeout:{h.SECOND_ID}:{origin}", h.next_id(), "admin")
    await h.settle(idle=0.6, maximum=4)
    check(None in timeouts(since, h.SECOND_ID), "« Lever l'exclusion » lève réellement l'exclusion", str(timeouts(since, h.SECOND_ID)))

    # 3 ter — Bannissement : plus de « Débannir », ni en réponse ni dans le journal (23/12/2026).
    since = len(h.CALLS)
    await asyncio.wait_for(h.run_prefix(bot, guild, f"+ban <@{h.SECOND_ID}> raid", **ADMIN), 15)
    await h.settle(idle=0.6, maximum=4)
    check(any(m == "POST" and p == f"/channels/{h.LOGCID}/messages" for m, p, _ in h.CALLS[since:]),
          "+ban : la carte de log est bien partie")
    check(not any("unban" in i for i in ids_anywhere(since)), "+ban : aucun bouton « Débannir »",
          str(ids_anywhere(since)))
    since = await click(bot, f"sx:suite:ban:unban:{h.SECOND_ID}:{origin}", h.next_id(), "admin")
    await h.settle(idle=0.6, maximum=4)
    check(any(m == "DELETE" and p == f"/guilds/{h.GID}/bans/{h.SECOND_ID}" for m, p, _ in h.CALLS[since:]),
          "« Débannir » lève réellement le bannissement")

    # 3 quater — Pareil avec les commandes slash.
    since = len(h.CALLS)
    await asyncio.wait_for(h.run_slash(bot, guild, f"mute member={h.SECOND_ID} duration=10m"), 15)
    await h.settle(idle=0.6, maximum=4)
    check(any(timeouts(since, h.SECOND_ID)) and not any("untimeout" in i for i in ids_anywhere(since)),
          "/mute : exclusion appliquée, sans bouton d'annulation", str(ids_anywhere(since)))
    for spec, cible in ((f"ban member={h.SECOND_ID}", h.SECOND_ID),
                        (f"moderation tempban member={h.TARGET_ID} duration=10m", h.TARGET_ID)):
        since = len(h.CALLS)
        await asyncio.wait_for(h.run_slash(bot, guild, spec), 15)
        await h.settle(idle=0.6, maximum=4)
        agi = any(m == "PUT" and p == f"/guilds/{h.GID}/bans/{cible}" for m, p, _ in h.CALLS[since:])
        check(agi and not any("unban" in i for i in ids_anywhere(since)),
              f"/{spec.split(' member')[0]} : sanction appliquée, sans bouton d'annulation",
              h.visible_text(h.CALLS[since:])[:200] + str(ids_anywhere(since)))

    # 4 — Historique (bouton d'un ancien message) : le dossier du membre, en privé.
    since = await click(bot, history or "", h.next_id(), "admin")
    await h.settle(idle=0.4, maximum=3)
    shown = h.visible_text(h.CALLS[since:])
    # Dossier premium (PR #503) : « 1 avert. · 1 timeouts · 1 bans… ».
    check(any(mot in shown for mot in ("Avertissement", "avertissement", "avert.")),
          "Historique montre le dossier du membre", shown[:200])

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

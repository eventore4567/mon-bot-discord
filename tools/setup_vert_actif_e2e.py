#!/usr/bin/env python3
"""/setup : « vert = actif » sur l'accueil, page Sécurité allégée (29/11/2026).

Jayden : « ce qui est en vert est gris, genre les boutons du haut » et « dans
sécurité trop de trucs ».

    python3 tools/setup_vert_actif_e2e.py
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


def _textes(view) -> str:
    return "\n".join(i.content for i in view.walk_children() if isinstance(i, discord.ui.TextDisplay))


async def main() -> int:
    from cogs import setup_control_center as setup_ui
    from cogs import setup_experience_v74 as v74

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    view = v74.SentriXSetupV74(bot, guild, h.ADMIN_ID)
    await view.prepare()

    states = await setup_ui.module_switch_states(bot, guild.id)
    view.clear_items()
    await view._build_home()
    ouvrir = [i for i in view.walk_children() if isinstance(i, discord.ui.Button) and i.label == "Ouvrir"]
    attendus = [any(states.get(p) == "enabled" for p in pages) for *_, pages in v74.SECTIONS]
    styles = [b.style == discord.ButtonStyle.success for b in ouvrir]
    check(len(ouvrir) == len(v74.SECTIONS) and styles == attendus,
          "accueil : « Ouvrir » vert si la section a un module actif, gris sinon", f"{styles} / {attendus}")
    check(any(styles), "au moins une section active est en vert", str(styles))

    view.page = "section:securite"
    view.clear_items()
    await view._build_page(view.page)
    texte = _textes(view)
    libelles = [i.label for i in view.walk_children() if isinstance(i, discord.ui.Button)]
    check("coupée" not in texte, "Sécurité : plus de « N protection(s) coupée(s) » en double du compteur", texte[:300])
    check("### Protections" not in texte, "Sécurité : plus de titre « Protections » en double", texte[:300])
    check("Anti-raid auto" in libelles, "le bouton dit « Anti-raid auto »", str(libelles))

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

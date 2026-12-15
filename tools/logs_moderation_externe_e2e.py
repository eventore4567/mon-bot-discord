#!/usr/bin/env python3
"""Logs : une sanction faite par un AUTRE bot ou à la main est détaillée (15/12/2026).

Demande : « un ban d'un autre bot que SentriX ou d'un utilisateur doit apparaître,
tout ce qu'un autre bot fait doit être détaillé dans les logs ». La carte dit qui a
sanctionné (et que c'est un bot), la raison, et dit pourquoi l'auteur manque au
lieu de taire la ligne.

    python3 tools/logs_moderation_externe_e2e.py
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import sentrix_e2e_harness as h  # noqa: E402
from suggestions_e2e import RESULTS, check  # noqa: E402

AUTRE_BOT = 900000000000000001
CIBLE = 900000000000000002


async def main() -> int:
    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    perms = discord.Permissions.all()
    perms.administrator = False
    type(guild.me).guild_permissions = property(lambda _self: perms)
    logs = bot.get_cog("Logs")
    cartes = []

    async def capture(_guild, kind, panel, **_kw):
        cartes.append((kind, panel))

    logs._send = capture
    cible = SimpleNamespace(id=CIBLE, name="cible", display_name="cible", bot=False,
                            display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png"),
                            avatar=None, created_at=discord.utils.utcnow(), mention=f"<@{CIBLE}>")

    def champs(panel) -> str:
        if isinstance(panel, discord.Embed):
            return "\n".join(f"{f.name}: {f.value}" for f in panel.fields)
        return str(getattr(panel, "to_components", lambda: panel)())

    # 1 — Ban par un autre bot, avec raison.
    autre = SimpleNamespace(id=AUTRE_BOT, bot=True)
    audit = SimpleNamespace(id=1, reason="Banni par Modo#0001 : spam")

    async def audit_bot(*_a, **_k):
        return autre, audit

    logs._audit_actor = audit_bot
    await logs.on_member_ban(guild, cible)
    texte = champs(cartes[-1][1]) if cartes else ""
    check(cartes and cartes[-1][0] == "member_ban", "le ban d'un autre bot produit une carte « member_ban »")
    check(f"<@{AUTRE_BOT}> · bot" in texte, "la carte dit que le modérateur est un bot", texte[:300])
    check("Banni par Modo#0001 : spam" in texte, "la raison donnée par l'autre bot est reprise", texte[:300])

    # 2 — Ban sans auteur trouvable, SentriX sans « Voir les logs du serveur ».
    async def audit_vide(*_a, **_k):
        return None, None

    logs._audit_actor = audit_vide
    perms.view_audit_log = False
    await logs.on_member_ban(guild, cible)
    texte = champs(cartes[-1][1])
    check("Modérateur: Inconnu : SentriX n'a pas « Voir les logs du serveur »" in texte,
          "auteur introuvable : la carte dit pourquoi au lieu de taire la ligne", texte[:300])
    perms.view_audit_log = True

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

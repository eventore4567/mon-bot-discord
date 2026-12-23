#!/usr/bin/env python3
"""Ce qu'on demande à l'oral est vraiment exécuté (Jayden, 23/12/2026).

Sur le bot démarré, à partir de ce que rend le modèle vocal : la vraie commande de musique
répond, un changement du serveur demande un clic, un membre sans droit est refusé.

    python3 tools/voix_actions_e2e.py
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

import sentrix_e2e_harness as h  # noqa: E402

RESULTS: list[bool] = []


def check(ok: bool, label: str, detail: object = "") -> None:
    RESULTS.append(bool(ok))
    print(("OK   " if ok else "ÉCHEC ") + label + (f" — {str(detail)[:500]}" if not ok else ""), flush=True)


async def main() -> int:
    from cogs import voix_ia

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    cog = bot.get_cog("VoixIA")
    salon = guild.get_channel(h.CID)
    session = SimpleNamespace(avis=h.build_message(bot, guild, "avis", author_id=h.BOT_ID), salon=salon)

    async def dire(membre_id: int, texte: str, *appels) -> tuple[str, list]:
        since = len(h.CALLS)
        await asyncio.wait_for(cog.agir(session, guild.get_member(membre_id), texte, list(appels)), 30)
        await h.settle(idle=0.4, maximum=5)
        return h.visible_text(h.CALLS[since:]), h.CALLS[since:]

    for geste in voix_ia._MUSIQUE:
        ligne = voix_ia.ligne_musique({"geste": geste, "recherche": "Ninho", "volume": 40})
        nom = " ".join(ligne.split()[:2])
        check(bot.get_command(nom) is not None, f"« {geste} » correspond à une commande chargée", ligne)

    texte, _ = await dire(h.ADMIN_ID, "SentriX mets Ninho", ("musique", {"geste": "jouer", "recherche": "Ninho"}))
    check("vocal" in texte.casefold(), "la vraie commande de musique répond dans le tchat", texte)

    texte, appels = await dire(h.ADMIN_ID, "SentriX, crée un salon textuel jeux", ("action", {}))
    crees = [p for m, p, _ in appels if m == "POST" and p.endswith("/channels")]
    check("Confirmation requise" in texte and not crees, "créer un salon demande d'abord un clic", texte)

    cible = guild.get_member(h.TARGET_ID).display_name
    for ordre in (f"rends muet {cible}", f"expulse {cible}"):
        texte, appels = await dire(h.ADMIN_ID, f"SentriX, {ordre}", ("action", {}))
        touches = [p for m, p, _ in appels if m in {"PATCH", "PUT", "DELETE"} and "/members/" in p]
        check("Confirmation requise" in texte and not touches, f"« {ordre} » demande d'abord un clic", (texte, touches))

    reponses = [(await dire(h.ADMIN_ID, "SentriX", ("musique", {"geste": g})))[0] for g in ("pause", "reprendre", "pause")]
    check(all(reponses), "des ordres à la suite sont tous traités", reponses)

    texte, appels = await dire(h.TARGET_ID, "SentriX, verrouille le salon", ("action", {}))
    modifies = [p for m, p, _ in appels if m in {"PUT", "PATCH", "DELETE"} and "/channels/" in p and "/messages" not in p]
    check(bool(texte) and not modifies, "un simple membre ne change rien au serveur", (texte, modifies))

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

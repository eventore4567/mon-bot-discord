#!/usr/bin/env python3
"""Créer un panneau à plusieurs types : un seul formulaire, puis Publier.

23/12/2026 (Jayden) : « créer un panel avec plusieurs choses, envie de mourir comme
c'est dur ». Joué sur le bot démarré, avec les composants réellement envoyés à Discord.

    python3 tools/ticket_panel_creation_e2e.py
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
from suggestions_e2e import _base  # noqa: E402

RESULTS: list[bool] = []
ADMIN = (h.ADMIN_ID, (h.ADMIN_ROLE_ID,))


def check(ok: bool, label: str, detail: object = "") -> None:
    RESULTS.append(bool(ok))
    print(("OK   " if ok else "ÉCHEC ") + label + (f" — {str(detail)[:600]}" if not ok else ""), flush=True)


def composants(node) -> list[dict]:
    """Tous les composants à identifiant d'une charge envoyée à Discord."""
    if isinstance(node, list):
        return [c for n in node for c in composants(n)]
    if not isinstance(node, dict):
        return []
    trouves = [node] if node.get("custom_id") and node.get("type") else []
    return trouves + [c for v in node.values() if isinstance(v, (dict, list)) for c in composants(v)]


def trouver(since: int, texte: str) -> dict | None:
    """Dernier bouton ou menu envoyé dont le libellé contient ``texte``."""
    tous = [c for _, _, js in h.CALLS[since:] for c in composants(js)]
    return next((c for c in reversed(tous) if texte in f"{c.get('label')} {c.get('placeholder')}"), None)


def message_de(bot, composant: dict) -> int:
    """Le message qui porte ce composant, comme Discord le renvoie au clic."""
    cle = (composant["type"], composant["custom_id"])
    vues = bot._connection._view_store._views
    return next((mid for mid, items in vues.items() if mid and cle in items), h.STATE["msg_seq"])


async def agir(bot, composant: dict, valeurs=None) -> int:
    since = len(h.CALLS)
    genre = composant["type"]
    data = {"custom_id": composant["custom_id"], "component_type": genre}
    if valeurs is not None:
        data["values"] = [str(v) for v in valeurs]
        if genre != 3:  # Discord ne joint « resolved » qu'aux menus de salons et de rôles.
            data["resolved"] = resolus(valeurs)
    inter = discord.Interaction(
        data=_base(*ADMIN, kind=3, data=data, message=h.message_payload(message_de(bot, composant), h.CID, "")),
        state=bot._connection)
    bot._connection._view_store.dispatch_view(genre, composant["custom_id"], inter)
    await h.settle(idle=0.5, maximum=6)
    return since


def resolus(ids) -> dict:
    roles = {str(i): {"id": str(i), "name": "Modérateur", "permissions": "0", "position": 3, "color": 0,
                      "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None},
                      "hoist": False, "managed": False, "mentionable": False, "flags": 0}
             for i in ids if i == h.MOD_ROLE_ID}
    salons = {str(i): {"id": str(i), "name": "salon", "type": 4 if i == h.CATEGORY_ID else 0, "permissions": "0"}
              for i in ids if i in (h.CID, h.LOGCID, h.CATEGORY_ID)}
    return {"roles": roles, "channels": salons}


def formulaire(since: int) -> dict | None:
    return next((js["data"] for _, _, js in reversed(h.CALLS[since:])
                 if isinstance(js, dict) and js.get("type") == 9), None)


async def remplir(bot, modal: dict, reponses: list) -> int:
    since = len(h.CALLS)
    champs, ids = [], []
    for etiquette, valeur in zip(modal["components"], reponses, strict=True):
        champ = etiquette["component"]
        contenu = {"type": champ["type"], "custom_id": champ["custom_id"], "id": 1}
        if champ["type"] == 4:
            contenu["value"] = valeur
        else:
            contenu["values"] = [str(v) for v in valeur]
            ids += valeur
        champs.append({"type": 18, "id": 1, "component": contenu})
    resolved = resolus(ids)
    inter = discord.Interaction(
        data=_base(*ADMIN, kind=5, data={"custom_id": modal["custom_id"], "components": champs, "resolved": resolved},
                   message=h.message_payload(h.STATE["msg_seq"], h.CID, "")),
        state=bot._connection)
    bot._connection._view_store.dispatch_modal(modal["custom_id"], inter, champs, resolved)
    await h.settle(idle=0.6, maximum=8)
    return since


async def page_tickets(bot, guild, libelle: str) -> int:
    """/setup → Tickets, puis le bouton demandé."""
    from cogs import setup_experience_v74 as v74

    vue = v74.SentriXSetupV74(bot, guild, h.ADMIN_ID)
    await vue.prepare()
    vue.page = "tickets"
    vue.clear_items()
    await vue._build_page("tickets")
    boutons = {b.label: b for b in vue.walk_children() if isinstance(b, discord.ui.Button)}
    check(libelle in boutons, f"/setup → Tickets propose « {libelle} »", list(boutons))
    since = len(h.CALLS)
    if libelle in boutons:
        await boutons[libelle].callback(discord.Interaction(
            data=_base(*ADMIN, kind=3, data={"custom_id": "x", "component_type": 2},
                       message=h.message_payload(h.next_id(), h.CID, "")), state=bot._connection))
        await h.settle(idle=0.4, maximum=4)
    return since


async def main() -> int:
    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    db = bot.db

    since = await page_tickets(bot, guild, "Créer mon panneau")
    modal = formulaire(since)
    genres = [c.get("component", {}).get("type") for c in (modal or {}).get("components", [])]
    check(genres == [4, 8, 6, 8, 8], "un seul formulaire : types, salon, équipe, catégorie, logs", genres)
    if genres != [4, 8, 6, 8, 8]:
        return 1

    since = await remplir(bot, modal, [
        "🎫 Support\n💰 Achat\n\nPartenariat\nsupport", [h.CID], [h.MOD_ROLE_ID], [], [h.LOGCID]])
    panneaux = await db.fetchall("SELECT * FROM ticket_panels_v2 WHERE guild_id=?", (h.GID,))
    check(len(panneaux) == 1 and panneaux[0]["channel_id"] == h.CID, "le panneau est créé avec son salon", panneaux)
    types = await db.fetchall("SELECT * FROM ticket_types WHERE guild_id=? ORDER BY position", (h.GID,))
    check([(t["name"], t["emoji"]) for t in types][:2] == [("Support", "🎫"), ("Achat", "💰")] and len(types) == 3,
          "trois types d'un coup, doublon et ligne vide ignorés", [(t["name"], t["emoji"]) for t in types])
    check(all((t["staff_role_id"], t["category_id"], t["log_channel_id"]) == (h.MOD_ROLE_ID, h.CATEGORY_ID, h.LOGCID)
              for t in types), "équipe, catégorie et logs appliqués à tous", [dict(t) for t in types])
    texte = h.visible_text(h.CALLS[since:])
    check("Prêt à publier" in texte and "Partenariat" in texte, "l'écran résume le panneau", texte)

    # Un réglage met l'écran à jour, sans nouveau message.
    options = trouver(since, "Personnaliser")
    ecran = since
    since = await agir(bot, options, ["style"])
    envois = [js.get("type") for m, p, js in h.CALLS[since:] if p.endswith("/callback") and isinstance(js, dict)]
    check(envois == [7], "changer l'affichage met à jour le même message", h.CALLS[since:])
    check("boutons" in h.visible_text(h.CALLS[since:]), "le nouvel affichage est visible")

    since = await agir(bot, trouver(ecran, "Ajouter un type"))
    since = await remplir(bot, formulaire(since), ["🐛 Bug\nAchat"])
    bug = await db.fetchone("SELECT * FROM ticket_types WHERE guild_id=? AND name='Bug'", (h.GID,))
    check(bug and bug["staff_role_id"] == h.MOD_ROLE_ID and bug["category_id"] == h.CATEGORY_ID,
          "un type ajouté reprend les réglages communs", bug and dict(bug))
    check("Non ajoutés" in h.visible_text(h.CALLS[since:]), "un nom déjà pris est signalé", h.visible_text(h.CALLS[since:]))

    since = await agir(bot, trouver(ecran, "Publier"))
    publies = [js for m, p, js in h.CALLS[since:] if m == "POST" and p == f"/channels/{h.CID}/messages"]
    boutons = [c.get("label") for js in publies for c in composants(js)]
    check(boutons == ["Support", "Achat", "Partenariat", "Bug"], "le panneau publié propose les quatre types", boutons)
    check("Déjà publié" in h.visible_text(h.CALLS[since:]), "l'éditeur indique que c'est publié",
          json.dumps(h.CALLS[since:], ensure_ascii=False, default=str)[-600:])

    # @everyone choisi comme équipe ne doit jamais rendre un ticket public.
    await db.execute("UPDATE ticket_types SET staff_role_id=? WHERE id=?", (h.GID, types[0]["id"]))
    since = len(h.CALLS)
    await bot.get_cog("Tickets").start_ticket_flow(discord.Interaction(
        data=_base(h.TARGET_ID, (h.MEMBER_ROLE_ID,), kind=3, data={"custom_id": "x", "component_type": 2},
                   message=h.message_payload(h.next_id(), h.CID, "")), state=bot._connection), types[0]["id"])
    await h.settle(idle=0.5, maximum=6)
    crees = [js for m, p, js in h.CALLS[since:] if m == "POST" and p.endswith("/channels")]
    voir = discord.Permissions.view_channel.flag
    ouverts = [o for js in crees for o in js.get("permission_overwrites", [])
               if str(o["id"]) == str(h.GID) and int(o["allow"]) & voir]
    check(len(crees) == 1 and not ouverts, "un ticket reste privé même si l'équipe est @everyone", crees)

    # Reprendre un panneau existant depuis la liste.
    since = await page_tickets(bot, guild, "Tout personnaliser")
    since = await agir(bot, trouver(since, "Panels"))
    liste = trouver(since, "Modifier un panneau")
    check(liste is not None, "la liste permet de rouvrir un panneau")
    if liste:
        since = await agir(bot, liste, [panneaux[0]["id"]])
        check(trouver(since, "Publier") is not None, "l'éditeur du panneau choisi s'ouvre")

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

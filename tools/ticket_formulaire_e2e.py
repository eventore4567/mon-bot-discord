#!/usr/bin/env python3
"""Formulaire de ticket réglé dans le dashboard, rempli par un membre (23/12/2026).

    python3 tools/ticket_formulaire_e2e.py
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
from suggestions_e2e import RESULTS, _base, callbacks, check  # noqa: E402
from ticket_category_pick_e2e import _selects  # noqa: E402

QUESTIONS = [{"label": "Pseudo Roblox", "placeholder": "Builderman", "style": "court", "required": True},
             {"label": "Caution proposée", "style": "court", "required": True},
             {"label": "Paiement proposé", "style": "long", "required": False}]


async def main() -> int:
    from aiohttp.test_utils import make_mocked_request

    from cogs import setup_v2_core as core
    from web import dashboard, dashboard_v62_dense

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    await core.set_module_enabled(bot, h.GID, "tickets", True, actor_id=h.ADMIN_ID)
    tickets = bot.get_cog("Tickets")
    panel_id = await tickets.create_panel(h.GID, "Support")
    achat, aide = [await tickets.add_type(h.GID, panel_id, nom) for nom in ("Achat", "Aide")]
    await bot.db.execute("UPDATE ticket_panels_v2 SET channel_id = ?, enabled = 1 WHERE id = ?", (h.CID, panel_id))

    async def manageable(request, guild_id):
        return {"user": {"id": str(h.ADMIN_ID)}}, guild, None

    dashboard._manageable_guild = manageable
    dashboard._require_csrf = lambda request, session: None
    app = {"bot": bot, "dashboard_module": dashboard}

    async def enregistrer(**valeurs) -> tuple[int, dict]:
        requete = make_mocked_request("POST", f"/api/guilds/{h.GID}/v62", match_info={"guild_id": str(h.GID)},
                                      # deux administrateurs : le limiteur est propre à chaque session
                                      app={**app, "write_limits": {}}, headers={"Content-Type": "application/json"})

        async def lire():
            return {"action": "ticket_form_save", **valeurs}
        requete.json = lire
        reponse = await dashboard_v62_dense.handle_v62_post(requete)
        return reponse.status, json.loads(reponse.body)

    async def labels(type_id):
        return [r["label"] for r in await bot.db.fetchall(
            "SELECT label FROM ticket_form_questions WHERE ticket_type_id = ? ORDER BY position", (type_id,))]

    async def compte(table):
        return (await bot.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}"))["n"]

    status, _ = await enregistrer(type_id=achat, enabled=True, questions=QUESTIONS * 2)
    check(status == 400 and await labels(achat) == [], "plus de 5 questions : refusé, rien n'est écrit")
    status, _ = await enregistrer(type_id=achat, enabled=True, questions=[])
    check(status == 400, "formulaire activé sans question : refusé")
    status, _ = await enregistrer(type_id=achat, enabled=True, title="Votre offre", questions=QUESTIONS[::-1])
    status, _ = await enregistrer(type_id=achat, enabled=True, title="Votre offre", questions=QUESTIONS)
    check(await labels(achat) == [q["label"] for q in QUESTIONS] and await labels(aide) == [],
          "réordonner remplace la liste, l'autre type ne bouge pas", str(await labels(achat)))

    async def menu():
        depuis = len(h.CALLS)
        await asyncio.wait_for(h.run_prefix(bot, guild, "+ticket", author_id=h.TARGET_ID, author_roles=(h.MEMBER_ROLE_ID,)), 20)
        await h.settle(idle=0.3, maximum=3)
        return _selects(h.CALLS[depuis:])[0]

    async def choisir(nom):
        choix = await menu()
        valeur = next(o["value"] for o in choix["options"] if nom in o["label"])
        depuis = len(h.CALLS)
        data = _base(h.TARGET_ID, (h.MEMBER_ROLE_ID,), kind=3,
                     data={"custom_id": choix["custom_id"], "component_type": 3, "values": [valeur]},
                     message=h.message_payload(h.STATE["msg_seq"], h.CID, ""))
        bot._connection._view_store.dispatch_view(3, choix["custom_id"], discord.Interaction(data=data, state=bot._connection))
        await h.settle(idle=0.6, maximum=8)
        return depuis

    depuis = await choisir("Achat")
    modals = [c["data"] for c in callbacks(depuis) if c.get("type") == 9]
    check(len(modals) == 1, "le membre reçoit le formulaire", str(callbacks(depuis))[:300])
    champs = [c for rang in modals[0]["components"] for c in rang.get("components", [])]
    check(modals[0]["title"] == "Votre offre" and [c["label"] for c in champs] == [q["label"] for q in QUESTIONS]
          and [c["required"] for c in champs] == [True, True, False], "titre, ordre et champs obligatoires respectés",
          json.dumps(modals[0], ensure_ascii=False)[:400])
    salons = [p for m, p, _ in h.CALLS[depuis:] if m == "POST" and p.endswith("/channels")]
    check(not salons and await compte("tickets") == 0, "formulaire fermé sans envoi : aucun salon, aucun ticket")

    reponses = ["Kam_77", "500 Robux", "PayPal " + "x" * 700]
    depuis = len(h.CALLS)
    envoi = _base(h.TARGET_ID, (h.MEMBER_ROLE_ID,), kind=5, data={"custom_id": modals[0]["custom_id"], "components": [
        {"type": 1, "components": [{"type": 4, "custom_id": c["custom_id"], "value": r}]} for c, r in zip(champs, reponses)]})
    bot._connection._view_store.dispatch_modal(modals[0]["custom_id"], discord.Interaction(data=envoi, state=bot._connection),
                                               envoi["data"]["components"], {})
    await h.settle(idle=0.8, maximum=10)
    texte = json.dumps([js for _, p, js in h.CALLS[depuis:] if p.endswith("/messages")], ensure_ascii=False)
    check(await compte("tickets") == 1, "le formulaire envoyé crée un seul ticket")
    check(all(q["label"] in texte for q in QUESTIONS) and "500 Robux" in texte and "x" * 700 in texte,
          "les réponses sont affichées en entier dans le ticket", texte[:500])

    from services import ticket_panels_v3
    await enregistrer(type_id=aide, enabled=True, questions=[{"label": f"Q{i}" + "w" * 43, "style": "long", "max_length": 4000} for i in range(5)])
    maxima = [r["max_length"] for r in await bot.db.fetchall("SELECT max_length FROM ticket_form_questions WHERE ticket_type_id = ?", (aide,))]
    carte = ticket_panels_v3.opening_card(ticket_number=1, ticket_type="Aide", opener=guild.me, description="d" * 300,
                                          answers=[(f"Q{i}" + "w" * 43, "y" * n) for i, n in enumerate(maxima)])
    rendu = [e.content for e in carte.walk_children() if isinstance(e, discord.ui.TextDisplay)]
    check(sum(t.count("y" * maxima[0]) for t in rendu) == 5 and sum(map(len, rendu)) <= 4000,
          "5 réponses au maximum : aucune coupée, limite Discord respectée", f"{maxima} {sum(map(len, rendu))}")

    for signe in ("*", "@", "`"):
        carte = ticket_panels_v3.opening_card(ticket_number=1, ticket_type="Aide", opener=guild.me, description="d" * 300,
                                              answers=[(f"Q{i}" + "_" * 43, f"début{i}" + signe * (n - 9) + f"fin{i}")
                                                       for i, n in enumerate(maxima)])
        rendu = "".join(e.content for e in carte.walk_children() if isinstance(e, discord.ui.TextDisplay))
        check(all(f"début{i}" in rendu and f"fin{i}" in rendu for i in range(5)) and len(rendu) <= 4000,
              f"5 réponses pleines de « {signe} » restent toutes visibles", str(len(rendu)))

    executer = bot.db.execute

    async def lent(*args):
        await asyncio.sleep(0.005)
        return await executer(*args)
    bot.db.execute = lent
    listes = [[{"label": f"{admin}{i}"} for i in range(5)] for admin in "AB"]
    await asyncio.gather(*(enregistrer(type_id=aide, enabled=True, questions=liste) for liste in listes))
    bot.db.execute = executer
    check(await labels(aide) in [[q["label"] for q in liste] for liste in listes],
          "deux enregistrements simultanés : une seule liste reste", str(await labels(aide)))

    # 24/12/2026 : « Appliquer à tous les types » aussi pour le rôle, les logs, le message et la mention.
    async def types():
        return {r["id"]: dict(r) for r in await bot.db.fetchall("SELECT * FROM ticket_types WHERE guild_id=?", (h.GID,))}

    autre_panneau = await tickets.create_panel(h.GID, "Autre")
    ailleurs = await tickets.add_type(h.GID, autre_panneau, "Ailleurs")
    avant = await types()
    reglage = {"action": "ticket_type_save", "type_id": achat, "panel_id": panel_id, "name": "Achat", "emoji": "💰",
               "staff_role_id": str(h.MEMBER_ROLE_ID), "log_channel_id": str(h.LOGCID), "open_message": "Bonjour",
               "mention_staff": False, "use_form": bool(avant[achat]["use_form"]), "button_style": "vert"}
    await enregistrer(**reglage)
    check((await types())[aide] == avant[aide], "Enregistrer ne touche que le type modifié")
    await enregistrer(**reglage, apply_all=True)
    apres = await types()
    partages = ("staff_role_id", "log_channel_id", "open_message", "mention_staff")
    check(all(apres[aide][c] == apres[achat][c] for c in partages) and apres[aide]["open_message"] == "Bonjour",
          "Appliquer à tous : rôle, logs, message et mention copiés")
    check({k: v for k, v in apres[aide].items() if k not in partages} == {k: v for k, v in avant[aide].items() if k not in partages}
          and apres[ailleurs] == avant[ailleurs],
          "le nom, l'emoji, la couleur et les types d'un autre panneau ne changent pas")
    for cible in (achat, aide):  # la suite ouvre de vrais tickets avec les réglages d'origine
        await bot.db.execute("UPDATE ticket_types SET staff_role_id=?, log_channel_id=?, open_message=?, mention_staff=? WHERE id=?",
                             (*(avant[cible][c] for c in partages), cible))

    # Avec deux panneaux, « +ticket » demande d'abord lequel ouvrir : la suite n'en veut qu'un.
    await bot.db.execute("DELETE FROM ticket_panels_v2 WHERE id = ?", (autre_panneau,))

    await enregistrer(type_id=achat, apply_all=True, enabled=True, title="Votre offre", questions=QUESTIONS[:2])
    check(await labels(achat) == await labels(aide) == ["Pseudo Roblox", "Caution proposée"], "« Appliquer à tous les types »")
    await enregistrer(type_id=aide, enabled=False, questions=QUESTIONS[:2])
    depuis = await choisir("Aide")
    check(not [c for c in callbacks(depuis) if c.get("type") == 9] and await compte("tickets") == 2,
          "formulaire désactivé : le ticket s'ouvre directement")
    check(len(await labels(aide)) == 2, "les questions restent enregistrées")

    rates = [r for r in RESULTS if not r[0]]
    print(f"\n{len(RESULTS) - len(rates)}/{len(RESULTS)} étapes réussies.")
    sys.stdout.flush()
    os._exit(1 if rates else 0)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BaseException:
        import traceback

        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)

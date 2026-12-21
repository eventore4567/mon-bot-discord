#!/usr/bin/env python3
"""AutoMod sur le bot booté : la carte d'incident rappelle les incidents passés du
membre (rang, types) et ce que le staff sait de lui.

    python3 tools/automod_memory_e2e.py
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

LINK = "regarde ça https://exemple-douteux.example/offre"
INVITE = "rejoins discord.gg/abcdefg"
MOD = dict(author_id=h.MOD_ID, author_roles=(h.MOD_ROLE_ID,))
ADMIN = dict(author_id=h.ADMIN_ID, author_roles=(h.ADMIN_ROLE_ID,))


async def main() -> int:
    bot = await h.boot(quiet=True)
    # load_extension crée un NOUVEL objet module : régler celui que le bot utilise.
    sys.modules["cogs.automod"].INCIDENT_LOG_DELAY_SECONDS = 0.1
    bot.get_cog("Moderation").SANCTION_DUPLICATE_TTL = 0
    guild = await h.setup_world(bot)
    automod = bot.get_cog("Automod")
    db = bot.db
    await db.execute("INSERT INTO automod_settings (guild_id) VALUES (?) ON CONFLICT(guild_id) DO NOTHING", (h.GID,))
    await db.execute("UPDATE automod_settings SET antilink=1, antiinvite=1 WHERE guild_id=?", (h.GID,))

    async def post(content: str, author_id: int) -> str:
        automod.automod_cache.clear()
        automod.incidents.clear()  # un nouvel incident, pas la suite du précédent
        message = h.build_message(bot, guild, content, author_id=author_id, author_name="cible",
                                  author_roles=(h.MEMBER_ROLE_ID,))
        since = len(h.CALLS)
        bot.dispatch("message", message)
        await h.settle(idle=0.8, maximum=6)
        return h.visible_text([c for c in h.CALLS[since:] if c[1] == f"/channels/{h.LOGCID}/messages"])

    shown = await post(LINK, h.TARGET_ID)
    # 14/12/2026 (refonte en fiche) : « **Récidive :** » au lieu de « **Récidive** · ».
    check("**Récidive :** 1er incident AutoMod en 30 j" in shown, "premier incident : « 1er incident AutoMod en 30 j »",
          shown[-260:])
    # 20/12/2026 (« trop de trucs inutiles ») : l'ancienneté n'est plus sur la carte.
    check("sur le serveur depuis" not in shown, "la récidive tient sur une ligne", shown[-260:])

    # La carte telle que la voit le staff (format complet du 29/10/2026) : statut,
    # protection, règle, contenu neutralisé (lien non cliquable), action réelle.
    check("regarde ça hxxps://exemple-douteux[.]example/offre" in shown
          and "https://exemple-douteux.example" not in shown,
          "le message supprimé figure sur la carte, lien neutralisé", shown[-400:])
    # 22/11/2026 : la carte s'ouvre sur ce qui a été fait, en titre, et le statut
    # passe en sous-titre ; chaque ligne porte son émoji (« 🛡️ **Protection** · … »).
    # 14/12/2026 (refonte en fiche, « trop de trucs ») : le titre dit ce qui a été bloqué ;
    # « Action réussie », « Protection » et « Date » (redits par le titre, le liseré et
    # le pied de carte) disparaissent. Restent la sanction réelle, la règle et les infractions.
    check("### 🔗 Lien bloqué" in shown and "**Sanction :** Message supprimé" in shown
          and "**Motif :** " in shown and "**Règle :**" not in shown and "Infractions" not in shown
          and "Protection" not in shown and "-# SentriX · AutoMod · " in shown,
          "titre, sanction réelle et motif affichés, sans redites", shown[-500:])

    shown = await post(INVITE, h.TARGET_ID)
    check("2e incident AutoMod en 30 j (1 invitation, 1 lien)" in shown,
          "deuxième incident : le rang et les types sont rappelés", shown[-260:])

    since = len(h.CALLS)
    await asyncio.wait_for(h.run_prefix(bot, guild, f"+warn <@{h.TARGET_ID}> liens répétés", **MOD), 15)
    await h.settle(idle=0.4, maximum=3)
    shown = await post(LINK, h.TARGET_ID)
    check("3e incident AutoMod en 30 j (2 liens, 1 invitation)" in shown and "1 sanction en 30 j" in shown,
          "après un avertissement du staff : l'incident suivant le rappelle", shown[-260:])

    since = len(h.CALLS)
    shown = await post(LINK, h.SECOND_ID)
    check("1er incident AutoMod en 30 j" in shown, "les incidents d'un autre membre ne sont pas mélangés", shown[-260:])

    # Les suites sous la carte : la référence de l'incident et les gestes du staff.
    ids = [b.get("custom_id", "") for m, p_, js in h.CALLS[since:]
           if m == "POST" and p_ == f"/channels/{h.LOGCID}/messages"
           for b in _buttons({"components": (js or {}).get("components", [])})]
    warn = next((i for i in ids if i.startswith(f"sx:suite:automod:warn:{h.SECOND_ID}:SX-")), "")
    ref = warn.rsplit(":", 1)[-1] if warn else "?"
    check(warn and not any(":history:" in i for i in ids) and any(":timeout:" in i for i in ids),
          "la carte AutoMod propose Avertir et Exclure 10 min (sans Historique)", str(ids))
    # La référence de l'incident reste dans les boutons (custom_id) et la trace,
    # plus dans le texte (PR #503).
    check(ref.startswith("SX-") and f"Réf. {ref}" not in shown,
          "l'incident AutoMod a sa référence interne, non affichée", shown[-120:])

    async def warns() -> list:
        return [dict(r) for r in await db.fetchall(
            "SELECT moderator_id, reason FROM sanctions WHERE guild_id = ? AND user_id = ? AND action = 'warn'",
            (h.GID, h.SECOND_ID))]

    clicked = await click(bot, warn, h.next_id(), "membre")
    await h.settle(idle=0.4, maximum=3)
    check(not await warns() and "accès" in h.visible_text(h.CALLS[clicked:]).lower(),
          "un simple membre qui clique « Avertir » est refusé, aucun avertissement", h.visible_text(h.CALLS[clicked:])[:160])
    clicked = await click(bot, warn, h.next_id(), "moderateur")
    await h.settle(idle=0.6, maximum=4)
    rows = await warns()
    check(len(rows) == 1 and rows[0]["moderator_id"] == h.MOD_ID and ref in str(rows[0]["reason"]),
          "le modérateur qui clique avertit le membre, la raison cite l'incident", str(rows))
    trace = await db.fetchone("SELECT ref, command, transport, actor_id, detail FROM sentrix_traces "
                              "ORDER BY created_at DESC, rowid DESC LIMIT 1")
    check(trace is not None and trace["command"] == "warn" and trace["transport"] == "bouton"
          and trace["actor_id"] == h.MOD_ID and trace["detail"] == f"suite de {ref}",
          "l'avertissement par bouton a sa propre trace, qui note l'incident d'origine",
          str(dict(trace) if trace else None))

    since = len(h.CALLS)
    # +trace demande « Voir les logs du serveur » : l'administrateur, pas le modérateur.
    await asyncio.wait_for(h.run_prefix(bot, guild, f"+trace {ref}", **ADMIN), 15)
    await h.settle(idle=0.4, maximum=3)
    shown = h.visible_text(h.CALLS[since:])
    check("AutoMod (action automatique de SentriX)" in shown and "antilink" in shown,
          "+trace retrouve l'incident AutoMod par sa référence", shown[:300])
    check("Suites données" in shown and "`warn` (bouton)" in shown and f"<@{h.MOD_ID}>" in shown
          and str(trace["ref"]) in shown, "+trace de l'incident montre la suite donnée par le modérateur", shown[-300:])

    since = len(h.CALLS)
    await asyncio.wait_for(h.run_prefix(bot, guild, f"+trace {trace['ref']}", **ADMIN), 15)
    await h.settle(idle=0.4, maximum=3)
    shown = h.visible_text(h.CALLS[since:])
    check("Suite de" in shown and ref in shown and "Détail" not in shown,
          "+trace de l'avertissement remonte à l'incident d'origine", shown[-300:])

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

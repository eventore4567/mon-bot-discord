#!/usr/bin/env python3
"""/setup → Sécurité → « Salon piège » : écrire dans le salon = softban (30/11/2026).

Jayden : « faut un truc comme ça pour SentriX, le truc qui ban quand tu mets un
message » (capture : « DO NOT SEND MESSAGES IN THIS CHANNEL … Kicks: 20 »).

    python3 tools/salon_piege_public_e2e.py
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
from suggestions_e2e import RESULTS, check  # noqa: E402

MEMBRE = 100000000000000601


async def main() -> int:
    from cogs import setup_experience_v74 as v74

    bot = await h.boot(quiet=True)
    guild = await h.setup_world(bot)
    state = bot._connection
    cog = bot.get_cog("SalonPiege")

    # Activation depuis /setup → Sécurité : le bouton « Salon piège ».
    view = v74.SentriXSetupV74(bot, guild, h.ADMIN_ID)
    await view.prepare()
    view.page = "section:securite"
    view.clear_items()
    await view._build_page(view.page)
    bouton = next((b for b in view.walk_children() if isinstance(b, discord.ui.Button) and b.label == "Salon piège"), None)
    check(bouton is not None and bouton.style == discord.ButtonStyle.secondary, "/setup : bouton « Salon piège » gris tant qu'inactif")
    debut = len(h.CALLS)
    # Revue Codex #745 : deux clics simultanés ne créent qu'un salon.
    erreurs = await asyncio.gather(cog.installer_piege_public(guild), cog.installer_piege_public(guild))
    creations = [js for m, p, js in h.CALLS[debut:] if m == "POST" and p.endswith("/channels")]
    check(erreurs == [None, None] and len(creations) == 1, "deux clics simultanés : un seul salon créé", str(len(creations)))
    tous = next((o for o in creations[0].get("permission_overwrites", []) if str(o.get("id")) == str(h.GID)), {})
    check(int(tous.get("allow", 0)) & (1 << 16), "tout le monde voit l'historique (la carte d'avertissement)", str(tous))
    conf = await cog.piege_public(guild.id)
    salon_id = int(conf["channel_id"])
    # La harness ne connaît pas le salon créé : on l'ajoute au cache, comme Discord le ferait.
    data = {"id": str(salon_id), "type": 0, "name": "ne-pas-ecrire", "position": 0,
            "permission_overwrites": [], "nsfw": False, "parent_id": None, "guild_id": str(h.GID)}
    guild._add_channel(discord.TextChannel(state=state, guild=guild, data=data))

    carte = json.dumps([js for m, p, js in h.CALLS[debut:] if m == "POST" and p == f"/channels/{salon_id}/messages"], ensure_ascii=False)
    check("N'ÉCRIVEZ PAS DANS CE SALON" in carte and "softban" in carte, "la carte d'avertissement est postée", carte[:200])
    view.clear_items()
    await view._build_page(view.page)
    bouton = next(b for b in view.walk_children() if isinstance(b, discord.ui.Button) and b.label == "Salon piège")
    check(bouton.style == discord.ButtonStyle.success, "/setup : le bouton passe au vert une fois actif")

    async def poster(uid: int, roles: tuple, *, recent: bool = True) -> list:
        fiche = h.member_payload(uid, f"c{uid % 1000}", list(roles))
        if recent:  # arrivé à l'instant, comme un bot de spam
            fiche["joined_at"] = discord.utils.utcnow().isoformat()
        guild._add_member(discord.Member(data=fiche, guild=guild, state=state))
        payload = h.message_payload(h.next_id(), salon_id, "salut", uid, f"c{uid % 1000}")
        payload["member"] = fiche
        msg = discord.Message(state=state, channel=guild.get_channel(salon_id), data=payload)
        since = len(h.CALLS)
        bot.dispatch("message", msg)
        await h.settle(idle=0.5, maximum=4)
        return h.CALLS[since:]

    # discord.py envoie delete_message_seconds en paramètre d'URL : on lit l'argument.
    purges: list = []
    ban_original = discord.Guild.ban

    async def ban_espion(self, user, **kwargs):
        purges.append(kwargs.get("delete_message_seconds"))
        return await ban_original(self, user, **kwargs)

    discord.Guild.ban = ban_espion
    actes = await poster(MEMBRE, (h.MEMBER_ROLE_ID,))
    discord.Guild.ban = ban_original
    bans = [(m, p, js) for m, p, js in actes if p.endswith(f"/bans/{MEMBRE}")]
    check(any(m == "DELETE" and "/messages/" in p for m, p, _ in actes), "le message est supprimé")
    check(any(m == "PUT" for m, _p, _js in bans) and purges == [0],
          "softban sans purge automatique (preuves gardées)", f"{bans} purge={purges}")
    check(any(m == "DELETE" for m, _p, _js in bans), "puis débanni aussitôt (softban, pas ban)", str(bans))
    check(int((await cog.piege_public(guild.id))["compteur"]) == 1, "le compteur passe à 1")
    edits = json.dumps([js for m, p, js in actes if m == "PATCH" and f"/channels/{salon_id}/messages/" in p], ensure_ascii=False)
    check("Comptes attrapés" in edits and '"1"' in edits, "la carte affiche le compteur à jour", edits[:200])

    # Revue : un déban qui échoue ne doit pas être annoncé « softban impossible ».
    deban_original = discord.Guild.unban

    async def deban_en_panne(self, *a, **k):
        raise discord.HTTPException(type("R", (), {"status": 500, "reason": "x"})(), "panne")

    discord.Guild.unban = deban_en_panne
    actes = await poster(100000000000000602, (h.MEMBER_ROLE_ID,))
    discord.Guild.unban = deban_original
    logs = json.dumps([js for m, p, js in actes if m == "POST" and "/messages" in p], ensure_ascii=False)
    check("déban a échoué" in logs and "softban impossible" not in logs,
          "déban en échec : le log dit de débannir à la main", logs[-300:])

    actes = await poster(h.ADMIN_ID, (h.ADMIN_ROLE_ID,) if hasattr(h, "ADMIN_ROLE_ID") else ())
    check(not any("/bans/" in p for _m, p, _js in actes), "un admin qui écrit n'est pas sanctionné")

    # Revue Codex #745 : le propriétaire de SentriX n'est jamais sanctionné ni compté.
    proprio_original = bot.is_owner

    async def est_proprio(user):
        return user.id == 100000000000000604

    # Comme guild_ban_protected (owner_sanction_immunity) : le ban du propriétaire
    # ne fait rien, sans erreur — l'ancien code comptait alors une sanction fictive.
    ban_reel = discord.Guild.ban

    async def ban_immunise(self, user, **kwargs):
        if user.id == 100000000000000604:
            return None
        return await ban_reel(self, user, **kwargs)

    bot.is_owner = est_proprio
    discord.Guild.ban = ban_immunise
    avant = int((await cog.piege_public(guild.id))["compteur"])
    actes = await poster(100000000000000604, (h.MEMBER_ROLE_ID,))
    bot.is_owner = proprio_original
    discord.Guild.ban = ban_reel
    check(not any("/bans/" in p for _m, p, _js in actes) and int((await cog.piege_public(guild.id))["compteur"]) == avant,
          "propriétaire de SentriX : ni sanction ni compteur")

    # Revue : salon supprimé à la main → plus « actif », et on peut le recréer.
    guild._remove_channel(guild.get_channel(salon_id))
    check(not await cog.est_actif(guild), "salon supprimé à la main : le piège n'est plus affiché actif")
    debut = len(h.CALLS)
    await cog.installer_piege_public(guild)
    check(any(m == "POST" and p.endswith("/channels") for m, p, _ in h.CALLS[debut:]), "réactivation : un nouveau salon est créé")

    await cog.retirer_piege_public(guild)
    check(await cog.piege_public(guild.id) is None, "désactivation : le salon piège est retiré")

    # Revue Codex #745 : carte impossible à poster → le salon créé est supprimé.
    envoi_original = discord.TextChannel.send

    async def envoi_refuse(self, *a, **k):
        raise discord.Forbidden(type("R", (), {"status": 403, "reason": "x"})(), "Missing Permissions")

    discord.TextChannel.send = envoi_refuse
    debut = len(h.CALLS)
    erreur = await cog.installer_piege_public(guild)
    discord.TextChannel.send = envoi_original
    cree = next((js for m, p, js in h.CALLS[debut:] if m == "POST" and p.endswith("/channels")), None)
    supprime = cree is not None and any(m == "DELETE" and p == f"/channels/{cree.get('id', '')}" for m, p, _ in h.CALLS[debut:])
    check(erreur and await cog.piege_public(guild.id) is None and (supprime or any(m == "DELETE" and "/channels/" in p and "/messages" not in p for m, p, _ in h.CALLS[debut:])),
          "carte impossible à poster : salon supprimé, rien d'enregistré", str(erreur))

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

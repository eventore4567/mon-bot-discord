"""Fiche /stats du 25/12/2026 : activité par jour, vocal conservé, salons privés tus."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
import pytest
import pytest_asyncio

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs.levels import Levels
from database.db import Database

G, U, AUTRE = 10, 20, 21
MIDI = datetime(2026, 12, 25, 11, 0, tzinfo=timezone.utc).timestamp()  # midi à Paris
JOUR = 86400


class Horloge:
    def __init__(self):
        self.t = MIDI

    def time(self):
        return self.t


class Salon(NS):
    __hash__ = object.__hash__

    def permissions_for(self, cible):
        regle = self.overwrites.get(cible)
        if regle is not None and regle.view_channel is not None:
            return NS(view_channel=regle.view_channel)
        return NS(view_channel=self.public)


def membre(uid=U):
    return NS(id=uid, bot=False, mention=f"<@{uid}>", display_name="Léa",
              display_avatar=NS(url="https://cdn.discordapp.com/a.png"),
              created_at=datetime(2020, 1, 2, tzinfo=timezone.utc),
              joined_at=datetime(2024, 3, 4, tzinfo=timezone.utc))


@pytest_asyncio.fixture
async def monde(tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.connect()
    horloge = Horloge()
    guild = NS(id=G, afk_channel=None, voice_channels=[], stage_channels=[], roles=[], default_role=discord.Object(G))
    guild.roles.append(guild.default_role)

    def salon(sid, public=True):
        regles = {} if public else {guild.default_role: NS(view_channel=False)}
        return Salon(id=sid, guild=guild, members=[], overwrites=regles, public=public, mention=f"<#{sid}>")

    general, prive, vocal, vocal2 = salon(1), salon(2, public=False), salon(3), salon(4)
    guild.voice_channels += [vocal, vocal2]
    guild.get_channel = {s.id: s for s in (general, prive, vocal, vocal2)}.get
    guild.get_role = lambda _id: None
    bot = NS(db=db, guilds=[guild], is_ready=lambda: False)
    cog = Levels(bot)
    cog._niveaux_actifs = AsyncMock(return_value=False)
    cog._economie_active = AsyncMock(return_value=False)
    try:
        with patch("services.activite_membres.time", horloge):
            yield NS(db=db, bot=bot, cog=cog, guild=guild, horloge=horloge, general=general,
                     prive=prive, vocal=vocal, vocal2=vocal2, m=membre())
            await cog.cog_unload()
    finally:
        await db.close()


async def vocal(w, avant, apres, m=None):
    m = m or w.m
    m.guild = w.guild
    if avant is not None:
        avant.members.remove(m)
    if apres is not None:
        apres.members.append(m)
    await w.cog.on_voice_state_update(m, NS(channel=avant), NS(channel=apres))


async def ecrire(w):
    await w.cog._activite()._jours.vider()
    await w.cog._activite()._totaux.vider()


async def total_vocal(w, uid=U):
    row = await w.db.fetchone("SELECT seconds FROM voice_totals WHERE guild_id=? AND user_id=?", (G, uid))
    return row["seconds"] if row else 0


async def message(w, salon, uid=U):
    await w.cog.on_message(NS(id=1, guild=w.guild, author=NS(id=uid, bot=False), channel=salon))


@pytest.mark.asyncio
async def test_un_redemarrage_ne_perd_plus_le_vocal(monde):
    w = monde
    await vocal(w, None, w.vocal)
    w.horloge.t += 3600
    await w.cog.cog_unload()  # déploiement
    assert await total_vocal(w) == 3600

    suivant = Levels(w.bot)
    await suivant.cog_load()
    w.horloge.t += 120  # coupure : durée inconnue, non comptée
    await suivant.on_ready()
    w.horloge.t += 600
    w.vocal.members.clear()
    await suivant.on_voice_state_update(w.m, NS(channel=w.vocal), NS(channel=None))
    await suivant.cog_unload()
    assert await total_vocal(w) == 4200


@pytest.mark.asyncio
async def test_periodes_de_1_7_et_14_jours(monde):
    w = monde
    w.horloge.t = MIDI - 10 * JOUR
    await message(w, w.general)
    w.horloge.t = MIDI - 3 * JOUR
    await message(w, w.general)
    await message(w, w.prive)
    w.horloge.t = MIDI
    await message(w, w.general)
    await ecrire(w)
    fiche = await w.cog._activite().fiche(G, U, 7)
    assert {p: v[0] for p, v in fiche["totaux"].items()} == {1: 1, 7: 3, 14: 4}
    assert fiche["salons"] == {1: [2, 0], 2: [1, 0]}
    assert len(fiche["jours"]) == 14


@pytest.mark.asyncio
async def test_actualiser_montre_ce_qui_n_est_pas_encore_ecrit(monde):
    w = monde
    await message(w, w.general)
    await vocal(w, None, w.vocal)
    w.horloge.t += 90
    fiche = await w.cog._activite().fiche(G, U, 1)
    assert fiche["totaux"][1] == [1, 90]


@pytest.mark.asyncio
async def test_une_nuit_en_vocal_compte_sur_deux_jours(monde):
    w = monde
    w.horloge.t = MIDI + 11 * 3600  # 23 h à Paris
    await vocal(w, None, w.vocal)
    w.horloge.t += 3 * 3600
    await vocal(w, w.vocal, None)
    fiche = await w.cog._activite().fiche(G, U, 1)
    assert fiche["totaux"][1][1] == 2 * 3600
    assert fiche["totaux"][7][1] == 3 * 3600


@pytest.mark.asyncio
async def test_changer_de_salon_partage_le_temps(monde):
    w = monde
    await vocal(w, None, w.vocal)
    w.horloge.t += 100
    await vocal(w, w.vocal, w.vocal2)
    w.horloge.t += 50
    await vocal(w, w.vocal2, None)
    fiche = await w.cog._activite().fiche(G, U, 1)
    assert fiche["salons"] == {3: [0, 100], 4: [0, 50]}
    await ecrire(w)
    assert await total_vocal(w) == 150


@pytest.mark.asyncio
async def test_seul_en_vocal_non_compte_si_le_serveur_l_a_choisi(monde):
    w = monde
    await w.db.set_stats_settings(G, {"voice_ignore_solo": True})
    autre = membre(AUTRE)
    await vocal(w, None, w.vocal)
    w.horloge.t += 100
    await vocal(w, None, w.vocal, autre)
    w.horloge.t += 60
    await vocal(w, w.vocal, None, autre)
    w.horloge.t += 100
    await vocal(w, w.vocal, None)
    await ecrire(w)
    assert (await total_vocal(w), await total_vocal(w, AUTRE)) == (60, 60)


@pytest.mark.asyncio
async def test_classement_de_la_periode(monde):
    w = monde
    await message(w, w.general)
    for _ in range(3):
        await message(w, w.general, AUTRE)
    await ecrire(w)
    fiche = await w.cog._activite().fiche(G, U, 1)
    assert fiche["rang_messages"] == 2
    assert fiche["rang_vocal"] is None


@pytest.mark.asyncio
async def test_classement_compte_ce_qui_attend_chez_les_autres(monde):
    w = monde
    await message(w, w.general)
    for _ in range(3):
        await message(w, w.general, AUTRE)
    await vocal(w, None, w.vocal, membre(AUTRE))
    w.horloge.t += 60
    await vocal(w, None, w.vocal)
    w.horloge.t += 60
    fiche = await w.cog._activite().fiche(G, U, 1)  # rien n'est encore en base
    assert (fiche["rang_messages"], fiche["rang_vocal"]) == (2, 2)


@pytest.mark.asyncio
async def test_serveur_quitte_le_vocal_s_arrete(monde):
    w = monde
    journal = w.cog._activite()
    await vocal(w, None, w.vocal)
    w.horloge.t += 100
    journal.solder_tout()
    w.bot.guilds.clear()
    journal.solder_tout()
    w.horloge.t += 5000
    journal.solder_tout()
    await ecrire(w)
    assert await total_vocal(w) == 100


def textes(panneau):
    return "\n".join(i.content for i in panneau.walk_children() if isinstance(i, discord.ui.TextDisplay))


@pytest.mark.asyncio
async def test_la_fiche_ne_nomme_pas_un_salon_prive(monde):
    w = monde
    await message(w, w.general)
    await message(w, w.prive)
    public = textes(await w.cog.build_activity_panneau(w.guild, w.m, w.general, 7))
    assert "<#1>" in public and "<#2>" not in public
    assert "**2**" in public or "2" in public
    assert "<#2>" in textes(await w.cog.build_activity_panneau(w.guild, w.m, w.prive, 7))


@pytest.mark.asyncio
async def test_la_fiche_porte_les_dates_et_le_graphique(monde):
    w = monde
    await message(w, w.general)
    await ecrire(w)
    panneau = await w.cog.build_activity_panneau(w.guild, w.m, w.general, 7)
    corps = textes(panneau)
    assert "<t:1577923200:D>" in corps and "<t:1709510400:D>" in corps
    assert "suivi depuis le" in corps
    [fichier] = panneau.fichiers()
    assert fichier.filename == "activite.png" and fichier.fp.read(4) == b"\x89PNG"


@pytest.mark.asyncio
async def test_boutons_periode_et_actualiser(monde):
    from cogs.levels import StatsView

    w = monde
    vue = StatsView(w.cog, w.guild, w.m, U, levels_enabled=False, economy_enabled=False, salon=w.general)
    boutons = {c.custom_id: c for c in vue.children}
    interaction = NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock())
    for cid, periode in (("statsper:14", 14), ("statsper:refresh", 14), ("statsper:1", 1)):
        await boutons[cid].callback(interaction)
        assert vue.periode == periode and vue.page == "activite"
        assert boutons[f"statsper:{periode}"].disabled
        panneau = interaction.edit_original_response.await_args.kwargs["view"]
        rangees = [[b.custom_id for b in r.children] for r in panneau.walk_children() if isinstance(r, discord.ui.ActionRow)]
        [image] = interaction.edit_original_response.await_args.kwargs["attachments"]
        assert image.filename == "activite.png"
        assert rangees == [["statsnav:activite", "statsnav:stats", "statsnav:rank"],
                           ["statsper:1", "statsper:7", "statsper:14", "statsper:refresh"]]


@pytest.mark.asyncio
async def test_effacement_pendant_une_ecriture(monde):
    """L'écriture déjà partie doit finir AVANT le DELETE, pas après."""
    w = monde
    journal = w.cog._activite()
    journal.message(G, w.general, U)
    ecrire_jour, partie = journal._jours._ecrire, asyncio.Event()

    async def lente(cle, n):
        partie.set()
        await asyncio.sleep(0.05)
        await ecrire_jour(cle, n)

    journal._jours._ecrire = lente
    tache = asyncio.create_task(journal._jours.vider())
    await partie.wait()
    await journal.oublier(G, U)
    await w.db.execute("DELETE FROM member_activity_daily WHERE guild_id=? AND user_id=?", (G, U))
    await tache
    assert await w.db.fetchall("SELECT * FROM member_activity_daily") == []


def test_salon_cache_par_cumul_de_roles():
    """Un refus sur un rôle cache le salon même si chaque rôle seul semble l'autoriser."""
    from services.activite_membres import salon_montrable

    tous, a, b = discord.Object(G), discord.Object(31), discord.Object(32)
    guild = NS(default_role=tous, roles=[tous, a, b])
    refus, accord = NS(view_channel=False), NS(view_channel=True)
    salon = Salon(id=1, guild=guild, public=True, overwrites={b: refus})
    ici = Salon(id=2, guild=guild, public=True, overwrites={b: refus, a: accord})
    assert not salon_montrable(salon, ici)  # rôles A+B : voit « ici », pas « salon »
    ici.overwrites = {b: refus}
    assert salon_montrable(salon, ici)


@pytest.mark.asyncio
async def test_effacement_et_purge(monde):
    from cogs.production_readiness_runtime import EXPORT_TABLES, PURGE_TABLES, _privacy_purge

    w = monde
    assert "member_activity_daily" in EXPORT_TABLES and "member_activity_daily" in PURGE_TABLES
    w.horloge.t = MIDI - 40 * JOUR
    await message(w, w.general, AUTRE)
    w.horloge.t = MIDI
    await message(w, w.general)
    await ecrire(w)
    await w.cog._activite().purger()
    assert [r["user_id"] for r in await w.db.fetchall("SELECT user_id FROM member_activity_daily")] == [U]
    await w.cog._compteur_messages().vider()
    await message(w, w.general)  # encore en mémoire
    w.bot.cogs = {"Levels": w.cog}
    await _privacy_purge(w.bot, G, U)
    await ecrire(w)
    await w.cog._compteur_messages().vider()
    assert [r["user_id"] for r in await w.db.fetchall("SELECT user_id FROM message_counts")] == [AUTRE]
    assert await w.db.fetchall("SELECT * FROM member_activity_daily") == []


def test_stats_est_une_commande_slash():
    from utils import slash_catalog

    chemins = {e.path: e.source for e in slash_catalog.CATALOG}
    assert chemins["stats"] == "stats"
    assert "profile view" not in chemins

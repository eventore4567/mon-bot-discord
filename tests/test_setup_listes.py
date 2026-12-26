"""26/12/2026 : listes et sauvegardes dans /setup, /logs trace par membre, rôle staff sans droits."""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")


def _clic(user_id=42, admin=True):
    return NS(
        guild=NS(id=1, owner_id=7), guild_id=1, channel=None, message=None,
        user=NS(id=user_id, guild_permissions=NS(administrator=admin)),
        response=NS(send_message=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock()),
        followup=NS(send=AsyncMock()), edit_original_response=AsyncMock(),
    )


def _regle(allowed):
    from utils import access_matrix

    return patch.object(access_matrix, "evaluate", AsyncMock(return_value=NS(allowed=allowed, message="Refusé.")))


def test_les_listes_et_sauvegardes_sont_sur_l_accueil():
    from cogs import setup_experience_v74 as v74

    lignes = {o[0]: [c for c, *_ in o[4]] for o in v74.ONGLETS}
    assert "listes" in lignes["protection"] and "backup" in lignes["outils"]


@pytest.mark.parametrize("allowed", [True, False])
def test_une_liste_respecte_les_droits_de_sa_commande(allowed):
    from cogs import setup_listes

    commande = NS(cog=None, callback=AsyncMock(), checks=[])
    clic = _clic()
    with _regle(allowed):
        asyncio.run(setup_listes.lancer(NS(get_command=lambda nom: commande), clic, "whitelist", "x"))
    assert commande.callback.await_count == int(allowed)
    assert clic.followup.send.await_count == int(not allowed)


@pytest.mark.parametrize("auteur, passe", [(42, False), (7, True)])
def test_les_sites_restent_reserves_au_proprietaire(auteur, passe):
    """Le verrou est posé sur la commande, pas dans la matrice : /setup doit l'appliquer aussi."""
    from discord.ext import commands

    from cogs import content_filter_policy, setup_listes

    recu = []

    @commands.command(name="whitelist-domain")
    async def commande(ctx, domaine):
        recu.append(domaine)

    bot = NS(get_command=lambda nom: commande if nom == "whitelist-domain" else None)
    content_filter_policy.install(bot)
    clic = _clic(auteur)
    with _regle(True):
        asyncio.run(setup_listes.lancer(bot, clic, "whitelist-domain", "evil.com"))
    assert recu == (["evil.com"] if passe else [])
    assert clic.followup.send.await_count == int(not passe)


@pytest.mark.parametrize("libelle", ["Préparer la restauration", "Supprimer la sauvegarde"])
def test_un_simple_administrateur_ne_restaure_ni_ne_supprime(libelle):
    """+server-restore est réservée au propriétaire : le panneau ne doit pas la contourner."""
    from cogs.complete_backup_setup import BackupSetupView

    cog = MagicMock()
    cog.server_restore.callback = AsyncMock()
    ligne = {"id": 3, "label": "S", "created_at": 1, "data_json": "{}"}
    bot = NS(get_cog=lambda nom: cog, db=NS(fetchall=AsyncMock(return_value=[ligne]), get_automod=AsyncMock(return_value=None)))

    async def scenario():
        vue = BackupSetupView(bot, NS(id=1, owner_id=7, name="S"), 42)
        vue.selected = 3
        await vue.build()
        bouton = next(i for i in vue.walk_children() if isinstance(i, discord.ui.Button) and i.label == libelle)
        clic = _clic()
        with _regle(False):
            await bouton.callback(clic)
        return clic

    clic = asyncio.run(scenario())
    cog.server_restore.callback.assert_not_awaited()
    clic.response.edit_message.assert_not_awaited()
    assert "propriétaire" in clic.response.send_message.await_args.args[0]


def test_l_historique_d_un_membre_reste_sur_son_serveur(tmp_path):
    from database.db import Database
    from utils import sentrix_trace as st

    async def scenario():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        try:
            for ref, guild, commande, auteur, cible in (
                ("A", 1, "warn", 5, 9), ("B", 1, "ban", 9, 5), ("C", 1, "trace", 5, 9),
                ("D", 2, "warn", 5, 9), ("E", 1, "warn", 5, 6),
            ):
                await st.record(db, st.Trace(ref=ref, guild_id=guild, command=commande, transport="slash",
                                             actor_id=auteur, channel_id=None, target_id=cible))
            return {r["ref"] for r in await st.of_member(db, 1, 9)}
        finally:
            await db.close()

    assert asyncio.run(scenario()) == {"A", "B"}


@pytest.mark.parametrize("saisie, ajoute", [("999999999999999999", True), ("mon bot", False)])
def test_un_bot_absent_s_ajoute_par_son_identifiant(saisie, ajoute):
    """L'anti-bot l'a expulsé : il n'est plus sur le serveur au moment de l'autoriser."""
    from cogs import setup_listes

    compte = NS(id=999999999999999999, bot=True)
    owner = NS(bot=NS(fetch_user=AsyncMock(return_value=compte)), interaction_check=AsyncMock(return_value=True),
               refresh=AsyncMock())

    async def scenario():
        modal = setup_listes.AjoutModal(owner, "bots")
        modal.valeur._value = saisie
        with patch.object(setup_listes, "lancer", AsyncMock()) as lancer:
            await modal.on_submit(_clic())
        return lancer

    lancer = asyncio.run(scenario())
    assert lancer.await_count == int(ajoute)
    if ajoute:
        assert lancer.await_args.args[2:] == ("antibot-allow", compte)


def test_un_site_tres_long_se_retire_en_entier():
    """Revue Codex : l'option coupée à 100 caractères retirait un autre nom que celui enregistré."""
    from cogs import setup_listes

    site = ".".join(["a" * 60] * 3) + ".com"

    async def fetchall(requete, _args):
        return [(site,)] if "whitelist_domains" in requete else []

    async def scenario():
        bot = NS(db=NS(fetchall=fetchall), get_user=lambda _i: None)
        vue = setup_listes.ListesView(bot, NS(id=1, owner_id=7, name="S", get_member=lambda _i: None), 7)
        boite = discord.ui.Container()
        await vue._liste(boite, "sites")
        menu = next(i for i in boite.walk_children() if isinstance(i, discord.ui.Select))
        assert len(menu.options[0].value) <= 100
        menu._values = [menu.options[0].value]
        vue.refresh = AsyncMock()
        with patch.object(setup_listes, "lancer", AsyncMock()) as lancer:
            await menu.callback(_clic(7))
        return lancer.await_args.args[2:]

    assert asyncio.run(scenario()) == ("unwhitelist-domain", site)


@pytest.mark.parametrize("page", ["embeds", "suggestions"])
def test_l_accueil_n_ajoute_pas_de_phrase_sous_un_reglage(page):
    """« Arrête de mettre des textes partout » : sans état réel à dire, le nom suffit."""
    from cogs import setup_experience_v74 as v74

    vue = NS(_resume_page=AsyncMock(return_value=""))
    assert asyncio.run(v74.SentriXSetupV74._etat_accueil(vue, page, False, {}, {})) == ("", False)

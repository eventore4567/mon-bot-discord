"""Rangement de l'aide du 26/12/2026 : 11 commandes masquées, deux affichages corrigés."""
from __future__ import annotations

import os
from types import SimpleNamespace as NS

import discord
import pytest
from discord.ext import commands

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

MASQUEES = (
    "antibot", "antilink", "antiraid", "antiscam", "antispam", "economy-system",
    "reset-economy", "setprefix", "emogi", "giveaway-reroll", "test-events",
)


@pytest.mark.parametrize("nom", MASQUEES)
def test_masquee_mais_toujours_utilisable(nom):
    from cogs import command_catalog_cleanup as surface
    from utils import slash_catalog

    async def rien(ctx):
        pass

    commande, visible = commands.Command(rien, name=nom), commands.Command(rien, name="ban")
    bot = commands.Bot(command_prefix="+", intents=discord.Intents.none(), help_command=None)
    bot.add_command(commande)
    bot.add_command(visible)
    surface.apply_surface(bot)
    assert commande.hidden and commande.enabled
    assert not visible.hidden
    # Masquer la source d'une entrée du catalogue retirerait aussi son « / ».
    assert nom not in {e.source for e in slash_catalog.CATALOG}


def test_le_libelle_dit_ce_que_le_garde_applique():
    from cogs.permission_setup_hardening_v65 import secure_help_requirement

    attendus = {
        "music play": "Tout le monde",
        "music playlist add": "Tout le monde",
        "role info": "Tout le monde",
        "role mass": "Administrateur",
        "sentrixpro lockdown": "Gérer le serveur",
    }
    assert {nom: secure_help_requirement(nom) for nom in attendus} == attendus


def test_role_mass_n_est_plus_annonce_public():
    from utils import access_matrix

    assert access_matrix.access_tier("role mass") == access_matrix.access_tier("massrole") != "public"


def test_l_aide_sentrixpro_ne_cite_que_l_existant():
    from cogs.sentrix_ultimate import SentriXUltimate

    @commands.group(name="sentrixpro")
    async def groupe(ctx):
        pass

    @groupe.command(name="modules", description="Lister les modules.")
    async def modules(ctx):
        pass

    lignes = SentriXUltimate._lignes_pro(NS(sentrixpro=groupe))
    assert lignes == "`+sentrixpro modules` • Lister les modules."

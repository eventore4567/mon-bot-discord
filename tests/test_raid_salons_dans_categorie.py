"""12/12/2026 : après le raid, les salons recréés restaient hors de leur catégorie.

Supprimer une catégorie sort ses salons à la racine. Supprimés juste après, leur
instantané de suppression dit « aucune catégorie ». La catégorie, elle, avait noté
ses enfants (``child_ids``) : la réconciliation doit s'en servir.
"""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import pytest  # noqa: E402

from cogs.antinuke_emergency_v55 import AntiNukeEmergencyV55  # noqa: E402

CAT_ANCIENNE, CAT_NOUVELLE = 100, 900
SALON_ANCIEN, SALON_NOUVEAU = 101, 901
SURVIVANT = 102


def _categorie(id_):
    cat = discord.CategoryChannel.__new__(discord.CategoryChannel)
    cat.id = id_
    return cat


def _cog():
    cog = AntiNukeEmergencyV55.__new__(AntiNukeEmergencyV55)
    cog._restore_channel_state = AsyncMock(return_value=True)
    return cog


@pytest.mark.asyncio
async def test_salon_supprime_apres_sa_categorie_y_retourne():
    cog = _cog()
    categorie = _categorie(CAT_NOUVELLE)
    salon = SimpleNamespace(id=SALON_NOUVEAU, category_id=None)
    snapshots = {
        CAT_ANCIENNE: {"id": CAT_ANCIENNE, "kind": "category", "child_ids": [SALON_ANCIEN]},
        SALON_ANCIEN: {"id": SALON_ANCIEN, "kind": "text", "category_id": None},
    }
    guild = SimpleNamespace(get_channel=lambda _i: None)
    await cog._reconcile_restored_channels(
        guild, {CAT_ANCIENNE: categorie, SALON_ANCIEN: salon}, {}, snapshots
    )
    appliques = {c.args[1]["id"]: c.args[1] for c in cog._restore_channel_state.await_args_list}
    assert appliques[SALON_ANCIEN]["category_id"] == CAT_ANCIENNE


@pytest.mark.asyncio
async def test_salon_jamais_supprime_mais_sorti_est_remis():
    cog = _cog()
    categorie = _categorie(CAT_NOUVELLE)
    survivant = SimpleNamespace(id=SURVIVANT, category_id=None, edit=AsyncMock())
    snapshots = {CAT_ANCIENNE: {"id": CAT_ANCIENNE, "kind": "category", "child_ids": [SURVIVANT]}}
    guild = SimpleNamespace(get_channel={SURVIVANT: survivant}.get)
    await cog._reconcile_restored_channels(guild, {CAT_ANCIENNE: categorie}, {}, snapshots)
    assert survivant.edit.await_args.kwargs["category"] is categorie


@pytest.mark.asyncio
async def test_salon_deplace_ailleurs_expres_n_est_pas_touche():
    cog = _cog()
    categorie = _categorie(CAT_NOUVELLE)
    deplace = SimpleNamespace(id=SURVIVANT, category_id=555, edit=AsyncMock())
    snapshots = {CAT_ANCIENNE: {"id": CAT_ANCIENNE, "kind": "category", "child_ids": [SURVIVANT]}}
    guild = SimpleNamespace(get_channel={SURVIVANT: deplace}.get)
    await cog._reconcile_restored_channels(guild, {CAT_ANCIENNE: categorie}, {}, snapshots)
    deplace.edit.assert_not_awaited()

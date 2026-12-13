"""13/12/2026 (test Saturn) : des salons « me » à la racine après la restauration.

Le raideur renomme un salon en « me » (le sortant parfois de sa catégorie), puis
le supprime. L'instantané de SUPPRESSION porte donc l'état du raid. La
réconciliation finale réappliquait cet instantané et écrasait le nom et la
catégorie d'avant le raid, remis juste avant.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import pytest  # noqa: E402

from cogs.antinuke_emergency_v55 import AntiNukeEmergencyV55  # noqa: E402

RAIDER, SALON, CATEGORIE = 666, 101, 100
AVANT = {"id": SALON, "kind": "text", "name": "général", "category_id": CATEGORIE, "position": 3, "_t": 1.0}
PENDANT = {"id": SALON, "kind": "text", "name": "me", "category_id": None, "position": 0}


def _ligne(id_, action, payload):
    return {"id": id_, "action_type": action, "target_id": SALON, "payload_json": json.dumps(payload)}


def _cog(lignes):
    cog = AntiNukeEmergencyV55.__new__(AntiNukeEmergencyV55)
    cog.bot = SimpleNamespace(db=SimpleNamespace(fetchall=AsyncMock(return_value=lignes), execute=AsyncMock()))
    cog._restore_deleted_channel = AsyncMock(return_value=SimpleNamespace(id=901))
    cog._restore_channel_state = AsyncMock(return_value=True)
    return cog


@pytest.mark.asyncio
async def test_renomme_puis_supprime_garde_l_etat_d_avant_le_raid():
    cog = _cog([_ligne(2, "channel_delete", PENDANT), _ligne(1, "channel_update", AVANT)])
    instantanes: dict = {}
    await cog._rollback_once(
        SimpleNamespace(id=10), RAIDER, {}, {}, instantanes, depuis=0, etats_initiaux={}, noms_audit={}
    )
    assert instantanes[SALON]["name"] == "général"
    assert instantanes[SALON]["category_id"] == CATEGORIE


@pytest.mark.asyncio
async def test_l_empreinte_n_est_pas_ecrasee_par_l_etat_du_raid():
    cog = _cog([_ligne(2, "channel_delete", PENDANT)])
    instantanes = {SALON: {k: v for k, v in AVANT.items() if k != "_t"}}  # posé par le filet empreinte
    await cog._rollback_once(
        SimpleNamespace(id=10), RAIDER, {}, {}, instantanes, depuis=0, etats_initiaux={}, noms_audit={}
    )
    assert instantanes[SALON]["name"] == "général"
    assert instantanes[SALON]["category_id"] == CATEGORIE


@pytest.mark.asyncio
async def test_nom_lu_dans_l_audit_log_gagne_sur_celui_du_raid():
    # Renommage jamais attribué (audit log en 429) : seul le balayage d'après sanction l'a vu.
    cog = _cog([_ligne(2, "channel_delete", PENDANT)])
    instantanes: dict = {}
    await cog._rollback_once(
        SimpleNamespace(id=10), RAIDER, {}, {}, instantanes, depuis=0, etats_initiaux={},
        noms_audit={SALON: "général"},
    )
    assert instantanes[SALON]["name"] == "général"


@pytest.mark.asyncio
async def test_salon_deja_recree_par_le_filet_n_est_pas_compte_deux_fois():
    # Le rapport annonçait « 60 salons recréés » pour 30 salons manquants.
    cog = _cog([_ligne(2, "channel_delete", PENDANT)])
    bilan = await cog._rollback_once(
        SimpleNamespace(id=10), RAIDER, {SALON: SimpleNamespace(id=901)}, {}, {}, depuis=0,
        etats_initiaux={}, noms_audit={},
    )
    assert bilan["channels_restored"] == 0


@pytest.mark.asyncio
async def test_permissions_reglees_apres_l_empreinte_sont_gardees():
    # Salon rendu privé après la dernière capture, puis supprimé tel quel (Codex, PR 771).
    prive = [{"id": 1, "type": "role", "allow": 0, "deny": 1024}]
    supprime = dict(PENDANT, name="général", category_id=None, overwrites=prive)
    cog = _cog([_ligne(2, "channel_delete", supprime)])
    instantanes = {SALON: {**{k: v for k, v in AVANT.items() if k != "_t"}, "overwrites": []}}
    await cog._rollback_once(
        SimpleNamespace(id=10), RAIDER, {}, {}, instantanes, depuis=0, etats_initiaux={}, noms_audit={}
    )
    assert instantanes[SALON]["overwrites"] == prive
    assert instantanes[SALON]["category_id"] == CATEGORIE


@pytest.mark.asyncio
async def test_salon_ouvert_par_le_raideur_puis_supprime_redevient_prive():
    # Revue de sécurité (13/12/2026) : l'instantané de suppression porte les permissions
    # ouvertes par le raideur ; celles lues dans l'audit log doivent corriger le salon recréé.
    import discord

    role = SimpleNamespace(id=9)
    recree = SimpleNamespace(id=901, set_permissions=AsyncMock())
    guild = SimpleNamespace(get_channel=lambda _i: None, get_role=lambda i: role if i == 9 else None,
                            get_member=lambda _i: None)
    plan = {(SALON, 9): {"allow": (1, discord.Permissions.none()),
                         "deny": (1, discord.Permissions(view_channel=True))}}
    cog = AntiNukeEmergencyV55.__new__(AntiNukeEmergencyV55)
    bilan = await cog._appliquer_ecrasements(guild, plan, {SALON: recree}, {})
    assert bilan["channels_reverted"] == 1
    assert recree.set_permissions.await_args.kwargs["overwrite"].view_channel is False

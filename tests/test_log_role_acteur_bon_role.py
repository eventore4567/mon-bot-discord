"""« SentriX dit que c'est @vortex qui a donné les rôles alors que c'est SentriX »
(01/12/2026). La carte « Rôle ajouté » prenait la première entrée d'audit visant
le membre : un rôle donné à la main par vortex quelques secondes avant suffisait
à lui attribuer le rôle donné ensuite par SentriX, dont l'entrée arrive en retard.
"""
import asyncio
from types import SimpleNamespace

import discord

from cogs.logs import Logs
from utils import audit_correlation

MEMBRE, VORTEX, SENTRIX, ROLE_VORTEX, ROLE_SENTRIX = 10, 20, 30, 100, 200


def _entree(acteur_id, role_id):
    return SimpleNamespace(
        _target_id=MEMBRE,
        user=SimpleNamespace(id=acteur_id),
        created_at=discord.utils.utcnow(),
        changes=SimpleNamespace(
            before=SimpleNamespace(roles=[]),
            after=SimpleNamespace(roles=[SimpleNamespace(id=role_id)]),
        ),
    )


def test_le_role_donne_par_sentrix_n_est_pas_attribue_a_vortex(monkeypatch):
    async def sans_attente(_delai):
        return None

    monkeypatch.setattr(audit_correlation.asyncio, "sleep", sans_attente)
    lectures = [[_entree(VORTEX, ROLE_VORTEX)]]
    lectures.append([_entree(SENTRIX, ROLE_SENTRIX), _entree(VORTEX, ROLE_VORTEX)])
    appels = {"n": 0}

    async def audit_logs(**_kw):
        page = lectures[min(appels["n"], len(lectures) - 1)]
        appels["n"] += 1
        for entree in page:
            yield entree

    guild = SimpleNamespace(
        id=1,
        me=SimpleNamespace(guild_permissions=SimpleNamespace(view_audit_log=True)),
        audit_logs=audit_logs,
        get_member=lambda _id: None,
    )
    cog = SimpleNamespace(bot=SimpleNamespace(user=SimpleNamespace(id=SENTRIX)))
    cog._audit_actor = lambda *a, **k: Logs._audit_actor(cog, *a, **k)

    acteur, _ = asyncio.run(
        Logs._resolve_actor(
            cog, guild, discord.AuditLogAction.member_role_update, MEMBRE,
            role_ids={ROLE_SENTRIX},
        )
    )
    assert acteur.id == SENTRIX

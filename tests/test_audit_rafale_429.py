"""Lecture du journal d'audit pendant une rafale (raid Saturn du 12/12/2026).

41 salons supprimés en quelques secondes. Chaque écouteur demandait l'auteur
au journal d'audit ; le verrou par (serveur, action) était tenu pendant les
5 essais et leurs attentes. Discord répondait 429 (limite globale) : la file
a mis environ 90 s à se vider, la sanction et la restauration d'autant.
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import timedelta
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import pytest  # noqa: E402

from cogs import antinuke_emergency_v55 as v55  # noqa: E402

RAIDER = 4242


def _resolver(audit_logs):
    automod = SimpleNamespace()
    bot = SimpleNamespace(get_cog=lambda nom: automod if nom == "Automod" else None)
    v55._patch_audit_actor(bot)
    guild = SimpleNamespace(id=1, name="test", audit_logs=audit_logs)
    return automod, guild


def _entree(cible):
    return SimpleNamespace(
        created_at=discord.utils.utcnow() - timedelta(seconds=1),
        user=SimpleNamespace(id=RAIDER), target=SimpleNamespace(id=cible),
    )


def test_un_429_ne_bloque_pas_la_file_des_ecouteurs():
    appels = []

    def audit_logs(**_k):
        appels.append(time.monotonic())

        async def gen():
            raise discord.HTTPException(SimpleNamespace(status=429, reason="Too Many Requests"), "rate limited")
            yield  # pragma: no cover

        return gen()

    automod, guild = _resolver(audit_logs)

    async def scenario():
        return await asyncio.gather(*(
            automod.get_audit_actor(guild, discord.AuditLogAction.channel_delete, cible)
            for cible in range(100, 141)
        ))

    # Ancien code : 41 × 5 essais en file, plus d'une minute. Désormais une
    # seule lecture par fenêtre de blocage, que tous les appelants attendent.
    resultats = asyncio.run(asyncio.wait_for(scenario(), timeout=12))
    assert resultats == [None] * 41
    assert len(appels) <= 6


def test_auteurs_introuvables_ne_font_pas_la_queue():
    """Journal en retard : aucun des 41 salons n'y est encore. Chaque écouteur
    refaisait ses 5 essais verrou tenu, soit 41 × 2,8 s en file."""
    appels = []

    def audit_logs(**_k):
        appels.append(time.monotonic())

        async def gen():
            for e in [_entree(999)]:
                yield e

        return gen()

    automod, guild = _resolver(audit_logs)

    async def scenario():
        return await asyncio.gather(*(
            automod.get_audit_actor(guild, discord.AuditLogAction.channel_delete, cible)
            for cible in range(100, 141)
        ))

    resultats = asyncio.run(asyncio.wait_for(scenario(), timeout=6))
    assert resultats == [None] * 41
    # Au plus une lecture finale par appelant (revue de sécurité : le dernier
    # essai relit toujours), sans attente sous verrou : pas 41 × 5 en file.
    assert len(appels) <= 41 + 10


def test_une_lecture_sert_a_toute_la_rafale():
    appels = []

    def audit_logs(**_k):
        appels.append(time.monotonic())

        async def gen():
            for e in [_entree(c) for c in range(100, 141)]:
                yield e

        return gen()

    automod, guild = _resolver(audit_logs)

    async def scenario():
        return await asyncio.gather(*(
            automod.get_audit_actor(guild, discord.AuditLogAction.channel_delete, cible)
            for cible in range(100, 141)
        ))

    resultats = asyncio.run(asyncio.wait_for(scenario(), timeout=5))
    assert all(getattr(r, "id", None) == RAIDER for r in resultats)
    assert len(appels) <= 2


def test_apres_un_429_l_auteur_est_retrouve_pas_abandonne():
    """Revue de sécurité : rendre None pendant un 429 = aucun auteur = aucune sanction."""
    appels = []

    def audit_logs(**_k):
        appels.append(time.monotonic())
        premier = len(appels) == 1

        async def gen():
            if premier:
                raise discord.HTTPException(SimpleNamespace(status=429, reason="Too Many Requests"), "rate limited")
            for e in [_entree(c) for c in range(100, 141)]:
                yield e

        return gen()

    automod, guild = _resolver(audit_logs)

    async def scenario():
        return await asyncio.gather(*(
            automod.get_audit_actor(guild, discord.AuditLogAction.channel_delete, cible)
            for cible in range(100, 141)
        ))

    resultats = asyncio.run(asyncio.wait_for(scenario(), timeout=6))
    assert all(getattr(r, "id", None) == RAIDER for r in resultats)
    assert len(appels) <= 3

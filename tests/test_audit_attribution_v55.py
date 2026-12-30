"""Regression tests for audit attribution, using only fake Discord entries."""
import asyncio
from collections import deque
from types import SimpleNamespace

import discord

from cogs import antinuke_emergency_v55 as v55

def _entry(target_id, actor_id):
    return SimpleNamespace(
        created_at=discord.utils.utcnow(),
        target=SimpleNamespace(id=target_id),
        user=SimpleNamespace(id=actor_id),
    )

def _resolver(*batches):
    replies = deque(batches)
    async def audit_logs(**kwargs):
        for entry in replies.popleft():
            yield entry
    guild = SimpleNamespace(id=1, name="test", audit_logs=audit_logs)
    automod = SimpleNamespace()
    v55._patch_audit_actor(SimpleNamespace(get_cog=lambda name: automod))
    return guild, automod

def test_id_non_demande_garde_l_entree_la_plus_recente():
    action = discord.AuditLogAction.ban
    guild, automod = _resolver([_entry(11, 100), _entry(12, 200), _entry(12, 300)])
    async def scenario():
        await automod.get_audit_actor(guild, action, 11)
        assert (await automod.get_audit_actor(guild, action, 12)).id == 200
    asyncio.run(scenario())

def test_lecture_sans_cible_n_est_pas_reutilisee():
    action = discord.AuditLogAction.ban
    guild, automod = _resolver([_entry(11, 100)], [_entry(12, 200)])
    async def scenario():
        assert (await automod.get_audit_actor(guild, action)).id == 100
        assert (await automod.get_audit_actor(guild, action)).id == 200
    asyncio.run(scenario())

def test_meme_membre_role_change_deux_fois():
    action = discord.AuditLogAction.member_role_update
    guild, automod = _resolver([_entry(11, 100)], [_entry(11, 200)])
    async def scenario():
        assert (await automod.get_audit_actor(guild, action, 11)).id == 100
        assert (await automod.get_audit_actor(guild, action, 11)).id == 200
    asyncio.run(scenario())

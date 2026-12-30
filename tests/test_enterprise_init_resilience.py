import asyncio
from types import SimpleNamespace
import sqlite3

import pytest
from cogs.enterprise_suite import EnterpriseSuite

def service():
    return EnterpriseSuite.__new__(EnterpriseSuite)

@pytest.mark.asyncio
async def test_ne_memorise_pas_un_insert_echoue():
    calls = []
    async def execute(query, params):
        calls.append(params[0])
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
    suite = service()
    suite.bot = SimpleNamespace(db=SimpleNamespace(execute=execute))
    with pytest.raises(sqlite3.OperationalError):
        await suite.ensure_settings(42)
    await suite.ensure_settings(42)
    await suite.ensure_settings(42)
    assert calls == [42, 42]

@pytest.mark.asyncio
async def test_le_second_appel_attend_la_confirmation():
    started, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def execute(query, params):
        calls.append(params[0])
        started.set()
        await release.wait()
    suite = service()
    suite.bot = SimpleNamespace(db=SimpleNamespace(execute=execute))
    first = asyncio.create_task(suite.ensure_settings(42))
    await started.wait()
    other = asyncio.create_task(suite.ensure_settings(42))
    await asyncio.sleep(0)
    finished_early = other.done()
    release.set()
    await asyncio.gather(first, other)
    assert not finished_early
    assert calls == [42]

@pytest.mark.asyncio
async def test_une_annulation_permet_un_nouvel_essai():
    started = asyncio.Event()
    calls = []
    async def execute(query, params):
        calls.append(params[0])
        if len(calls) == 1:
            started.set()
            await asyncio.Event().wait()
    suite = service()
    suite.bot = SimpleNamespace(db=SimpleNamespace(execute=execute))
    pending = asyncio.create_task(suite.ensure_settings(42))
    await started.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    await suite.ensure_settings(42)
    assert calls == [42, 42]


@pytest.mark.asyncio
async def test_un_serveur_ne_bloque_pas_un_autre():
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def execute(query, params):
        calls.append(params[0])
        if params[0] == 42:
            started.set()
            await release.wait()

    suite = service()
    suite.bot = SimpleNamespace(db=SimpleNamespace(execute=execute))
    first = asyncio.create_task(suite.ensure_settings(42))
    await started.wait()
    try:
        await asyncio.wait_for(suite.ensure_settings(43), 1)
    finally:
        release.set()
        await first
    assert calls == [42, 43]


@pytest.mark.asyncio
async def test_reprise_sqlite_enregistre_une_ligne_sans_modifier_les_reglages(tmp_path):
    import aiosqlite

    async with aiosqlite.connect(tmp_path / "test.sqlite") as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            "CREATE TABLE enterprise_guild_settings (guild_id INTEGER PRIMARY KEY, "
            "appeals_enabled INTEGER, modmail_enabled INTEGER, updated_at INTEGER)"
        )
        fail_next = True

        async def execute(query, params):
            nonlocal fail_next
            if fail_next:
                fail_next = False
                raise sqlite3.OperationalError("database is locked")
            async with db.execute(query, params):
                pass
            await db.commit()

        async def fetchone(query, params):
            async with db.execute(query, params) as cur:
                return await cur.fetchone()

        suite = service()
        suite.bot = SimpleNamespace(db=SimpleNamespace(execute=execute, fetchone=fetchone))
        with pytest.raises(sqlite3.OperationalError):
            await suite.get_settings(42)
        assert await fetchone("SELECT * FROM enterprise_guild_settings WHERE guild_id=?", (42,)) is None
        row = await suite.get_settings(42)
        assert (row["guild_id"], row["appeals_enabled"], row["modmail_enabled"]) == (42, 0, 0)
        await execute("UPDATE enterprise_guild_settings SET appeals_enabled=1 WHERE guild_id=?", (42,))
        suite._reglages_assures.clear()
        assert (await suite.get_settings(42))["appeals_enabled"] == 1
        assert (await fetchone("SELECT COUNT(*) FROM enterprise_guild_settings", ()))[0] == 1

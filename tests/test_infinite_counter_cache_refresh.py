"""Fresh counter reads must not reuse a cache fill from before a save."""
import asyncio
from types import SimpleNamespace
import pytest
from cogs.infinite_counter import InfiniteCounter

@pytest.mark.parametrize("old,new", [(None, {"next_number": 17}), ({"next_number": 17}, None)])
def test_counter_next_read_reflects_save(old, new):
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        current, queries = old, 0
        async def fetchone(*args):
            nonlocal queries
            queries += 1
            if queries == 1:
                started.set()
                await release.wait()
                return old
            return current
        cog = InfiniteCounter(SimpleNamespace(db=SimpleNamespace(fetchone=fetchone)))
        pending = asyncio.create_task(cog._enabled_config(1))
        await asyncio.wait_for(started.wait(), 2)
        current = new
        cog._invalidate_enabled(1)
        release.set()
        await asyncio.wait_for(pending, 2)
        assert await cog._enabled_config(1) == new
        assert await cog._enabled_config(1) == new
        assert queries == 2  # The fresh result is still cached.
    asyncio.run(scenario())

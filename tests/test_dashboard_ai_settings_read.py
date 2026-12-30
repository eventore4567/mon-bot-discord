"""Existing AI settings are read-only; missing rows still initialize safely."""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from test_dashboard_guild_payload_coalescing import _corps, _db, _guild, _requete, _reinitialiser, dashboard

async def _charge(initialise):
    _reinitialiser()
    db = _db()
    guild = _guild(1)
    bot = SimpleNamespace(db=db, _custom_prefix_cache={}, _custom_prefix_schema_ready=True)
    row = {"guild_id": 1, "updated_at": 45}
    events = []
    present = initialise

    async def execute(sql, *_args, **_kwargs):
        nonlocal present
        if "insert or ignore into ai_settings" in sql.lower():
            events.append("insert")
            present = True

    async def fetchone(sql, *_args, **_kwargs):
        if "from ai_settings" in sql.lower():
            events.append("select")
            return row if present else None
        if "from sentrix_custom_command_prefix" in sql.lower():
            return {"prefix": "+"}
        return None

    async def manageable(_req, _id):
        return {"user": {"id": "1"}}, guild, None

    db.execute.side_effect = execute
    db.fetchone.side_effect = fetchone
    with patch.object(dashboard, "_manageable_guild", side_effect=manageable):
        result = await dashboard.handle_guild(_requete(bot, 1))
    body = await _corps(result)
    assert body["ai"]["updated_at"] == row["updated_at"]
    return events

def test_reglages_existants_ne_declenchent_aucune_ecriture_ia():
    assert asyncio.run(_charge(True)) == ["select"]

def test_reglages_absents_sont_initialises_et_relus():
    assert asyncio.run(_charge(False)) == ["select", "insert", "select"]

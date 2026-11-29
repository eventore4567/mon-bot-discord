"""29/11/2026 : « database is locked » sous charge (tests e2e instables).

SQLite n'accepte qu'un écrivain à la fois. Le bot ouvre plusieurs connexions sur
le même fichier (principale, transactions dédiées, historique des logs) ; la
principale n'attendait le verrou que 5 s (défaut d'aiosqlite). Une transaction
d'une autre connexion qui durait plus longtemps faisait échouer l'écriture.
"""
from __future__ import annotations

import asyncio
import os
import tempfile

import aiosqlite

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from database.db import Database


def test_ecriture_attend_un_verrou_de_plus_de_5_secondes():
    async def scenario():
        with tempfile.TemporaryDirectory() as dossier:
            db = Database(os.path.join(dossier, "verrou.db"))
            await db.connect()
            autre = await aiosqlite.connect(db.path)
            liberation = None
            try:
                await autre.execute("BEGIN IMMEDIATE")  # prend le verrou d'écriture

                async def liberer():
                    await asyncio.sleep(6)
                    await autre.commit()

                liberation = asyncio.create_task(liberer())
                await db.execute("CREATE TABLE IF NOT EXISTS t (a INTEGER)")
                await db.execute("INSERT INTO t (a) VALUES (1)")
                ligne = await db.fetchone("SELECT COUNT(*) AS n FROM t")
                return ligne["n"]
            finally:
                # Toujours fermer les deux connexions : un fil aiosqlite ouvert
                # empêcherait Python de quitter.
                if liberation is not None:
                    await liberation
                await autre.close()
                await db._conn.close()

    assert asyncio.run(scenario()) == 1

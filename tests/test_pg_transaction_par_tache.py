"""28/11/2026 (audit) : une transaction ouverte par une tâche (ex. un achat en
boutique) ne doit être ni rejointe, ni validée, ni annulée par une autre tâche.
Avant : un log écrit pendant l'achat rejoignait la transaction puis la
validait à moitié (rôle réservé, argent pas encore débité)."""
from __future__ import annotations

import asyncio

from database.pg_backend import PgConnection, PgCursor


class _Tx:
    def __init__(self, journal):
        self.journal = journal

    async def start(self):
        self.journal.append("tx-start")

    async def commit(self):
        self.journal.append("tx-commit")

    async def rollback(self):
        self.journal.append("tx-rollback")


class _Main:
    def __init__(self, journal):
        self.journal = journal

    def transaction(self):
        return _Tx(self.journal)

    async def execute(self, sql, *args):
        self.journal.append(f"main:{sql.split()[0]}")
        return "OK"


class _Pool:
    def __init__(self, journal):
        self.journal = journal

    def acquire(self):
        journal = self.journal

        class _Conn:
            async def prepare(self, sql):
                class _S:
                    @staticmethod
                    def get_parameters():
                        return []
                return _S()

            async def execute(self, sql, *args):
                journal.append("pool-ecriture")
                return "INSERT 0 1"

            async def fetch(self, sql, *args):
                return []

        class _Ctx:
            async def __aenter__(self):
                return _Conn()

            async def __aexit__(self, *exc):
                return False
        return _Ctx()


def _connexion(journal):
    conn = PgConnection(main=_Main(journal), pool=_Pool(journal), schema="public")

    async def run(target, translated, params, *, pooled=False):
        journal.append("main-instruction")
        return PgCursor(rowcount=1)

    conn._run = run
    return conn


def test_une_autre_tache_ne_valide_pas_la_transaction_en_cours():
    journal: list = []
    conn = _connexion(journal)

    async def scenario():
        achat_reserve = asyncio.Event()
        log_ecrit = asyncio.Event()

        async def achat():
            await conn.execute("INSERT INTO shop_role_purchases (guild_id) VALUES (?)", (1,))
            achat_reserve.set()
            await log_ecrit.wait()
            journal.append("achat-avant-commit")
            await conn.commit()

        async def log():
            await achat_reserve.wait()
            await conn.execute_and_commit("INSERT INTO logs (guild_id) VALUES (?)", (1,))
            await conn.commit()  # un appelant qui valide « sa » transaction
            log_ecrit.set()

        await asyncio.gather(achat(), log())

    asyncio.run(scenario())
    # Le log part sur le pool, sans toucher la transaction de l'achat…
    assert "pool-ecriture" in journal
    assert "main:SAVEPOINT" not in journal
    # …qui n'est validée qu'une fois, par l'achat lui-même.
    assert journal.count("tx-commit") == 1
    assert journal.index("tx-commit") > journal.index("achat-avant-commit")


def test_une_transaction_abandonnee_reste_reprenable():
    # Une tâche terminée sans commit ne doit pas bloquer les suivantes.
    journal: list = []
    conn = _connexion(journal)

    async def scenario():
        await asyncio.create_task(conn.execute("INSERT INTO t (a) VALUES (?)", (1,)))
        await conn.execute_and_commit("INSERT INTO t (a) VALUES (?)", (2,))

    asyncio.run(scenario())
    assert journal.count("tx-commit") == 1


def test_une_transaction_brute_concurrente_attend_au_lieu_d_autocommit():
    # Revue Codex #738 : un achat (plusieurs _conn.execute puis commit/rollback)
    # lancé pendant la transaction d'une autre tâche doit garder SA transaction,
    # pas passer instruction par instruction en autocommit.
    journal: list = []
    conn = _connexion(journal)

    async def scenario():
        a_ouvert = asyncio.Event()

        async def activite():
            await conn.execute("INSERT INTO activity (g) VALUES (?)", (1,))
            a_ouvert.set()
            await asyncio.sleep(0.1)
            journal.append("activite-commit")
            await conn.commit()

        async def achat():
            await a_ouvert.wait()
            await conn.execute("INSERT INTO shop_role_purchases (g) VALUES (?)", (1,))
            await conn.execute("UPDATE economy SET cash = cash - 5 WHERE g = ?", (1,))
            journal.append("achat-rollback")
            await conn.rollback()

        await asyncio.gather(activite(), achat())

    asyncio.run(scenario())
    assert "pool-ecriture" not in journal
    # L'achat n'ouvre sa transaction qu'après la fin de l'autre, et l'annule bien.
    assert journal.count("tx-start") == 2
    assert journal.index("tx-start", 1) > journal.index("tx-commit")
    assert journal[-1] == "tx-rollback"


def test_attente_trop_longue_echoue_au_lieu_de_rejoindre(monkeypatch):
    # Revue Codex #738 (2) : après l'attente maximale, ne jamais rejoindre en
    # silence la transaction d'une autre tâche (son commit ne ferait rien).
    import sqlite3

    import pytest

    journal: list = []
    conn = _connexion(journal)
    monkeypatch.setattr(PgConnection, "_ATTENTE_TX_MAX", 0.05, raising=False)

    async def scenario():
        ouvert, fini = asyncio.Event(), asyncio.Event()

        async def proprio():
            await conn.execute("INSERT INTO a (g) VALUES (?)", (1,))
            ouvert.set()
            await fini.wait()
            await conn.rollback()

        async def autre():
            await ouvert.wait()
            try:
                with pytest.raises(sqlite3.OperationalError):
                    await conn.execute("UPDATE economy SET cash = 0 WHERE g = ?", (1,))
            finally:
                fini.set()

        await asyncio.gather(proprio(), autre())

    asyncio.run(scenario())
    assert "main:SAVEPOINT" not in journal

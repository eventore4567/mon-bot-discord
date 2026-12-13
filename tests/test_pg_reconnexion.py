"""13/12/2026 : la connexion principale Postgres coupée restait fermée pour toujours.

Production, depuis 11:41 au moins : chaque écriture échouait « connection is
closed » (historique des commandes, journal des réglages), toutes les minutes.
"""
from __future__ import annotations

import asyncio

from database.pg_backend import PgConnection


class _Main:
    def __init__(self, ferme=False):
        self.ferme = ferme
        self.requetes: list[str] = []

    def is_closed(self):
        return self.ferme

    async def fetch(self, sql, *args):
        if self.ferme:
            raise RuntimeError("connection is closed")
        self.requetes.append(sql)
        return []

    async def execute(self, sql, *args):
        if self.ferme:
            raise RuntimeError("connection is closed")
        self.requetes.append(sql)
        return "OK"


def _connexion(morte, neuve):
    async def rouvrir():
        return neuve

    conn = PgConnection(main=morte, pool=None, schema="public")
    conn._rouvrir = rouvrir  # ce que PgConnection.connect fournit en production
    conn._tx = object()  # lecture forcée sur la connexion principale
    conn._tx_proprio = None
    return conn


def test_une_connexion_coupee_est_rouverte():
    morte, neuve = _Main(ferme=True), _Main()
    conn = _connexion(morte, neuve)
    conn._statements["SELECT 1"] = object()

    asyncio.run(conn._read("x", "SELECT 1"))

    assert conn._main is neuve
    assert neuve.requetes == ["SELECT 1"]
    assert conn._statements == {}, "les requêtes préparées de l'ancienne connexion sont oubliées"
    assert conn._tx is None, "la transaction de la connexion morte ne doit plus être suivie"


def test_une_connexion_vivante_n_est_pas_remplacee():
    vivante, autre = _Main(), _Main()
    conn = _connexion(vivante, autre)

    asyncio.run(conn._read("x", "SELECT 1"))

    assert conn._main is vivante
    assert autre.requetes == []


def test_une_transaction_perdue_n_est_jamais_validee_a_moitie():
    """Revue de sécurité : un achat coupé entre « réserver » et « débiter ».

    Après la coupure, la suite de l'achat ne doit pas partir en autocommit : elle
    échoue jusqu'au rollback, puis la tâche peut recommencer proprement.
    """
    import sqlite3

    async def scenario():
        morte, neuve = _Main(ferme=True), _Main()

        async def rouvrir():
            return neuve

        conn = PgConnection(main=morte, pool=None, schema="public")
        conn._rouvrir = rouvrir
        conn._tx = object()
        conn._tx_proprio = asyncio.current_task()  # la tâche de l'achat

        refus = []
        for appel in (lambda: conn.execute("UPDATE balances SET cash = cash - 10"), conn.commit):
            try:
                await appel()
            except sqlite3.OperationalError as exc:
                refus.append(str(exc))
        assert len(refus) == 2 and all("transaction perdue" in r for r in refus)
        assert neuve.requetes == [], "rien ne doit être écrit après la coupure"

        await conn.rollback()
        assert conn._tx_perdue is None

    asyncio.run(scenario())

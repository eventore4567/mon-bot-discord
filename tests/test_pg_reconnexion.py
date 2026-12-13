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

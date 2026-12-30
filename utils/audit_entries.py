"""Lire la cible d'une entrée du journal d'audit Discord sans planter.

discord.py lève TypeError dans ``AuditLogEntry.target`` quand l'entrée n'a pas de
cible (``int(None)`` dans Object) : ``getattr(entry, "target", None)`` ne protège
PAS, getattr ne rattrape que AttributeError. Production, 27/10/2026 : quatre
erreurs dans cogs.staff_suite (on_audit_log_entry_create) en une journée.

30/12/2026 (raid « culf ») : chaque salon supprimé faisait relire le journal par
plusieurs écouteurs ; Discord a répondu 429 à tout le bot et l'auteur était connu trop
tard. Discord envoie déjà chaque entrée en direct : on la garde ici, la lecture HTTP
ne sert plus que de repli.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import discord

#: Durée pendant laquelle une entrée reçue en direct répond à la place du journal.
MEMOIRE_S = 18.0
#: L'entrée arrive juste avant ou juste après l'événement qu'elle explique.
ATTENTE_S = 0.5

_recues: dict[tuple[int, Any, int], tuple[float, Any]] = {}
_attentes: dict[tuple[int, Any, int], asyncio.Future] = {}


def cible(entry: Any) -> Any | None:
    try:
        return getattr(entry, "target", None)
    except (TypeError, ValueError):
        return None


def cible_id(entry: Any) -> int | None:
    brut = getattr(entry, "_target_id", None)
    if brut is not None:
        try:
            return int(brut)
        except (TypeError, ValueError):
            return None
    valeur = getattr(cible(entry), "id", None)
    return int(valeur) if valeur is not None else None


def noter(entry: Any) -> None:
    """Garde une entrée reçue en direct et réveille ceux qui l'attendent."""
    visee = cible_id(entry)
    # Auteur hors du cache : seule la lecture HTTP donne son compte.
    if visee is None or getattr(entry, "user", None) is None:
        return
    maintenant = time.monotonic()
    # Rangées par heure d'arrivée : les plus anciennes sont en tête.
    for cle in list(_recues):
        if maintenant - _recues[cle][0] <= MEMOIRE_S:
            break
        del _recues[cle]
    cle = (int(entry.guild.id), entry.action, visee)
    _recues.pop(cle, None)
    _recues[cle] = (maintenant, entry)
    attente = _attentes.pop(cle, None)
    if attente is not None and not attente.done():
        attente.set_result(None)


def recue(guild_id: int, action: Any, visee: int) -> Any | None:
    trouvee = _recues.get((int(guild_id), action, int(visee)))
    return trouvee[1] if trouvee and time.monotonic() - trouvee[0] <= MEMOIRE_S else None


async def attendre(guild_id: int, action: Any, visee: int) -> Any | None:
    """L'entrée reçue en direct pour cette action et cette cible, ou ``None`` après ATTENTE_S."""
    entree = recue(guild_id, action, visee)
    if entree is not None:
        return entree
    cle = (int(guild_id), action, int(visee))
    boucle = asyncio.get_running_loop()
    attente = _attentes.get(cle)
    if attente is None or attente.done() or attente.get_loop() is not boucle:
        attente = _attentes[cle] = boucle.create_future()
    try:
        # asyncio.wait n'annule pas l'attente : plusieurs écouteurs la partagent.
        await asyncio.wait({attente}, timeout=ATTENTE_S)
    finally:
        if _attentes.get(cle) is attente:
            del _attentes[cle]
    return recue(guild_id, action, visee)


_WEBHOOKS = (
    discord.AuditLogAction.webhook_create,
    discord.AuditLogAction.webhook_update,
    discord.AuditLogAction.webhook_delete,
)


async def webhooks(guild: Any, action: Any, limit: int):
    """Comme ``guild.audit_logs`` pour les webhooks, dont l'événement ne dit pas lequel a changé.

    Trois modules lisaient le journal à chaque salon : jusqu'à 7 requêtes par webhook du raid.
    """
    def recentes() -> list[Any]:
        limite = time.monotonic() - MEMOIRE_S
        return [
            entree for (serveur, type_, _), (recue_a, entree) in reversed(_recues.items())
            if serveur == int(guild.id) and type_ in _WEBHOOKS and recue_a >= limite
        ]

    await asyncio.sleep(ATTENTE_S / 2)  # l'entrée suit l'événement de peu
    directes = recentes()
    if directes:
        for entree in [e for e in directes if e.action == action][:limit]:
            yield entree
        return
    async for entree in guild.audit_logs(limit=limit, action=action):
        yield entree


__all__ = ["attendre", "cible", "cible_id", "noter", "recue", "webhooks"]

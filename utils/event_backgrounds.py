"""Fond personnalisé des cartes Bienvenue, Départ et Niveau, un par serveur et par carte.

L'image vit en base : un lien de pièce jointe Discord expire au bout de quelques heures.
"""
from __future__ import annotations

import asyncio
import io
import time

from PIL import Image, ImageOps

from utils.member_event_cards import _SIZE

PERSONNALISE = "preset:custom"
KINDS = ("welcome", "goodbye", "level")
MAX_OCTETS = 8 * 1024 * 1024
_MAX_PIXELS = 25_000_000
_FORMATS = ("PNG", "JPEG", "WEBP", "GIF")


async def ensure_schema(bot) -> None:
    await bot.db.execute(
        "CREATE TABLE IF NOT EXISTS event_backgrounds ("
        "guild_id INTEGER NOT NULL, kind TEXT NOT NULL, data BLOB NOT NULL, "
        "updated_at INTEGER NOT NULL, PRIMARY KEY (guild_id, kind))"
    )


def preparer(data: bytes) -> bytes:
    """Vérifie l'image reçue et la ramène au format de la carte. ValueError si inutilisable."""
    if not data or len(data) > MAX_OCTETS:
        raise ValueError("L'image doit peser moins de 8 Mo.")
    try:
        image = Image.open(io.BytesIO(data), formats=_FORMATS)
        if image.width * image.height > _MAX_PIXELS:
            raise ValueError("L'image est trop grande.")
        image.draft("RGB", (_SIZE[0] * 2, _SIZE[1] * 2))  # JPEG : décodage réduit, donc moins de mémoire
        image = ImageOps.exif_transpose(image).convert("RGB")
        image = ImageOps.fit(image, _SIZE, method=Image.Resampling.LANCZOS)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Le fichier doit être une image PNG, JPG, WEBP ou GIF.") from exc
    sortie = io.BytesIO()
    image.save(sortie, format="JPEG", quality=88)
    return sortie.getvalue()


async def enregistrer(bot, guild_id: int, kind: str, data: bytes) -> None:
    if kind not in KINDS:
        raise ValueError("Carte inconnue.")
    image = await asyncio.to_thread(preparer, data)
    await ensure_schema(bot)
    await bot.db.execute(
        "INSERT INTO event_backgrounds (guild_id,kind,data,updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(guild_id,kind) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
        (guild_id, kind, image, int(time.time())),
    )
    await bot.db.set_guild_config(guild_id, kind + "_image_url", PERSONNALISE)


async def supprimer(bot, guild_id: int, kind: str) -> None:
    await ensure_schema(bot)
    await bot.db.execute("DELETE FROM event_backgrounds WHERE guild_id=? AND kind=?", (guild_id, kind))


async def lire(bot, guild_id: int, kind: str) -> bytes | None:
    await ensure_schema(bot)
    row = await bot.db.fetchone(
        "SELECT data FROM event_backgrounds WHERE guild_id=? AND kind=?", (guild_id, kind),
    )
    return bytes(row["data"]) if row else None

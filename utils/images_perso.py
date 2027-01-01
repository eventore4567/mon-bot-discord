"""Images envoyées par un serveur pour ses grands panneaux (/embeds, règlement).

Le lien d'un fichier de formulaire Discord expire : l'image est gardée en base, rangée
sous ce lien, et jointe au message à chaque envoi.
"""
from __future__ import annotations

import asyncio
import io
import re
import time

import discord
from PIL import Image, ImageOps

from .event_backgrounds import MAX_OCTETS

_COTE_MAX = 1600
_MAX_PIXELS = 25_000_000
_BROUILLON = 24 * 3600  # une image jamais enregistrée dans un modèle ni publiée est oubliée après un jour
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS panneau_images ("
    "guild_id INTEGER NOT NULL, url TEXT NOT NULL, extension TEXT NOT NULL, data BLOB NOT NULL, "
    "updated_at INTEGER NOT NULL, PRIMARY KEY (guild_id, url))"
)


def sans_signature(url: str | None) -> str:
    return str(url or "").split("?", 1)[0]


def preparer(data: bytes) -> tuple[str, bytes]:
    """(extension, octets) prêts à publier. ValueError si le fichier est inutilisable."""
    try:
        image = Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP", "GIF"))
        if image.width * image.height > _MAX_PIXELS:
            raise ValueError("L'image est trop grande.")
        if getattr(image, "is_animated", False):
            return image.format.lower(), data
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGBA" if "transparency" in image.info or "A" in image.mode else "RGB")
        image.thumbnail((_COTE_MAX, _COTE_MAX), Image.Resampling.LANCZOS)
        sortie = io.BytesIO()
        image.save(sortie, format="WEBP", quality=90)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Le fichier doit être une image PNG, JPG, WEBP ou GIF.") from exc
    return "webp", sortie.getvalue()


async def enregistrer(db, guild_id: int, fichier: discord.Attachment) -> str:
    """Garde l'image et rend le lien à écrire dans le panneau."""
    if fichier.size > MAX_OCTETS:
        raise ValueError("L'image doit peser moins de 8 Mo.")
    try:
        brut = await fichier.read()
    except discord.HTTPException as exc:
        raise ValueError("Discord n'a pas rendu l'image. Réessayez.") from exc
    return await _garder(db, guild_id, fichier.url, brut)


async def reprendre(db, guild_id: int, url: str | None) -> str | None:
    """L'image d'un message déjà publié : son lien Discord expire, on en garde une copie."""
    if not url or not re.match(r"https://(cdn|media)\.discordapp\.(com|net)/", url):
        return url
    from .member_event_cards import fetch_background_image

    brut = await fetch_background_image(url)  # arrêté dès que la taille permise est dépassée
    try:
        return await _garder(db, guild_id, url, brut) if brut else url
    except ValueError:
        return url  # fichier illisible : rien à sauver


async def _garder(db, guild_id: int, lien: str, brut: bytes) -> str:
    extension, data = await asyncio.to_thread(preparer, brut)
    url, maintenant = sans_signature(lien), int(time.time())
    await db.execute(_SCHEMA)
    await db.execute(
        "INSERT INTO panneau_images (guild_id,url,extension,data,updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(guild_id,url) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
        (guild_id, url, extension, data, maintenant),
    )
    from cogs.verify_setup_interactive_v78 import _SCHEMA as reglements

    await db.execute(reglements)
    await db.execute(
        "DELETE FROM panneau_images WHERE guild_id=? AND updated_at<? "
        "AND url NOT IN (SELECT image_url FROM embed_templates WHERE guild_id=? AND image_url IS NOT NULL) "
        "AND url NOT IN (SELECT thumbnail_url FROM embed_templates WHERE guild_id=? AND thumbnail_url IS NOT NULL) "
        "AND url NOT IN (SELECT image_url FROM dashboard_verification_panels WHERE guild_id=? AND image_url IS NOT NULL)",
        (guild_id, maintenant - _BROUILLON, guild_id, guild_id, guild_id),
    )
    return url


async def joindre(db, guild_id: int, url: str | None, nom: str, message: discord.Message | None = None):
    """(lien à afficher, pièce jointe ou None) : l'image gardée, celle déjà sur le message, sinon le lien tel quel."""
    if not url:
        return None, None
    await db.execute(_SCHEMA)
    ligne = await db.fetchone(
        "SELECT extension,data FROM panneau_images WHERE guild_id=? AND url=?", (guild_id, sans_signature(url)),
    )
    if ligne:
        fichier = discord.File(io.BytesIO(bytes(ligne["data"])), filename=f"{nom}.{ligne['extension']}")
        return f"attachment://{fichier.filename}", fichier
    for deja in getattr(message, "attachments", None) or ():
        if sans_signature(deja.url) == sans_signature(url):
            return f"attachment://{deja.filename}", deja
    return url, None


__all__ = ["enregistrer", "joindre", "preparer", "reprendre", "sans_signature"]

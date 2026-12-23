"""Cartes visuelles cohérentes pour Bienvenue, Départ et Niveau SentriX."""
from __future__ import annotations

import asyncio
import io
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps

_SIZE = (1200, 525)
_MAX_BACKGROUND_BYTES = 8 * 1024 * 1024
_TEXT = (250, 250, 252)
_MUTED = (210, 212, 217)
_BG = (43, 45, 49)
_BG_DARK = (35, 36, 40)
_BORDER = (74, 76, 82)

EVENT_BACKGROUND_PRESETS = {
    # 30/10/2026 (Jayden : « niveau et bienvenue n'ont pas de bannière ») :
    # fond SentriX par défaut, dégradé violet de la bannière du bot.
    "preset:sentrix": ((15, 12, 44), (24, 18, 70)),
    "preset:dark": ((28, 29, 33), (39, 40, 45)),
    "preset:gray": ((43, 45, 49), (52, 54, 60)),
    "preset:light": ((66, 68, 75), (78, 80, 88)),
}


#: Chemins essayés dans l'ordre. Seuls deux existaient, tous deux Linux : sur
#: tout hôte sans DejaVu — un Mac de développement, une image de base
#: différente — la carte entière retombait sur la police bitmap par défaut et
#: TOUT le texte sortait minuscule, quelle que soit la taille demandée.
_FONTES = {
    False: (
        "DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial.ttf",
    ),
    True: (
        "DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Black.ttf",
        "/Library/Fonts/Arial Bold.ttf",
    ),
}


def _font(size: int, *, bold: bool = False):
    for name in _FONTES[bool(bold)]:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    # La TAILLE compte aussi dans le repli : `load_default()` sans argument rend
    # une police bitmap minuscule, et c'est ce qui aplatissait toute la
    # hiérarchie de la carte — titre et sous-titre sortaient identiques.
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow trop ancien pour la taille
        return ImageFont.load_default()


async def _public_https(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        infos = await asyncio.to_thread(
            socket.getaddrinfo,
            parsed.hostname,
            parsed.port or 443,
            type=socket.SOCK_STREAM,
        )
        addresses = {item[4][0] for item in infos}
        return bool(addresses) and all(ipaddress.ip_address(addr).is_global for addr in addresses)
    except Exception:
        return False


async def fetch_background_image(url: str | None) -> bytes | None:
    """Télécharge une image publique HTTPS, avec taille et redirections bornées."""
    current = str(url or "").strip()
    if not current:
        return None
    timeout = aiohttp.ClientTimeout(total=8, connect=4)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for _ in range(4):
                if not await _public_https(current):
                    return None
                async with session.get(
                    current,
                    allow_redirects=False,
                    headers={"User-Agent": "SentriX/1.0"},
                ) as response:
                    if 300 <= response.status < 400:
                        location = response.headers.get("Location")
                        if not location:
                            return None
                        current = urljoin(current, location)
                        continue
                    if response.status != 200:
                        return None
                    content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].lower()
                    if not content_type.startswith("image/"):
                        return None
                    length = response.content_length
                    if length is not None and length > _MAX_BACKGROUND_BYTES:
                        return None
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        data.extend(chunk)
                        if len(data) > _MAX_BACKGROUND_BYTES:
                            return None
                    return bytes(data)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return None
    return None


async def read_member_avatar(member: discord.Member) -> bytes | None:
    """Lit une version PNG de l'avatar sans faire échouer l'évènement si le CDN répond mal."""
    avatar = getattr(member, "avatar", None) or getattr(member, "display_avatar", None)
    if avatar is None:
        return None
    try:
        avatar = avatar.replace(format="png", size=256)
    except (TypeError, ValueError, AttributeError):
        pass
    try:
        data = await asyncio.wait_for(avatar.read(), timeout=4)
        return bytes(data) if data else None
    except Exception:
        return None


DEFAULT_PRESET = "preset:sentrix"


def _preset_palette(preset: str | None):
    return EVENT_BACKGROUND_PRESETS.get(str(preset or ""), EVENT_BACKGROUND_PRESETS[DEFAULT_PRESET])


def _fond_sentrix() -> Image.Image:
    """Dégradé indigo → violet, trame de points et halo : l'identité de la bannière."""
    w, h = _SIZE
    c1, c2, c3 = (15, 12, 44), (48, 30, 132), (96, 66, 220)
    fond = Image.new("RGB", (w, 1))
    for x in range(w):
        a = x / max(1, w - 1)
        if a < 0.5:
            k = a / 0.5
            c = tuple(int(c1[i] + (c2[i] - c1[i]) * k) for i in range(3))
        else:
            k = (a - 0.5) / 0.5
            c = tuple(int(c2[i] + (c3[i] - c2[i]) * k) for i in range(3))
        fond.putpixel((x, 0), c)
    image = fond.resize((w, h)).convert("RGBA")
    calque = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    trace = ImageDraw.Draw(calque)
    for x in range(12, w, 26):
        for y in range(12, h, 26):
            trace.ellipse((x - 1, y - 1, x + 1, y + 1), fill=(255, 255, 255, 18))
    halo = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse((w - 520, -160, w + 120, h + 120), fill=(150, 120, 255, 80))
    from PIL import ImageFilter

    halo = halo.filter(ImageFilter.GaussianBlur(90))
    return Image.alpha_composite(Image.alpha_composite(image, calque), halo)


#: Anneau de l'avatar par type de carte.
_ANNEAUX = {"welcome": (124, 92, 255), "level": (255, 196, 76), "goodbye": (150, 160, 190)}


def _neutral_background(
    custom_bytes: bytes | None = None,
    preset: str | None = None,
) -> Image.Image:
    """Image du serveur (utils/event_backgrounds.py) si elle existe, sinon fond SentriX."""
    if custom_bytes:
        try:
            source = Image.open(io.BytesIO(custom_bytes)).convert("RGB")
            image = ImageOps.fit(source, _SIZE, method=Image.Resampling.LANCZOS).convert("RGBA")
            shade = Image.new("RGBA", _SIZE, (0, 0, 0, 120))
            return Image.alpha_composite(image, shade)
        except Exception:
            pass
    if str(preset or DEFAULT_PRESET) not in EVENT_BACKGROUND_PRESETS or str(preset or DEFAULT_PRESET) == DEFAULT_PRESET:
        return _fond_sentrix()
    canvas, _panel = _preset_palette(preset)
    return Image.new("RGBA", _SIZE, (*canvas, 255))


# 01/12/2026 : DejaVu n'a pas d'emojis ; « SAB FR 🇫🇷 » sortait « SAB FR ▯▯ ».
_EMOJI_RE = re.compile("[\U0001F000-\U0001FFFF\u2600-\u27BF\u2B00-\u2BFF\uFE0E\uFE0F\u200D\u20E3]+")


def _sans_emoji(text: str) -> str:
    return " ".join(_EMOJI_RE.sub(" ", str(text or "")).split())


def _fit_text(draw: ImageDraw.ImageDraw, text: str, max_width: int, start_size: int, min_size: int = 26):
    size = start_size
    clean = _sans_emoji(text)
    while size > min_size:
        font = _font(size, bold=True)
        box = draw.textbbox((0, 0), clean, font=font)
        if box[2] - box[0] <= max_width:
            return clean, font
        size -= 2
    font = _font(min_size, bold=True)
    value = clean
    while value and draw.textbbox((0, 0), value + "…", font=font)[2] > max_width:
        value = value[:-1].rstrip()
    return (value + "…") if value != clean else clean, font


def _paste_avatar(canvas: Image.Image, avatar_bytes: bytes | None, name: str, anneau=(124, 92, 255)) -> None:
    size = 200
    x, y = (_SIZE[0] - size) // 2, 52
    # Dessiné en 4× puis réduit : ImageDraw ne lisse pas les cercles.
    ring = Image.new("RGBA", ((size + 16) * 4, (size + 16) * 4), (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse((0, 0, ring.width - 1, ring.height - 1), fill=(*anneau, 255))
    canvas.alpha_composite(ring.resize((size + 16, size + 16), Image.Resampling.LANCZOS), (x - 8, y - 8))

    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
            avatar = ImageOps.fit(avatar, (size, size), method=Image.Resampling.LANCZOS)
            mask = Image.new("L", (size * 4, size * 4), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
            mask = mask.resize((size, size), Image.Resampling.LANCZOS)
            canvas.paste(avatar, (x, y), mask)
            return
        except Exception:
            pass

    draw = ImageDraw.Draw(canvas)
    draw.ellipse((x, y, x + size, y + size), fill=(44, 46, 54, 255))
    initial = (str(name or "?").strip()[:1] or "?").upper()
    font = _font(88, bold=True)
    draw.text(
        (x + size / 2, y + size / 2),
        initial,
        font=font,
        fill=_TEXT,
        anchor="mm",
    )


def build_member_event_card(
    member: discord.Member,
    *,
    kind: str,
    background_bytes: bytes | None = None,
    background_preset: str | None = None,
    avatar_bytes: bytes | None = None,
    level: int | None = None,
    member_number: int | None = None,
    language: str = "fr",
) -> discord.File:
    """Carte centrée : avatar cerclé, gros titre, nom, puis une ligne de contexte."""
    kind = str(kind or "welcome").casefold()
    image = _neutral_background(background_bytes, background_preset)
    name = str(
        getattr(member, "display_name", None)
        or getattr(member, "name", None)
        or "Membre"
    ).strip()
    guild = getattr(member, "guild", None)
    server = str(getattr(guild, "name", None) or "le serveur").strip()

    _paste_avatar(image, avatar_bytes, name, _ANNEAUX.get(kind, _ANNEAUX["welcome"]))
    draw = ImageDraw.Draw(image, "RGBA")

    # Trois niveaux, donc trois tailles : ce qui se passe, QUI, et le contexte. La carte
    # doit toujours nommer la personne ; elle ne le faisait pas à ses débuts.
    english = str(language or "fr").casefold().startswith("en")
    if kind == "level":
        current_level = max(1, int(level or 1))
        libelle = f"LEVEL {current_level}" if english else f"NIVEAU {current_level}"
        detail = server
        filename = "sentrix_level_up.png"
    elif kind == "goodbye":
        libelle = "GOODBYE" if english else "AU REVOIR"
        detail = f"left {server}" if english else f"a quitté {server}"
        filename = "sentrix_goodbye.png"
    else:
        libelle = "WELCOME" if english else "BIENVENUE"
        if member_number:
            detail = f"Member #{member_number}" if english else f"Membre n°{member_number}"
        else:
            detail = f"joined {server}" if english else f"vient de rejoindre {server}"
        filename = "sentrix_welcome.png"

    for texte, y, taille, mini, couleur in (
        (libelle, 326, 76, 40, _TEXT), (name, 398, 50, 28, _TEXT), (detail, 456, 32, 22, _MUTED),
    ):
        texte, police = _fit_text(draw, texte, 1040, taille, mini)
        # Ombre portée : le texte reste lisible sur une image personnalisée claire.
        draw.text((_SIZE[0] / 2 + 2, y + 3), texte, font=police, fill=(0, 0, 0, 150), anchor="mm")
        draw.text((_SIZE[0] / 2, y), texte, font=police, fill=couleur, anchor="mm")

    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG")
    output.seek(0)
    return discord.File(output, filename=filename)


__all__ = [
    "build_member_event_card",
    "EVENT_BACKGROUND_PRESETS",
    "fetch_background_image",
    "read_member_avatar",
]

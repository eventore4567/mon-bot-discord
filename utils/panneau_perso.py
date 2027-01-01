"""Grand panneau écrit par un serveur (/embeds, règlement public).

01/01/2027 (captures « Server Rules » et « charte ») : image en haut, très gros titre,
traits de séparation, rubriques, bande de couleur et liens cliquables. Ce texte appartient
au serveur : aucune couche du bot (style, emojis, traduction) ne doit le réécrire.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

import discord

MAX_TEXTE = 4000  # limite Discord, tous les blocs de texte d'un message réunis
MAX_COMPOSANTS = 40  # par message, boutons et traits compris

_TRAIT = re.compile(r"(?m)^[ \t]*(?:-{3,}|_{3,}|—{2,}|─{3,})[ \t]*$")
_RUBRIQUE = re.compile(r"(?m)^#{2,3} ")
_NUMERO = re.compile(r"(?m)^(?:\*\*)?(\d{1,2}[ \t]*[.)][ \t]*[^\n]{1,80}?)(?:\*\*)?[ \t]*\n(?=[^\s\d#*>-])")


class EmbedPerso(discord.Embed):
    """Embed écrit par un serveur : les couches de style le laissent intact."""


class _Texte(discord.ui.TextDisplay):
    """Bloc de texte que les nettoyages de vues ne peuvent pas modifier."""

    @property
    def content(self) -> str:
        return self._contenu

    @content.setter
    def content(self, valeur: str) -> None:
        self.__dict__.setdefault("_contenu", valeur)

    def to_component_dict(self) -> dict[str, Any]:
        # utils/titres_discrets rapetisse les titres du bot ; celui du serveur reste grand.
        return {"type": self.type.value, "content": self._contenu}


class _Lien(discord.ui.Button):
    """Bouton de lien : le libellé et l'emoji choisis restent ceux du serveur."""

    label = property(discord.ui.Button.label.fget, lambda self, _valeur: None)
    emoji = property(discord.ui.Button.emoji.fget, lambda self, _valeur: None)


def lien(libelle: str, url: str, emoji: str | None = None) -> discord.ui.Button:
    return _Lien(label=libelle[:80], url=url, emoji=emoji or None, style=discord.ButtonStyle.link)


def rubriques_numerotees(texte: str) -> str:
    """« 1. Respect » suivi de son explication devient une rubrique en grand."""
    return _NUMERO.sub(r"### \1\n", texte)


def _blocs(texte: str) -> list[str]:
    """Le texte coupé à chaque ligne « --- » ; sans trait, l'introduction est séparée des rubriques."""
    if not _TRAIT.search(texte):
        premiere = _RUBRIQUE.search(texte)
        if premiere and texte[:premiere.start()].strip():
            return [texte[:premiere.start()].strip(), texte[premiere.start():].strip()]
    return [bloc.strip() for bloc in _TRAIT.split(texte) if bloc.strip()]


def panneau(
    *,
    titre: str | None = None,
    texte: str | None = None,
    champs: Iterable[tuple[str, str]] = (),
    image: str | None = None,
    vignette: str | None = None,
    couleur: int | discord.Colour | None = None,
    auteur: str | None = None,
    pied: str | None = None,
    boutons: Iterable[discord.ui.Button] = (),
    au_dessus: str | None = None,
) -> discord.ui.LayoutView | None:
    """Le panneau prêt à envoyer, ou ``None`` si Discord le refuserait (texte trop long)."""
    blocs = _blocs(texte or "")
    entete = "\n".join(filter(None, (auteur and f"**{auteur}**", titre and f"# {titre}")))
    if entete:
        # L'introduction reste sous le titre ; un texte qui commence par un trait ou une rubrique en est séparé.
        colle = blocs and not _TRAIT.match((texte or "").lstrip()) and not _RUBRIQUE.match(blocs[0])
        blocs[:1 if colle else 0] = [f"{entete}\n{blocs[0]}" if colle else entete]
    rubriques = "\n".join(f"### {nom}\n{valeur}" for nom, valeur in champs)
    if rubriques:
        blocs.append(rubriques)
    boutons = list(boutons)
    rangees = (len(boutons) + 4) // 5
    libres = MAX_COMPOSANTS - 1 - bool(au_dessus) - bool(image) - 2 * bool(vignette) - rangees - len(boutons)
    places = (libres + 1) // 2 - bool(pied)  # un trait entre deux blocs
    if len(blocs) > places > 0:
        blocs[places - 1:] = ["\n\n".join(blocs[places - 1:])]
    if pied:
        blocs.append(f"-# {pied}")
    if places < 1 or sum(map(len, blocs)) + len(au_dessus or "") > MAX_TEXTE or not (blocs or image):
        return None

    vue = discord.ui.LayoutView(timeout=None)
    if au_dessus:
        vue.add_item(_Texte(au_dessus))
    boite = discord.ui.Container(accent_colour=couleur)
    boite._sentrix_liseré_voulu = True  # la bande de couleur est un choix du serveur
    boite._sentrix_texte_du_serveur = True  # jamais envoyé au traducteur automatique
    if image:
        boite.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(image)))
    for index, bloc in enumerate(blocs):
        if index:
            boite.add_item(discord.ui.Separator())
        if vignette and not index:
            boite.add_item(discord.ui.Section(_Texte(bloc), accessory=discord.ui.Thumbnail(vignette)))
        else:
            boite.add_item(_Texte(bloc))
    for debut in range(0, len(boutons), 5):
        boite.add_item(discord.ui.ActionRow(*boutons[debut:debut + 5]))
    vue.add_item(boite)
    return vue


def a_des_actions(message: Any) -> bool:
    """Le message porte un bouton ou un menu qui agit (règlement, tickets…), pas seulement des liens."""
    pile = list(getattr(message, "components", None) or ())
    while pile:
        c = pile.pop()
        if getattr(c, "custom_id", None):
            return True
        pile.extend(getattr(c, "children", None) or ())
        if getattr(c, "accessory", None) is not None:
            pile.append(c.accessory)
    return False


def _stable(media: Any) -> str | None:
    """Lien d'un fichier Discord sans sa signature, qui expire ; les autres liens restent entiers."""
    url = getattr(media, "url", None)
    return url.split("?", 1)[0] if url and re.match(r"https://(cdn|media)\.discordapp\.", url) else url


def relire(message: Any) -> dict[str, Any] | None:
    """Contenu d'un grand panneau déjà envoyé, pour pouvoir le modifier. ``None`` si ce n'en est pas un."""
    composants = list(getattr(message, "components", None) or ())
    boite = next((c for c in composants if isinstance(c, discord.components.Container)), None)
    if boite is None:
        return None
    lu: dict[str, Any] = {
        "content": "\n".join(c.content for c in composants if isinstance(c, discord.components.TextDisplay)) or None,
        "colour": boite.accent_colour.value if boite.accent_colour else None,
        "buttons": [], "title": None, "footer_text": None, "image_url": None, "thumbnail_url": None,
    }
    blocs: list[str] = []
    for c in boite.children:
        if isinstance(c, discord.components.MediaGalleryComponent):
            lu["image_url"] = _stable(c.items[0].media) if c.items else None
        elif isinstance(c, discord.components.SectionComponent):
            blocs.extend(t.content for t in c.children)
            lu["thumbnail_url"] = _stable(getattr(c.accessory, "media", None))
        elif isinstance(c, discord.components.TextDisplay):
            blocs.append(c.content)
        elif isinstance(c, discord.components.ActionRow):
            lu["buttons"] += [
                {"label": b.label or "", "emoji": str(b.emoji) if b.emoji else None, "url": b.url, "style": "link"}
                for b in c.children if getattr(b, "url", None)
            ]
    if blocs and blocs[-1].startswith("-# ") and "\n" not in blocs[-1]:
        lu["footer_text"] = blocs.pop()[3:]
    texte = "\n---\n".join(blocs)
    grand = re.match(r"# ([^\n]{1,256})(?:\n|$)", texte)
    if grand:
        lu["title"], texte = grand[1], texte[grand.end():]
    lu["description"] = texte or None
    return lu


__all__ = ["EmbedPerso", "a_des_actions", "lien", "panneau", "relire", "rubriques_numerotees"]

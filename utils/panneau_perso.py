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
MARQUE = 20270101  # « id » du cadre : reconnaît nos panneaux parmi les messages du bot
MARQUE_CHAMPS = MARQUE * 10  # le bloc des champs, pour les rouvrir un par un ; loin des id que Discord numérote
MARQUE_PIED = MARQUE_CHAMPS + 1
MARQUE_TEXTE_FINAL = MARQUE_CHAMPS + 2
FIN_CHAMP = "\u2063\n"  # caractère invisible : un « ### » écrit dans un champ n'en crée pas un autre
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
        return {"type": self.type.value, "content": self._contenu, **({"id": self.id} if self.id else {})}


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
    rubriques = FIN_CHAMP.join(f"### {nom}\n{valeur}" for nom, valeur in champs)
    boutons = list(boutons)
    rangees = (len(boutons) + 4) // 5
    libres = MAX_COMPOSANTS - 1 - bool(au_dessus) - bool(image) - 2 * bool(vignette) - rangees - len(boutons)
    places = (libres + 1) // 2 - bool(pied) - bool(rubriques)  # un trait entre deux blocs
    if len(blocs) > places > 0:
        blocs[places - 1:] = ["\n\n".join(blocs[places - 1:])]
    if rubriques:
        blocs.append(rubriques)
    if pied:
        blocs.append(f"-# {pied}")
    if places < 1 or sum(map(len, blocs)) + len(au_dessus or "") > MAX_TEXTE or not (blocs or image):
        return None

    vue = discord.ui.LayoutView(timeout=None)
    if au_dessus:
        vue.add_item(_Texte(au_dessus))
    boite = discord.ui.Container(accent_colour=couleur, id=MARQUE)
    boite._sentrix_liseré_voulu = True  # la bande de couleur est un choix du serveur
    boite._sentrix_texte_du_serveur = True  # jamais envoyé au traducteur automatique
    if image:
        boite.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(image)))
    for index, bloc in enumerate(blocs):
        if index:
            boite.add_item(discord.ui.Separator())
        identifiant = MARQUE_CHAMPS if bloc is rubriques else None
        if pied and index == len(blocs) - 1:
            identifiant = MARQUE_PIED
        elif not pied and index == len(blocs) - 1 - bool(rubriques):
            if identifiant is None and bloc.startswith("-# ") and "\n" not in bloc:
                # Ne pas confondre une note écrite dans la description et le pied.
                identifiant = MARQUE_TEXTE_FINAL
        bloc = _Texte(bloc, id=identifiant)
        if vignette and not index:
            boite.add_item(discord.ui.Section(bloc, accessory=discord.ui.Thumbnail(vignette)))
        else:
            boite.add_item(bloc)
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


def relire(message: Any) -> dict[str, Any] | None:
    """Contenu d'un grand panneau déjà envoyé, pour pouvoir le modifier. ``None`` si ce n'en est pas un
    (un journal ou un autre panneau de SentriX ne s'édite pas ici)."""
    composants = list(getattr(message, "components", None) or ())
    boite = next((c for c in composants if isinstance(c, discord.components.Container) and c.id == MARQUE), None)
    if boite is None:
        return None
    lu: dict[str, Any] = {
        "content": "\n".join(c.content for c in composants if isinstance(c, discord.components.TextDisplay)) or None,
        "colour": boite.accent_colour.value if boite.accent_colour else None,
        "buttons": [], "fields": [], "title": None, "footer_text": None, "image_url": None, "thumbnail_url": None,
    }
    blocs: list[str] = []
    fin_marquee = False

    def noter(bloc: Any) -> None:
        nonlocal fin_marquee
        if bloc.id == MARQUE_PIED:
            lu["footer_text"] = bloc.content.removeprefix("-# ")
            fin_marquee = True
            return
        if bloc.id == MARQUE_TEXTE_FINAL:
            fin_marquee = True
        if bloc.id != MARQUE_CHAMPS:
            blocs.append(bloc.content)
            return
        for champ in bloc.content.split(FIN_CHAMP):
            nom, _, valeur = champ.removeprefix("### ").partition("\n")
            lu["fields"].append({"name": nom, "value": valeur, "inline": False})

    for c in boite.children:
        if isinstance(c, discord.components.MediaGalleryComponent):
            lu["image_url"] = c.items[0].media.url if c.items else None
        elif isinstance(c, discord.components.SectionComponent):
            for t in c.children:
                noter(t)
            lu["thumbnail_url"] = getattr(getattr(c.accessory, "media", None), "url", None)
        elif isinstance(c, discord.components.TextDisplay):
            noter(c)
        elif isinstance(c, discord.components.ActionRow):
            lu["buttons"] += [
                {"label": b.label or "", "emoji": str(b.emoji) if b.emoji else None, "url": b.url, "style": "link"}
                for b in c.children if getattr(b, "url", None)
            ]
    if not fin_marquee and blocs and blocs[-1].startswith("-# ") and "\n" not in blocs[-1]:
        lu["footer_text"] = blocs.pop()[3:]
    texte = "\n---\n".join(blocs)
    grand = re.match(r"(?:\*\*([^\n]{1,256})\*\*\n)?# ([^\n]{1,256})(?:\n|$)", texte)
    if grand:
        lu["author_name"], lu["title"], texte = grand[1], grand[2], texte[grand.end():]
    lu["description"] = texte or None
    return lu


__all__ = ["EmbedPerso", "a_des_actions", "lien", "panneau", "relire", "rubriques_numerotees"]

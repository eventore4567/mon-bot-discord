"""Graphique de la fiche /stats : messages et vocal par jour, sur 14 jours."""
from __future__ import annotations

import io
import math
from datetime import date
from typing import Sequence

from PIL import Image, ImageDraw

from utils.member_event_cards import _font

_FOND = (23, 24, 28)
_TEXTE = (240, 241, 244)
_DISCRET = (160, 164, 173)
_GRILLE = (48, 50, 57)
# Une couleur par mesure ; les jours hors de la période choisie sont assombris.
_COULEURS = ((57, 135, 229), (25, 158, 112))
_LARGEUR, _HAUTEUR = 1000, 230


def _duree(secondes: int) -> str:
    minutes = secondes // 60
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"


def _haut_d_axe(maximum: int) -> int:
    """Prochaine valeur ronde (1, 2 ou 5 × 10^n)."""
    if maximum <= 1:
        return 1
    base = 10 ** int(math.log10(maximum))
    return next(base * m for m in (1, 2, 5, 10) if base * m >= maximum)


def dessiner(jours: Sequence[tuple[date, int, int]], periode: int, mesures: Sequence[int] = (0, 1),
             anglais: bool = False) -> bytes:
    """PNG. ``jours`` = (date, messages, secondes) ; un graphique par mesure, jamais deux échelles."""
    image = Image.new("RGB", (_LARGEUR, _HAUTEUR * len(mesures) + 20), _FOND)
    d = ImageDraw.Draw(image)
    petit, gras = _font(20), _font(24, bold=True)
    gauche, droite = 110, _LARGEUR - 30
    pas = (droite - gauche) / len(jours)
    for rang, mesure in enumerate(mesures):
        haut = 20 + rang * _HAUTEUR
        sommet, base = haut + 50, haut + 175
        couleur = _COULEURS[mesure]
        eteint = tuple((c + 2 * f) // 3 for c, f in zip(couleur, _FOND))
        titres = ("Messages per day", "Voice per day") if anglais else ("Messages par jour", "Vocal par jour")
        d.text((30, haut), titres[mesure], font=gras, fill=_TEXTE)
        valeurs = [j[1 + mesure] for j in jours]
        if not any(valeurs):
            d.text((_LARGEUR / 2, (sommet + base) / 2), "No activity recorded" if anglais else "Aucune activité enregistrée", font=petit, fill=_DISCRET, anchor="mm")
        else:
            unite = (3600 if max(valeurs) > 3600 else 60) if mesure else 1
            axe = _haut_d_axe(math.ceil(max(valeurs) / unite)) * unite
            for part in (1, 0):
                y = base - (base - sommet) * part
                etiquette = _duree(axe * part) if mesure else f"{axe * part:,}".replace(",", " ")
                d.line((gauche, y, droite, y), fill=_GRILLE, width=1)
                d.text((gauche - 10, y), etiquette if part else "0", font=petit, fill=_DISCRET, anchor="rm")
            record = max(range(len(valeurs)), key=lambda i: valeurs[i])
            for i, valeur in enumerate(valeurs):
                if not valeur:
                    continue
                x = gauche + pas * i + pas * 0.22
                y = min(base - 4, base - (base - sommet) * valeur / axe)
                d.rounded_rectangle((x, y, x + pas * 0.56, base), 4, corners=(True, True, False, False),
                                    fill=couleur if i >= len(jours) - periode else eteint)
                if i == record:
                    texte = _duree(valeur) if mesure else f"{valeur:,}".replace(",", " ")
                    d.text((x + pas * 0.28, y - 4), texte, font=petit, fill=_TEXTE, anchor="mb")
        for i in range(len(jours) - 1, -1, -2):
            d.text((gauche + pas * (i + 0.5), base + 8), f"{jours[i][0]:%d/%m}", font=petit, fill=_DISCRET, anchor="mt")
    sortie = io.BytesIO()
    image.save(sortie, "PNG", optimize=True)
    return sortie.getvalue()

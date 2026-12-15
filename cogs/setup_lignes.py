"""Présentation sobre des pages intérieures de /setup (15/12/2026).

Demande : « trop de menus », « le haut de page », « trop de texte ». Une seule
passe, appliquée après la construction de chaque page intérieure :

- en-tête : la bande fine, un titre simple et son état (« ## Musique / -# Activé »), sans
  paragraphe d'explication ;
- chaque réglage « **Nom** » suivi de menus devient UNE ligne avec un bouton
  « Modifier » ; ses menus n'apparaissent que quand on l'ouvre, un à la fois ;
- les petites lignes grises d'explication isolées sont retirées.

Les avertissements (⚠️) sont toujours gardés. La passe est idempotente : une
page déjà transformée ne change pas.
"""
from __future__ import annotations

import re

import discord

_SELECTS = (discord.ui.Select, discord.ui.ChannelSelect, discord.ui.RoleSelect,
            discord.ui.UserSelect, discord.ui.MentionableSelect)
_EMOJI_DEBUT = re.compile(r"^(?:<a?:\w+:\d+>|[^\w\s«(]+)\s*")
_NOM = re.compile(r"^\*\*(.+?)\*\*$")


def _anglais(vue) -> bool:
    return bool(getattr(vue, "_lignes_en", False))


def _entete(texte: str) -> str | None:
    """« # 🎵 Musique\\nlong texte\\n-# Activé » → « ## Musique\\n-# Activé »."""
    lignes = texte.splitlines()
    if not lignes or not lignes[0].startswith("#") or lignes[0].startswith("-#"):
        return None
    titre = _EMOJI_DEBUT.sub("", lignes[0].lstrip("#").strip()).strip()
    # Une ligne en gras porte une donnée (ex. la sauvegarde à supprimer) : gardée.
    garde = [l for l in lignes[1:] if l.startswith(("-# ", "**")) or "⚠️" in l]
    return "\n".join([f"## {titre}", *garde])


def _est_menu(item) -> bool:
    return isinstance(item, discord.ui.ActionRow) and any(isinstance(c, _SELECTS) for c in item.children)


def _ligne(vue, texte: str, cle: str, ouverte, contenu: list) -> list:
    """Une ligne « Nom … [Modifier] » ; ``contenu`` n'est affiché qu'ouvert."""
    ouvert = ouverte == cle
    bouton = discord.ui.Button(
        label=("Done" if ouvert else "Edit") if _anglais(vue) else ("Terminé" if ouvert else "Modifier"),
        style=discord.ButtonStyle.primary if ouvert else discord.ButtonStyle.secondary,
    )

    async def basculer(interaction, _cle=cle, _ouvert=ouvert):
        vue._edition = None if _ouvert else (getattr(vue, "page", None), _cle)
        await vue.refresh(interaction)

    bouton.callback = basculer
    lignes = [discord.ui.Section(discord.ui.TextDisplay(texte), accessory=bouton)]
    if ouvert:
        for rangee in contenu:
            for menu in rangee.children:
                _fermer_apres(vue, menu)
        lignes.extend(contenu)
    return lignes


def _texte(item) -> str:
    if isinstance(item, discord.ui.TextDisplay):
        return item.content
    if isinstance(item, discord.ui.Section) and item.children:
        return getattr(item.children[0], "content", "") or ""
    return ""


def appliquer(vue, conteneur: discord.ui.Container) -> None:
    """Réécrit ``conteneur`` sur place. ``vue`` porte l'état d'édition et ``refresh``."""
    page = getattr(vue, "page", None)
    edition = getattr(vue, "_edition", None)
    ouverte = edition[1] if isinstance(edition, tuple) and edition[0] == page else None
    enfants = list(conteneur.children)
    nouveaux: list[discord.ui.Item] = []
    # Un menu seul sur la page EST la page (ex. « Configurer une protection ») :
    # le cacher derrière « Modifier » ajouterait un clic pour rien.
    menu_seul = sum(1 for k, e in enumerate(enfants) if _est_menu(e) and not (k and _est_menu(enfants[k - 1]))) == 1
    entete_fait = False
    i = 0
    while i < len(enfants):
        item = enfants[i]
        accessoire = getattr(item, "accessory", None) if isinstance(item, discord.ui.Section) else None
        # En-tête : titre simple et état ; une vignette part, un bouton reste.
        if not entete_fait and isinstance(item, (discord.ui.TextDisplay, discord.ui.Section)):
            simple = _entete(_texte(item))
            if simple is not None:
                entete_fait = True
                if accessoire is None or isinstance(accessoire, discord.ui.Thumbnail):
                    nouveaux.append(discord.ui.TextDisplay(simple))
                else:
                    nouveaux.append(discord.ui.Section(discord.ui.TextDisplay(simple), accessory=accessoire))
                i += 1
                continue
        # Petite ligne d'explication isolée : retirée (pas un avertissement).
        if isinstance(item, discord.ui.TextDisplay) and all(
            l.startswith("-# ") for l in item.content.splitlines()
        ) and "⚠️" not in item.content:
            i += 1
            continue
        j = i + 1
        menus = []
        while j < len(enfants) and _est_menu(enfants[j]):
            menus.append(enfants[j])
            j += 1
        texte = _texte(item)
        nom = _NOM.match(texte.splitlines()[0]) if texte else None
        deja = getattr(accessoire, "label", None) in {"Modifier", "Terminé", "Edit", "Done"}
        if menus and nom and not deja and not isinstance(accessoire, discord.ui.Thumbnail):
            # Réglage suivi de menus : une ligne « Modifier ». Son bouton
            # d'origine (ex. Activer) passe avec les menus, dans la ligne ouverte.
            contenu = ([discord.ui.ActionRow(accessoire)] if accessoire is not None else []) + menus
            nouveaux.extend(_ligne(vue, texte, nom.group(1), ouverte, contenu))
            i = j
            continue
        if _est_menu(item) and not menu_seul:
            # Menu sans titre au-dessus : la ligne prend le texte du menu.
            menus = [item] + menus
            libelle = next((str(c.placeholder) for c in item.children if getattr(c, "placeholder", None)), "Réglage")
            nouveaux.extend(_ligne(vue, f"**{libelle}**", libelle, ouverte, menus))
            i = j
            continue
        nouveaux.append(item)
        i += 1
    # La bande fine en tête donne au message la largeur de l'accueil (15/12/2026).
    if not any(isinstance(e, discord.ui.MediaGallery) for e in nouveaux):
        from cogs.setup_components_v73 import entete_banniere

        bande = entete_banniere()
        if bande is not None:
            nouveaux.insert(0, bande)
    for item in enfants:
        conteneur.remove_item(item)
    for item in nouveaux:
        conteneur.add_item(item)


def _fermer_apres(vue, menu) -> None:
    """Un choix fait dans le menu referme la ligne, puis fait l'action d'origine."""
    if not isinstance(menu, _SELECTS) or getattr(menu, "_ligne_fermante", False):
        return
    origine = menu.callback

    async def choisir(interaction):
        vue._edition = None
        return await origine(interaction)

    menu.callback = choisir
    menu._ligne_fermante = True

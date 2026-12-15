"""Pages intérieures de /setup sobres (15/12/2026) : « trop de menus, le haut de
page, trop de texte ». Une ligne par réglage, ses menus derrière « Modifier »."""
import asyncio
from types import SimpleNamespace

import discord

from cogs import setup_lignes


def _page(vue):
    box = discord.ui.Container()
    box.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem("attachment://banniere.png")))
    box.add_item(discord.ui.TextDisplay("# 🎵 Musique\nUn long paragraphe d'explication.\n-# Activé"))
    box.add_item(discord.ui.TextDisplay("-# Petite explication grise."))
    box.add_item(discord.ui.TextDisplay("**Vocal musique**\n-# Non configuré"))
    menu = discord.ui.ChannelSelect(placeholder="Choisir le vocal musique")
    choisi = []

    async def origine(interaction):
        choisi.append(vue._edition)

    menu.callback = origine
    box.add_item(discord.ui.ActionRow(menu))
    setup_lignes.appliquer(vue, box)
    return box, menu, choisi


def test_une_ligne_par_reglage_et_menu_derriere_modifier():
    rafraichis = []

    async def refresh(interaction):
        rafraichis.append(vue._edition)

    vue = SimpleNamespace(page="music", _edition=None, refresh=refresh)
    box, menu, _ = _page(vue)
    enfants = list(box.children)
    textes = [c.content for c in box.walk_children() if isinstance(c, discord.ui.TextDisplay)]
    assert not any(isinstance(c, discord.ui.MediaGallery) for c in enfants)
    assert textes[0] == "## Musique\n-# Activé"
    assert "-# Petite explication grise." not in textes
    assert menu not in list(box.walk_children())
    ligne = enfants[-1]
    assert isinstance(ligne, discord.ui.Section) and ligne.accessory.label == "Modifier"

    # « Modifier » ouvre la ligne ; la page reconstruite montre alors le menu.
    asyncio.run(ligne.accessory.callback(None))
    assert vue._edition == ("music", "Vocal musique") and rafraichis
    box, menu, choisi = _page(vue)
    assert menu in list(box.walk_children())
    assert any(getattr(c, "label", None) == "Terminé" for c in box.walk_children())

    # Choisir dans le menu referme la ligne avant l'action d'origine.
    asyncio.run(menu.callback(None))
    assert choisi == [None] and vue._edition is None

    # Une autre page n'hérite pas de la ligne ouverte.
    vue._edition = ("roles", "Vocal musique")
    box, menu, _ = _page(vue)
    assert menu not in list(box.walk_children())


def test_entete_garde_les_donnees_en_gras():
    # Revue Codex (15/12/2026) : la confirmation de suppression perdait le nom
    # de la sauvegarde visée. Une ligne en gras est une donnée, pas une explication.
    texte = "## Supprimer cette sauvegarde ?\n**Avant mise à jour** · #12\nSeul cet instantané sera supprimé."
    assert setup_lignes._entete(texte) == "## Supprimer cette sauvegarde ?\n**Avant mise à jour** · #12"


def test_modifier_dans_une_sous_vue_ne_reconstruit_pas_l_hote():
    # Revue Codex (15/12/2026) : Bienvenue intégré à /setup reconstruisait /setup
    # au clic sur « Modifier » et perdait ses options d'affichage.
    from cogs.complete_setup_common import CompleteView

    appels = []

    async def scenario():
        vue = CompleteView(SimpleNamespace(), SimpleNamespace(id=1), 1)

        async def refresh_vue(interaction):
            appels.append("vue")

        async def refresh_hote(interaction):
            appels.append("hote")

        async def autorise(interaction):
            return True

        vue.refresh = refresh_vue
        vue.interaction_check = autorise
        vue._hote = SimpleNamespace(page="welcome", _edition=None, refresh=refresh_hote)
        box = discord.ui.Container()
        box.add_item(discord.ui.TextDisplay("**Apparence**"))
        box.add_item(discord.ui.ActionRow(discord.ui.Select(placeholder="Format", options=[discord.SelectOption(label="a")])))
        vue.finish(box)
        modifier = next(c for c in box.walk_children() if getattr(c, "label", None) == "Modifier")
        await modifier.callback(SimpleNamespace(user=SimpleNamespace(id=1)))
        return vue

    vue = asyncio.run(scenario())
    assert appels == ["vue"] and vue._edition[1] == "Apparence"

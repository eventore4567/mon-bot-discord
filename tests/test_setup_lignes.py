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
    # 15/12/2026 (retour en jeu) : la bande fine reste en tête, elle donne au
    # message la même largeur que l'accueil.
    assert isinstance(enfants[0], discord.ui.MediaGallery)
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


def test_page_sans_bande_la_recoit_en_tete():
    # Retour en jeu (15/12/2026) : sans la bande, Bienvenue était plus étroite que l'accueil.
    from cogs.setup_components_v73 import entete_banniere

    vue = SimpleNamespace(page="welcome", _edition=None, refresh=None)
    box = discord.ui.Container()
    box.add_item(discord.ui.TextDisplay("## Bienvenue\n-# Activé"))
    setup_lignes.appliquer(vue, box)
    premier = list(box.children)[0]
    if entete_banniere() is None:
        assert isinstance(premier, discord.ui.TextDisplay)
    else:
        assert isinstance(premier, discord.ui.MediaGallery)
        assert str(premier.items[0].media.url).startswith("attachment://")


def test_sous_vue_joint_la_bande_quand_elle_se_reaffiche():
    # La bande référence « attachment://… » : la réédition doit joindre le fichier,
    # sinon Discord refuse le message entier.
    from cogs.complete_setup_common import CompleteView
    from cogs.setup_components_v73 import entete_banniere

    if entete_banniere() is None:
        return
    envoye = {}

    async def scenario():
        vue = CompleteView(SimpleNamespace(), SimpleNamespace(id=1), 1)
        box = discord.ui.Container()
        box.add_item(discord.ui.TextDisplay("## Bienvenue"))

        async def build():
            vue.clear_items()
            vue.finish(box)
            vue.add_item(box)

        async def edit(**kw):
            envoye.update(kw)

        vue.build = build
        reponse = SimpleNamespace(is_done=lambda: True)
        await vue.refresh(SimpleNamespace(response=reponse, edit_original_response=edit))

    asyncio.run(scenario())
    assert len(envoye["attachments"]) == 1


def test_ouvrir_un_centre_depuis_setup_joint_la_bande():
    # Revue Codex (16/12/2026) : l'ouverture d'un centre (sauvegardes, bienvenue,
    # sécurité) depuis /setup vidait les pièces jointes alors que la vue affiche
    # la bande : galerie sans image, message refusé par Discord.
    from unittest.mock import AsyncMock, patch

    import sentrix_setup_v116 as setup
    from cogs.complete_backup_setup import BackupSetupView
    from cogs.setup_components_v73 import entete_banniere

    if entete_banniere() is None:
        return

    async def build(self):
        box = discord.ui.Container()
        box.add_item(discord.ui.TextDisplay("## Sauvegardes"))
        self.finish(box)
        self.add_item(box)
        return self

    interaction = SimpleNamespace(
        guild=SimpleNamespace(id=1),
        user=SimpleNamespace(id=42, guild_permissions=SimpleNamespace(administrator=True)),
        response=SimpleNamespace(defer=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
    owner = SimpleNamespace(bot=SimpleNamespace(), _v116_module="security", _v116_section="backups")
    with patch.object(BackupSetupView, "build", build):
        asyncio.run(setup._run_action(owner, interaction))
    assert len(interaction.edit_original_response.call_args.kwargs["attachments"]) == 1

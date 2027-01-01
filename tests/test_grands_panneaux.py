"""01/01/2027 (captures « Server Rules » et « charte ») : /embeds et le règlement en grand.

Image du serveur en haut, très gros titre, trait, rubriques, bande de couleur, liens
cliquables — et rien de ce que le serveur écrit n'est réécrit par le bot.
"""
import asyncio
import io
import json
import os
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from cogs import language_runtime, verify_setup_interactive_v78 as rules  # noqa: E402
from cogs.command_no_emoji_runtime import clean_embed  # noqa: E402
from cogs.embed_builder import EmbedDraft  # noqa: E402
from database.db import Database  # noqa: E402
from utils import command_style_v2, embeds, images_perso, premium_style  # noqa: E402
from utils import titres_discrets  # noqa: E402,F401 — actif en production
from utils.panneau_perso import EmbedPerso, lien, panneau, relire  # noqa: E402

LIEN = "https://cdn.discordapp.com/ephemeral-attachments/1/2/moi.png"


@pytest.fixture
def db(tmp_path):
    base = Database(str(tmp_path / "t.db"))
    boucle = asyncio.new_event_loop()
    boucle.run_until_complete(base.connect())
    base.jouer = boucle.run_until_complete
    yield base
    boucle.run_until_complete(base.close())
    boucle.close()


def _brouillon():
    d = EmbedDraft()
    d.title, d.colour, d.content = "📋 Serveur", 0xFF0000, "Bonjour <@123456789012345678>"
    d.description = "Lisez ceci 😀\n### Respect\nVoir [le site](https://a.b)"
    d.buttons = [{"label": "🔥 Serveur", "url": "https://a.b", "emoji": "🔥"}]
    return d


def _png(taille=(3000, 600)):
    sortie = io.BytesIO()
    Image.new("RGB", taille, "red").save(sortie, format="PNG")
    return sortie.getvalue()


def _envoyee(url=LIEN, data=None):
    data = data or _png()

    async def read():
        return data

    return SimpleNamespace(url=url + "?ex=1&hm=2", size=len(data), filename="moi.png", read=read)


def _tout(vue):
    return json.dumps(vue.to_components(), ensure_ascii=False)


def test_le_grand_panneau_a_le_rendu_demande(db):
    d = _brouillon()
    d.image_url = "https://a.b/haut.png"
    dessus, boite = db.jouer(d.charge(db, 1))["view"].to_components()
    assert dessus["content"].startswith("Bonjour")
    assert boite["accent_color"] == 0xFF0000
    image, titre, trait, rubrique, liens = boite["components"]
    assert image["items"][0]["media"]["url"] == "https://a.b/haut.png"
    assert titre["content"] == "# 📋 Serveur\nLisez ceci 😀"   # « # » : pas ramené à « ### »
    assert trait["type"] == 14
    assert rubrique["content"] == "### Respect\nVoir [le site](https://a.b)"
    assert liens["components"][0]["label"] == "🔥 Serveur"


def test_aucune_couche_du_bot_ne_reecrit_le_texte_du_serveur(db):
    vue = db.jouer(_brouillon().charge(db, 1))["view"]
    avant = _tout(vue)
    embeds.clean_view(vue)
    command_style_v2.style_view(vue)
    premium_style.style_view(vue)
    language_runtime.translate_view_in_place(vue)
    assert _tout(vue) == avant

    embed = EmbedPerso(title="😀 Serveur", description="Membre", colour=0xFF0000)
    avant = embed.to_dict()
    embed = clean_embed(premium_style.style_embed(embed))
    assert language_runtime.translate_embed_in_place(embed).to_dict() == avant


def test_un_texte_trop_long_garde_l_ancien_format(db):
    d = _brouillon()
    d.description = "x" * 4000
    charge = db.jouer(d.charge(db, 1))
    assert charge["embed"].description == "x" * 4000 and charge["content"].startswith("Bonjour")


def test_beaucoup_de_traits_restent_sous_la_limite_de_composants():
    texte = "\n---\n".join("abc" for _ in range(200))
    for nombre in (0, 1, 25):
        vue = panneau(
            titre="T", texte=texte, image="https://a.b/i.png", vignette="https://a.b/v.png", pied="P", au_dessus="A",
            boutons=[lien("L", "https://a.b") for _ in range(nombre)],
        )
        assert vue._total_children <= 40 and str(vue.to_components()).count("abc") == 200


def test_l_image_envoyee_survit_a_l_expiration_de_son_lien(db):
    url = db.jouer(images_perso.enregistrer(db, 1, _envoyee()))
    assert url == LIEN
    d = _brouillon()
    d.image_url = url
    charge = db.jouer(d.charge(db, 1))
    assert [f.filename for f in charge["files"]] == ["image.webp"]
    assert Image.open(charge["files"][0].fp).width == 1600
    assert "attachment://image.webp" in _tout(charge["view"])
    # Un autre serveur n'y a pas accès.
    assert "files" not in db.jouer(d.charge(db, 2))


def test_une_image_oubliee_part_mais_pas_celle_d_un_modele(db):
    db.jouer(images_perso.enregistrer(db, 1, _envoyee(LIEN)))
    db.jouer(images_perso.enregistrer(db, 1, _envoyee(LIEN + "2")))
    db.jouer(db.execute("UPDATE panneau_images SET updated_at=0"))
    db.jouer(db.execute("INSERT INTO embed_templates (guild_id,name,image_url) VALUES (1,'m',?)", (LIEN,)))
    db.jouer(images_perso.enregistrer(db, 1, _envoyee(LIEN + "3")))
    restantes = {r["url"] for r in db.jouer(db.fetchall("SELECT url FROM panneau_images"))}
    assert restantes == {LIEN, LIEN + "3"}


def test_un_fichier_qui_n_est_pas_une_image_est_refuse(db):
    with pytest.raises(ValueError):
        db.jouer(images_perso.enregistrer(db, 1, _envoyee(data=b"<html>")))


def _publie(vue, attachments=()):
    """Le message tel que Discord le rendrait."""
    etat = None
    moi = SimpleNamespace(id=9)
    return SimpleNamespace(
        components=[discord.components._component_factory(c, etat) for c in vue.to_components()],
        attachments=list(attachments), embeds=[], content="", flags=SimpleNamespace(components_v2=True),
        author=moi, guild=SimpleNamespace(me=moi),
    )


def test_un_grand_panneau_envoye_se_relit_et_se_modifie_sans_perdre_son_image(db):
    d = _brouillon()
    jointe = SimpleNamespace(url="https://cdn.discordapp.com/attachments/1/2/image.webp?ex=9", filename="image.webp")
    d.image_url = jointe.url
    message = _publie(db.jouer(d.charge(db, 1))["view"], [jointe])
    relu = EmbedDraft.from_message(message)
    assert (relu.title, relu.colour, relu.content) == (d.title, d.colour, d.content)
    assert relu.buttons[0]["url"] == "https://a.b"
    edition = db.jouer(relu.charge(db, 1, message))
    assert edition["attachments"] == [jointe] and edition["embeds"] == [] and edition["content"] is None
    assert "attachment://image.webp" in _tout(edition["view"])
    relu.image_url = None
    assert db.jouer(relu.charge(db, 1, message))["attachments"] == []


def test_le_reglement_ne_s_ouvre_pas_dans_l_editeur_d_embeds(db):
    vue, _ = db.jouer(rules.panneau_public(_bot(db), SimpleNamespace(id=1), "Respect", ""))
    message = _publie(vue)
    assert rules._is_rules_panel(message)            # le doublon reste détecté en grand format
    assert EmbedDraft.from_message(message) is None  # son bouton serait perdu
    assert relire(message)["title"]


def _bot(db, guild=None):
    return SimpleNamespace(db=db, get_cog=lambda _n: None, get_guild=lambda _i: guild, guild_language_cache={})


def test_le_reglement_numerote_passe_en_rubriques(db):
    vue, _ = db.jouer(rules.panneau_public(
        _bot(db), SimpleNamespace(id=1), "1. Respect\nSoyez cool.\n2) Pub\nInterdite.", "https://a.b/r.png"))
    texte = _tout(vue)
    assert "# Règlement du serveur" in texte and "### 1. Respect" in texte and "### 2) Pub" in texte
    assert "https://a.b/r.png" in texte and "verify_panel_btn" in texte


def test_le_plus_long_reglement_reste_publiable(db):
    vue, _ = db.jouer(rules.panneau_public(_bot(db), SimpleNamespace(id=1), "1. a\nb\n" * 487 + "x" * 491, ""))
    assert vue is not None


def test_les_reglements_deja_publies_sont_refaits_une_seule_fois(db, monkeypatch):
    editions = []
    bouton = SimpleNamespace(custom_id="verify_panel_btn")
    message = SimpleNamespace(
        flags=SimpleNamespace(components_v2=False),
        components=[SimpleNamespace(custom_id=None, children=[bouton])],
        author=SimpleNamespace(id=9), guild=SimpleNamespace(me=SimpleNamespace(id=9)),
    )

    async def edit(**kwargs):
        editions.append(kwargs)
        message.flags.components_v2 = True

    async def fetch(_i):
        return message

    async def pause(_s):
        pass

    message.edit = edit
    salon = discord.TextChannel.__new__(discord.TextChannel)
    monkeypatch.setattr(discord.TextChannel, "fetch_message", lambda self, i: fetch(i))
    monkeypatch.setattr(rules.asyncio, "sleep", pause)
    guild = SimpleNamespace(id=1, get_channel=lambda _i: salon)
    bot = _bot(db, guild)
    db.jouer(db.set_guild_config(1, "verification_channel", 10))
    db.jouer(db.execute(rules._SCHEMA))
    db.jouer(db.execute(
        "INSERT INTO dashboard_verification_panels (guild_id,rules_text,message_id,updated_at) VALUES (1,'Respect',5,0)"))
    assert db.jouer(rules.rafraichir_reglements(bot)) == 1
    assert db.jouer(rules.rafraichir_reglements(bot)) == 0
    assert len(editions) == 1 and editions[0]["embeds"] == []
    assert not editions[0]["allowed_mentions"].everyone


def test_une_image_s_envoie_depuis_l_appareil_dans_embeds(db):
    """Le formulaire installé par media_upload_runtime ne l'est jamais en production :
    il fallait coller un lien."""
    from cogs.embed_builder import EmbedBuilderView, EmbedImagesModal

    async def jouer():
        vue = EmbedBuilderView(SimpleNamespace(bot=SimpleNamespace(db=db)), EmbedDraft(), 5)
        refaits, reponses = [], []

        async def rien(*args, **kwargs):
            reponses.append(kwargs)

        async def refresh(_i):
            refaits.append(1)

        vue.refresh = refresh
        inter = SimpleNamespace(
            guild=SimpleNamespace(id=1), response=SimpleNamespace(defer=rien), followup=SimpleNamespace(send=rien),
        )
        modal = EmbedImagesModal(vue)
        modal.image_fichier._values = [_envoyee()]
        await modal.on_submit(inter)
        assert vue.draft.image_url == LIEN and refaits == [1]
        assert [f.filename for f in (await vue.draft.charge(db, 1))["files"]] == ["image.webp"]
        modal.image_fichier._values = [_envoyee(data=b"<html>")]
        await modal.on_submit(inter)
        assert vue.draft.image_url == LIEN and refaits == [1]  # fichier refusé : rien ne change

    db.jouer(jouer())


def test_le_dashboard_publie_le_meme_grand_format(db, monkeypatch):
    from web import embed_dashboard as web

    envois = []
    salon = discord.TextChannel.__new__(discord.TextChannel)
    salon.id, salon.name = 10, "annonces"

    async def send(self, **kwargs):
        envois.append(kwargs)
        return SimpleNamespace(id=7)

    monkeypatch.setattr(discord.TextChannel, "send", send)
    monkeypatch.setattr(discord.TextChannel, "permissions_for", lambda *_a: discord.Permissions.all())
    guild = SimpleNamespace(id=1, name="S", me=object(), get_channel=lambda _i: salon)
    session = {"user": {"id": 5, "username": "jay"}}

    async def contexte(*_a, **_k):
        return session, guild, None

    async def corps():
        return {"channel_id": "10", "title": "Serveur", "url": "https://a.b", "description": "Membre", "color": "#FF0000"}

    faux = SimpleNamespace(
        SESSION_COOKIE="s", _require_csrf=lambda *_a: None, _manageable_guild=contexte,
        _json_error=lambda texte, code: pytest.fail(f"{code} {texte}"),
    )
    requete = SimpleNamespace(
        app={"dashboard_module": faux, "write_limits": {}, "bot": SimpleNamespace(db=db)},
        cookies={}, match_info={"guild_id": "1"}, json=corps,
    )
    db.jouer(web.handle_send_embed(requete))
    boite = envois[0]["view"].to_components()[0]
    assert boite["accent_color"] == 0xFF0000
    assert boite["components"][0]["content"] == "# [Serveur](https://a.b)\nMembre"

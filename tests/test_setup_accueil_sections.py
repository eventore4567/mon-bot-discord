"""/setup : accueil en six sections (22/11/2026).

« Refais tout le setup, plus simple, plus beau. » L'accueil alignait un menu de
22 entrées sans ordre. Les mêmes réglages sont rangés en six sections ; aucun
réglage n'a changé de place, seul le chemin pour y arriver.
"""
from __future__ import annotations

import os

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs import setup_experience_v74 as v74  # noqa: E402

#: Les 22 réglages de l'ancien menu (13 modules + 9 fonctions).
ANCIEN_MENU = {
    "security", "moderation", "tickets", "welcome", "goodbye", "roles", "logs", "invitations",
    "levels", "economy", "notifications", "music", "ai",
    "rules_access", "suggestions", "embeds", "custom_commands", "prefixes", "snippets",
    "recurring_messages", "automation", "language",
}


def test_aucun_reglage_de_l_ancien_menu_n_est_perdu():
    ranges = [page for section in v74.SECTIONS for page in section[6]]
    assert set(ranges) == ANCIEN_MENU
    assert len(ranges) == len(set(ranges)), "un réglage rangé dans deux sections"


def test_six_sections_tiennent_sur_deux_rangees_de_boutons():
    assert len(v74.SECTIONS) == 6  # 2 rangées de 3 : Discord en accepte 5 par rangée


def test_chaque_section_a_ses_textes_dans_les_deux_langues():
    for cle, nom_fr, nom_en, icone, desc_fr, desc_en, pages in v74.SECTIONS:
        assert nom_fr and nom_en and desc_fr and desc_en and icone, cle
        assert pages, cle


def test_chaque_fonction_hors_module_a_ses_textes():
    for cle, (nom, desc, nom_en, desc_en) in v74.EXTRAS.items():
        assert nom and desc and nom_en and desc_en, cle


def test_les_fiches_prennent_l_emoji_anime_du_pack(monkeypatch):
    """23/11/2026 : « mets les émojis animés ». Pack synchronisé : l'émoji animé
    SentriX ; pas encore synchronisé : l'Unicode, jamais un marqueur cassé."""
    from utils import sentrix_emojis

    monkeypatch.setattr(sentrix_emojis, "emoji", lambda nom: f"<a:{nom}:123>")
    assert v74.icone_section("securite") == "<a:sentrix_live_security:123>"
    monkeypatch.setattr(sentrix_emojis, "emoji", lambda nom: "")
    assert v74.icone_section("securite") == "🛡️"
    monkeypatch.setattr(sentrix_emojis, "emoji", lambda nom: "◆")  # repli typographique
    assert v74.icone_section("moderation") == "⚖️"


def test_chaque_icone_animee_existe_dans_le_pack():
    from pathlib import Path

    from tools.generer_emojis_application_v2 import generer

    dossier = Path(v74.__file__).resolve().parents[1] / "assets" / "sentrix_emojis"
    # 30/11/2026 : les sentrix_live_*.gif ne sont pas dans git (.gitignore) : le bot
    # les fabrique au démarrage. Sur une copie neuve du dépôt, ce test échouait s'il
    # passait avant qu'un test e2e ait démarré le bot. On les fabrique comme lui
    # (idempotent : rien n'est recréé s'il existe déjà).
    generer(dossier)
    for cle, (nom, _repli) in v74.ICONES_SECTIONS.items():
        assert (dossier / f"{nom}.gif").exists(), (cle, nom)


# 15/12/2026 : « trop de trucs dans des trucs, personne ne s'y retrouve ».
# L'accueil passe en onglets ; chaque réglage y a sa ligne « Configurer ».


def test_l_accueil_a_onglets_garde_chaque_reglage_a_un_clic():
    directs = {cible for onglet in v74.ONGLETS for cible, _fr, _en in onglet[4]}
    par_section = {
        page
        for cible in directs if cible.startswith("section:")
        for s in v74.SECTIONS if s[0] == cible.split(":", 1)[1]
        for page in s[6]
    }
    # La langue est dans la rangée du bas de l'accueil.
    assert ANCIEN_MENU <= directs | par_section | {"language"}
    assert "rules_access" in {c for c, _fr, _en in v74.ONGLETS[0][4]}, "le règlement doit être au premier écran"


def test_les_onglets_tiennent_dans_les_limites_de_discord():
    assert len(v74.ONGLETS) <= 5  # une seule rangée de boutons
    for onglet in v74.ONGLETS:
        # 18 composants fixes + 3 par ligne : 7 lignes au plus pour rester sous 40.
        assert 1 <= len(onglet[4]) <= 7, onglet[0]
        assert all(fr and en for _c, fr, en in onglet[4])

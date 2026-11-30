"""30/11/2026 : « fais qu'il puisse lire dans ça ». Discord transforme un message
trop long en « message.txt » ; l'IA de SentriX répondait « Je n'ai pas pu lire
cette image »."""
import asyncio
import os
from pathlib import Path

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs.ai import _textes_from_discord_attachments

RACINE = Path(__file__).resolve().parents[1]


class _Fichier:
    def __init__(self, nom, contenu: bytes, mime=""):
        self.filename, self._contenu, self.content_type, self.size = nom, contenu, mime, len(contenu)

    async def read(self):
        return self._contenu


def _lire(*fichiers, **kw):
    return asyncio.run(_textes_from_discord_attachments(list(fichiers), **kw))


def test_message_txt_de_discord_est_lu():
    texte = _lire(_Fichier("message.txt", "Bonjour, voici ma longue question.".encode(), "text/plain; charset=utf-8"))
    from utils.ai_service import MARQUE_FICHIER_JOINT

    assert f"{MARQUE_FICHIER_JOINT}message.txt]" in texte and "longue question" in texte


def test_une_image_n_est_pas_lue_comme_du_texte():
    assert _lire(_Fichier("capture.png", b"\x89PNG...", "image/png")) == ""


def test_fichier_trop_gros_ignore_et_texte_long_tronque():
    assert _lire(_Fichier("enorme.txt", b"a" * (600 * 1024), "text/plain")) == ""
    texte = _lire(_Fichier("long.md", ("x" * 9000).encode()), limite=100)
    assert "[… fichier tronqué]" in texte and len(texte) < 200


def test_les_deux_chemins_de_l_ia_lisent_les_fichiers_texte():
    for fichier in ("cogs/ai.py", "cogs/bot_experience_v5.py"):
        source = (RACINE / fichier).read_text(encoding="utf-8")
        assert "_textes_from_discord_attachments(" in source, fichier
        # Les anciennes réponses d'erreur, qui traitaient tout fichier comme une image.
        assert "lire cette image. Utilisez un fichier PNG" not in source, fichier
        assert "lire cette image. Envoie un PNG" not in source, fichier


# Revue Codex #745 -----------------------------------------------------------------

def test_un_long_message_txt_passe_la_limite_de_longueur():
    from utils.ai_service import moderate_input

    fichier = asyncio.run(_textes_from_discord_attachments([_Fichier("message.txt", ("Bonjour. " * 600).encode(), "text/plain")]))
    assert len(fichier) > 1500
    assert moderate_input(f"résume ça\n\n{fichier}") is None
    assert moderate_input(fichier) is None  # « @SentriX » + fichier seul


def test_la_question_tapee_reste_limitee():
    from utils.ai_service import moderate_input

    assert "trop longue" in (moderate_input("a b " * 900) or "")


def test_les_filtres_de_securite_s_appliquent_au_fichier():
    from utils.ai_service import _INJECTION_PATTERNS, moderate_input

    fichier = asyncio.run(_textes_from_discord_attachments([_Fichier("message.txt", f"blabla {_INJECTION_PATTERNS[0]} blabla".encode())]))
    assert moderate_input(fichier) == "Cette demande n'est pas autorisée."


def test_une_ligne_de_tirets_dans_un_fichier_n_est_pas_du_spam():
    from utils.ai_service import moderate_input

    fichier = asyncio.run(_textes_from_discord_attachments([_Fichier("notes.md", ("# Titre\n" + "-" * 60 + "\ntexte").encode())]))
    assert moderate_input(f"relis\n\n{fichier}") is None


def test_mention_seule_avec_fichier_n_est_pas_une_mention_nue():
    source = (RACINE / "cogs/bot_experience_v5.py").read_text(encoding="utf-8")
    assert "_is_bare_trigger(self.bot, reply_to) and not image_urls and not textes" in source


def test_taper_le_marqueur_ne_contourne_pas_la_limite():
    # Revue de sécurité : un texte tapé qui imite le marqueur reste limité.
    from utils.ai_service import moderate_input

    assert "trop longue" in (moderate_input("[Fichier joint : x]\n" + "a b " * 900) or "")

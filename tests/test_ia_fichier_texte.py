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
    assert "[Fichier joint : message.txt]" in texte and "longue question" in texte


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

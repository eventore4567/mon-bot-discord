"""03/12/2026 : Jayden a listé 20 tics de pages générées par IA. Le dashboard (/app)
et la page d'accueil ne doivent plus en contenir."""
import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from web import public_home_v3

UI = Path(__file__).resolve().parents[1] / "web" / "dashboard_ui"


def _accueil():
    dash = SimpleNamespace(_public_url=lambda _r: "https://x.test", _invite_url=lambda _b: "/login")
    return public_home_v3.render(SimpleNamespace(app={"bot": object()}), dash)


def _js():
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((UI / "js").glob("*.js")))


def test_dashboard_sans_halo_surtitre_ni_italique():
    css = (UI / "app.css").read_text(encoding="utf-8")
    for tic in ("radial-gradient", "blur(", "text-transform:uppercase", "font-style:italic"):
        assert tic not in css, tic


def test_dashboard_sans_fleches_ni_simple_ni_vrai():
    js = _js()
    for tic in ("exempté →", "Sécurité →", "} → ${", "niveau 5 →", "} › ${", "Niveaux ›",
                "Message simple", "message simple", "vraie image", "simple recherche"):
        assert tic not in js, tic


def test_accueil_sans_tics():
    page = _accueil()
    for tic in ("border-left", "class=\"feu\"", "::before", "class=\"tag\"", "vrai",
                "repeat(3,1fr)", "C'est gratuit.", "Dossier #42", "12 messages"):
        assert tic not in page, tic

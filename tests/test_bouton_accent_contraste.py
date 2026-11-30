"""Revue Codex #744 : le texte des boutons principaux doit rester lisible
(contraste ≥ 4,5:1) quel que soit l'accent choisi dans « Mon profil »."""
import json
import re
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).resolve().parents[1] / "web/dashboard_ui/js/42_profile.js").read_text(encoding="utf-8")


def _fonction(nom: str) -> str:
    debut = JS.index(f"function {nom}(")
    fin = JS.index("\n}\n", debut) + 3
    return JS[debut:fin]


def _contraste(a, b):
    def lum(rgb):
        c = [v / 255 for v in rgb]
        c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _rgb(couleur: str):
    if couleur.startswith("#"):
        return [int(couleur[i:i + 2], 16) for i in (1, 3, 5)]
    return [int(x) for x in re.findall(r"\d+", couleur)[:3]]


@pytest.mark.parametrize("accent", ["#8b7cf6", "#f0b232", "#d7dde5", "#4da3ff", "#ff7081"])
def test_texte_du_bouton_lisible(accent):
    if subprocess.run(["node", "--version"], capture_output=True).returncode != 0:
        pytest.skip("node indisponible")
    code = "\n".join(_fonction(n) for n in ("normalizeAccent", "accentRgb", "luminanceRgb", "boutonAccent"))
    code += f"\nconsole.log(JSON.stringify(boutonAccent({json.dumps(accent)})));"
    sortie = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout
    bouton = json.loads(sortie)
    assert _contraste(_rgb(bouton["fond"]), _rgb(bouton["texte"])) >= 4.5, (accent, bouton)


def test_violet_par_defaut_garde_le_texte_blanc():
    assert "texte: '#ffffff'" in JS and "var(--sx-bouton-texte" in (
        Path(__file__).resolve().parents[1] / "web/dashboard_ui/app.css"
    ).read_text(encoding="utf-8")

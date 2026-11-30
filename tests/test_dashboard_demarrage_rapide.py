"""30/11/2026 : l'écran de démarrage du dashboard restait au moins 2,2 s, même
tout prêt, et se figeait dans un onglet en arrière-plan (barre animée par
requestAnimationFrame, que le navigateur met en pause)."""
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "web/dashboard_ui/js/90_boot.js").read_text(encoding="utf-8")


def test_pas_d_attente_forcee_de_2_secondes():
    assert "elapsed >= 2200" not in JS
    assert "elapsed >= 300" in JS


def test_onglet_en_arriere_plan_ne_bloque_pas_le_chargement():
    assert "startupPercent >= 99.7 || document.hidden" in JS

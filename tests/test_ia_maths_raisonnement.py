"""30/11/2026 : « SentriX n'a pas réussi à répondre » à un exercice d'olympiade.
La question partait sur Terra sans raisonnement ; une démonstration va sur Sol."""
import os

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from utils import ai_service

EXERCICE = (
    "Soit $\\mathbb{Q}$ l'ensemble des nombres rationnels. Une fonction $f : \\mathbb{Q} \\to \\mathbb{Q}$ "
    "est dite aquatique si pour tous rationnels $x$ et $y$, $f(x + f(y)) = f(x) + f(y)$ ou "
    "$f(x + f(y)) = x + f(y)$. Déterminer toutes les fonctions aquatiques."
)


def test_un_exercice_de_demonstration_va_sur_sol_avec_raisonnement():
    modele = ai_service.pick_model(EXERCICE)
    assert modele == ai_service.MODEL_SOL
    assert ai_service.pick_reasoning_effort(modele) == "high"


def test_une_question_simple_reste_rapide():
    assert ai_service.pick_model("c'est quoi la capitale de la France ?") != ai_service.MODEL_SOL
    assert ai_service.pick_model("combien font 12 fois 7 ?") != ai_service.MODEL_SOL

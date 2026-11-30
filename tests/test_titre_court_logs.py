"""30/11/2026 : tous les titres de logs tiennent sur une ligne (Discord coupait
d'un « … » les titres trop longs à côté de l'avatar)."""
from utils.wide_logs import titre_court


def test_parentheses_retirees():
    assert titre_court("Garde des permissions · Rôle retiré du membre (aucune sanction contre l'auteur)") \
        == "Garde des permissions · Rôle retiré du membre"


def test_segments_de_fin_retires_si_trop_long():
    t = titre_court("Ticket fermé · #1234 · Support technique avancé · Fermé automatiquement après inactivité")
    assert len(t) <= 55 and t.startswith("Ticket fermé · #1234")


def test_titre_court_inchange():
    assert titre_court("Salon modifié") == "Salon modifié"

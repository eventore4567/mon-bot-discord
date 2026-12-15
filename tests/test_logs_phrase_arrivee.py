import discord
import pytest

from utils.wide_logs import fiche_body


@pytest.mark.parametrize(
    ("event_type", "phrase", "preserve"),
    [
        ("member_join", "Camille a rejoint le serveur.", False),
        ("member_leave", "Camille a quitté le serveur.", False),
        ("member_remove", "Camille a quitté le serveur.", False),
        ("message_delete", "Camille a rejoint le serveur.", True),
        ("message_edit", "Camille a quitté le serveur.", True),
    ],
)
def test_phrase_masquee_seulement_si_redondante(event_type, phrase, preserve):
    body = fiche_body(
        discord.Embed(description=phrase),
        event_type=event_type,
        titre="Événement",
        identity_label="Membre",
        identity_display="Camille",
        identity_id=None,
    )
    assert (phrase in body) is preserve

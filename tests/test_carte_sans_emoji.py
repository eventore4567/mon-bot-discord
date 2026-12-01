"""01/12/2026 : « SAB FR 🇫🇷 x VortexV1 » sortait « SAB FR ▯▯ x VortexV1 » sur la
carte de bienvenue : la police de l'image n'a pas d'emojis."""
from utils.member_event_cards import _sans_emoji


def test_les_emojis_ne_deviennent_pas_des_carres():
    assert _sans_emoji("vient de rejoindre SAB FR 🇫🇷 x VortexV1 & Dracax") == "vient de rejoindre SAB FR x VortexV1 & Dracax"
    assert _sans_emoji("🔥 Le Repaire ❤️") == "Le Repaire"
    assert _sans_emoji("Café Été — ÀÉ") == "Café Été — ÀÉ"

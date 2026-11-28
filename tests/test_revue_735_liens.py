"""Revue Codex (PR #735) : embeds, abréviations, GIF par application externe."""
import asyncio
import os
from types import SimpleNamespace

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from utils import ai_actions  # noqa: E402
from cogs.automod import AutoMod  # noqa: E402


def _parse(texte):
    return asyncio.run(ai_actions.parse_action(texte, guild_id=1, channel_id=2, user_id=3))


def test_un_embed_qui_parle_de_supprimer_des_liens_reste_un_embed():
    action = _parse("envoie un embed texte: supprime les messages avec des liens dans le serveur")
    assert action is not None and action.intent == "embed.send", getattr(action, "intent", None)


def test_sup_n_est_pas_reecrit_dans_le_contenu():
    action = _parse("envoie un embed texte: sup les gars image: https://example.com/sup/photo.png")
    assert action is not None and action.intent == "embed.send"
    contenu = " ".join(str(v) for v in action.slots.values())
    assert "supprime" not in contenu and "/sup/photo.png" in contenu, action.slots


def test_sup_reste_compris_pour_purger_les_liens():
    action = _parse("sup les lien qui son dans se serv")
    assert action is not None and action.intent == "moderation.purge_links"


def test_un_gif_envoye_par_une_application_externe_passe_en_mode_gifs():
    message = SimpleNamespace(
        content="https://tenor.com/view/chat-123", embeds=[], mentions=[], role_mentions=[],
        mention_everyone=False, guild=SimpleNamespace(id=1),
        interaction_metadata=SimpleNamespace(user=SimpleNamespace(id=5)),
    )
    cog = SimpleNamespace(_external_app_bursts={}, _external_app_text=AutoMod._external_app_text)
    conf = {"antilink": 1, "antilink_gifs": 1}
    assert AutoMod._external_app_reason(cog, message, conf) is None
    conf_sans = {"antilink": 1, "antilink_gifs": 0}
    assert AutoMod._external_app_reason(cog, message, conf_sans) is not None

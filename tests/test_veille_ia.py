"""23/12/2026 : l'IA relit les conversations en arrière-plan et prévient le staff, sans sanctionner."""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import pytest  # noqa: E402

from utils import ai_service, log_service, veille_ia  # noqa: E402

KAM, ORYX = 777, 888
CAPTURE = [
    (KAM, f"<@{ORYX}> je peux manger le tiens aussi"), (KAM, "je peux manger ton caca"),
    (ORYX, "non merci"), (KAM, "ahh elle est profonde"),
]


@pytest.fixture
def scene(monkeypatch):
    """Un serveur prêt : salon de logs, IA active, base vide. L'appel réseau est simulé."""
    for etat in (veille_ia._salons, veille_ia._taches, veille_ia._derniere_lecture,
                 veille_ia._derniere_alerte, veille_ia._appels):
        etat.clear()
    monkeypatch.setattr(veille_ia, "_en_panne_jusqua", 0.0)
    monkeypatch.setattr(veille_ia, "DELAI_LECTURE", 0)
    monkeypatch.setattr(veille_ia, "ESPACEMENT_SALON", 0)
    creer = AsyncMock(return_value=SimpleNamespace(
        output_text='{"alertes":[{"membre":"M1","motif":"Propos dégradants répétés @everyone"}]}'))
    monkeypatch.setattr(ai_service, "get_client", lambda: SimpleNamespace(responses=SimpleNamespace(create=creer)))
    logs = {"enabled": True, "channel_id": 5}
    reglages = {"enabled": True}
    monkeypatch.setattr(log_service, "get_log_config", AsyncMock(return_value=logs))
    monkeypatch.setattr(ai_service, "get_settings", AsyncMock(return_value=reglages))
    from cogs import language_runtime
    monkeypatch.setattr(language_runtime, "get_language", AsyncMock(return_value="fr"))
    automod = SimpleNamespace(log_action=AsyncMock())
    db = SimpleNamespace(fetchone=AsyncMock(return_value=None), execute=AsyncMock())
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=1), get_cog=lambda _nom: automod)
    return SimpleNamespace(bot=bot, db=db, creer=creer, alerte=automod.log_action, logs=logs, reglages=reglages)


def _message(numero, auteur, texte, nsfw=False):
    return SimpleNamespace(
        id=1000 + numero, content=texte, guild=SimpleNamespace(id=2), jump_url="https://discord.com/x",
        channel=SimpleNamespace(id=3, is_nsfw=lambda: nsfw), delete=AsyncMock(),
        author=SimpleNamespace(id=auteur, mention=f"<@{auteur}>", display_name="kam", timeout=AsyncMock()),
    )


def _jouer(scene, messages):
    async def scenario():
        for message in messages:
            veille_ia.observer(scene.bot, message)
        await asyncio.gather(*list(veille_ia._taches.values()))
    asyncio.run(scenario())


def _capture(**options):
    return [_message(i, auteur, texte, **options) for i, (auteur, texte) in enumerate(CAPTURE)]


def test_la_conversation_de_la_capture_donne_une_alerte_et_aucune_sanction(scene):
    messages = _capture()
    _jouer(scene, messages)
    assert scene.creer.await_count == 1, "une seule relecture pour toute la conversation"
    scene.alerte.assert_awaited_once()
    carte = scene.alerte.await_args.args[1]
    texte = str(carte.to_dict())
    assert str(KAM) in texte and "Propos dégradants" in texte and "@everyone" not in texte
    boutons = [b.custom_id for b in scene.alerte.await_args.kwargs["suites"].children]
    assert [b.split(":")[3] for b in boutons] == ["warn", "timeout"]
    assert all(str(KAM) in b for b in boutons)
    for message in messages:
        message.delete.assert_not_awaited()
        message.author.timeout.assert_not_awaited()


def test_ni_identifiant_ni_pseudo_ne_part_a_l_ia(scene):
    _jouer(scene, _capture())
    envoye = scene.creer.await_args.kwargs["input"]
    assert "M1 : @M2 je peux manger" in envoye
    assert str(KAM) not in envoye and str(ORYX) not in envoye and "kam" not in envoye


def test_un_membre_deja_signale_n_inonde_pas_le_staff(scene):
    _jouer(scene, _capture())
    _jouer(scene, _capture())
    assert scene.creer.await_count == 2 and scene.alerte.await_count == 1


@pytest.mark.parametrize("cas", ["ia_coupee", "sans_salon_de_logs", "ticket", "nsfw", "peu_de_messages", "plafond"])
def test_rien_n_est_envoye_a_l_ia(scene, monkeypatch, cas):
    messages = _capture(nsfw=cas == "nsfw")
    if cas == "ia_coupee":
        scene.reglages["enabled"] = False
    elif cas == "sans_salon_de_logs":
        scene.logs["channel_id"] = None
    elif cas == "ticket":
        scene.db.fetchone.return_value = {"id": 1}
    elif cas == "peu_de_messages":
        messages = messages[:2]
    elif cas == "plafond":
        monkeypatch.setattr(veille_ia, "PAR_HEURE", 0)
    _jouer(scene, messages)
    scene.creer.assert_not_awaited()
    scene.alerte.assert_not_awaited()


@pytest.mark.parametrize("reponse", ["je ne sais pas", '{"alertes":[{"membre":"M9","motif":"x"}]}', '{"alertes":["M1"]}'])
def test_une_reponse_inattendue_ne_signale_personne(scene, reponse):
    scene.creer.return_value = SimpleNamespace(output_text=reponse)
    _jouer(scene, _capture())
    scene.alerte.assert_not_awaited()


def test_un_fil_ouvert_dans_un_ticket_reste_prive(scene):
    """Codex, PR 805 : seul l'identifiant du fil était cherché, pas celui du ticket parent."""
    ticket = 42
    scene.db.fetchone.side_effect = lambda _sql, params: {"id": 1} if ticket in params else None
    messages = _capture()
    for message in messages:
        message.channel.parent_id = ticket
    _jouer(scene, messages)
    scene.creer.assert_not_awaited()


def test_une_panne_suspend_la_veille(scene):
    scene.creer.side_effect = TimeoutError()
    _jouer(scene, _capture())
    _jouer(scene, _capture())
    assert scene.creer.await_count == 1
    scene.alerte.assert_not_awaited()


def test_un_message_recu_pendant_la_relecture_en_programme_une_autre(scene):
    async def pendant(**_):
        if scene.creer.await_count == 1:
            for message in _capture():
                veille_ia.observer(scene.bot, message)
        return SimpleNamespace(output_text='{"alertes":[]}')
    scene.creer.side_effect = pendant

    async def scenario():
        for message in _capture():
            veille_ia.observer(scene.bot, message)
        while veille_ia._taches or scene.creer.await_count < 2:
            await asyncio.sleep(0)
    asyncio.run(asyncio.wait_for(scenario(), 5))
    assert scene.creer.await_count == 2


def test_une_conversation_refusee_ne_coupe_pas_la_veille_des_autres(scene):
    refus = RuntimeError("refus")
    refus.status_code = 400  # comme openai.BadRequestError
    scene.creer.side_effect = refus
    _jouer(scene, _capture())
    _jouer(scene, _capture())
    assert scene.creer.await_count == 2


def test_un_salon_ne_prend_que_la_moitie_du_quota_de_son_serveur():
    assert 3600 / veille_ia.ESPACEMENT_SALON <= veille_ia.PAR_HEURE_SERVEUR / 2


def test_un_serveur_n_epuise_pas_le_plafond_des_autres(monkeypatch):
    veille_ia._appels.clear()
    monkeypatch.setattr(veille_ia, "_en_panne_jusqua", 0.0)
    accordes = [veille_ia._reserver_un_appel(1) for _ in range(veille_ia.PAR_HEURE_SERVEUR + 5)]
    assert accordes.count(True) == veille_ia.PAR_HEURE_SERVEUR
    assert veille_ia._reserver_un_appel(2)
    veille_ia._appels.clear()

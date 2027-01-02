"""Publier le règlement configure les salons tout seul, avec 10 s pour annuler.

Demande de Jayden (26/10) : plus d'aperçu ni de bouton de verrouillage. Les
nouveaux ne voient que le règlement ; une fois le rôle reçu, les salons
membres s'ouvrent, jamais ceux du staff. Une IA aide au classement mais ne
peut que fermer un salon, jamais l'ouvrir.
"""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "x")

import discord  # noqa: E402

from cogs import verify_setup_interactive_v78 as rules  # noqa: E402
from utils import channel_profiles as cp  # noqa: E402
from utils.verification_access_intelligence import AccessPlan  # noqa: E402
from tests.test_verrouillage_salons_membres import Salon, Serveur  # noqa: E402


def _prepare(monkeypatch, *, gate=1):
    plan = AccessPlan()
    plan.gate = [SimpleNamespace(id=i, name=f"salon-{i}", type="text") for i in range(gate)]
    prepared = {"lock": plan, "release": False, "context": {}, "forced": {}, "profiles": cp.ProfilePlan()}
    monkeypatch.setattr(rules, "prepare_auto_configuration", AsyncMock(return_value=prepared))
    monkeypatch.setattr(rules, "AUTO_CONFIG_DELAY_SECONDS", 0)
    monkeypatch.setattr(rules, "log_plan_decisions", lambda *_a: None)
    run = AsyncMock(return_value="🔒 1 salon(s) réservés aux membres vérifiés.")
    monkeypatch.setattr(rules, "run_auto_configuration", run)
    return prepared, run


class _Message:
    def __init__(self):
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)


def _lancer(monkeypatch, *, annuler):
    _prepared, run = _prepare(monkeypatch)
    message = _Message()
    envois = []

    async def send(**kwargs):
        envois.append(kwargs)
        return message

    interaction = SimpleNamespace(user=SimpleNamespace(id=7), followup=SimpleNamespace(send=send))

    async def scenario():
        await rules.start_auto_configuration(SimpleNamespace(), SimpleNamespace(id=1), interaction)
        vue = envois[0]["view"]
        if annuler:
            vue.cancelled = True
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    return envois, message, run


def test_sans_annulation_les_salons_sont_configures(monkeypatch):
    envois, message, run = _lancer(monkeypatch, annuler=False)
    carte = envois[0]["embed"]
    assert carte.title == "Configuration des salons"
    assert "<t:" in carte.description and "Ne pas configurer les salons" in carte.description
    run.assert_awaited_once()
    assert message.edits[-1]["embed"].title == "Salons configurés"


def test_annuler_dans_les_10_secondes_ne_modifie_rien(monkeypatch):
    _envois, message, run = _lancer(monkeypatch, annuler=True)
    run.assert_not_awaited()
    assert message.edits == []


def test_le_bouton_annuler_existe_et_se_desactive(monkeypatch):
    async def scenario():
        vue = rules.AutoConfigCountdownView(SimpleNamespace(id=1), 7)
        bouton = next(i for i in vue.children if getattr(i, "label", "") == "Ne pas configurer les salons")
        edits = []

        async def edit_message(**kwargs):
            edits.append(kwargs)

        await bouton.callback(SimpleNamespace(response=SimpleNamespace(edit_message=edit_message)))
        return vue, edits

    vue, edits = asyncio.run(scenario())
    assert vue.cancelled is True
    assert edits[0]["embed"].title == "Salons laissés tels quels"


def test_configurer_maintenant_n_attend_pas_les_10_secondes():
    async def scenario():
        vue = rules.AutoConfigCountdownView(SimpleNamespace(id=1), 7)
        bouton = next(i for i in vue.children if getattr(i, "label", "") == "Configurer maintenant")

        async def defer(**_kwargs):
            return None

        await bouton.callback(SimpleNamespace(response=SimpleNamespace(defer=defer)))
        return vue

    vue = asyncio.run(scenario())
    assert vue.go_now.is_set() and vue.cancelled is False


def test_l_ia_ne_peut_que_fermer_un_salon(monkeypatch):
    s = Serveur()
    plan = cp.plan_profiles(s, verified_role=s.verifie)
    incertain = s.c["general"]
    assert plan.kinds[incertain] == (cp.DISCUSSION, "salon membre")

    from utils import ai_service

    reponse = (
        '{"%d": "staff", "%d": "discussion", "%d": "ouvert", "%d": "lecture"}'
        % (incertain.id, s.c["forum"].id, s.c["news"].id, s.c["staff"].id)
    )
    monkeypatch.setattr(ai_service, "get_client", lambda: object())
    monkeypatch.setattr(ai_service, "generate", AsyncMock(return_value=SimpleNamespace(text=reponse, error=None)))
    plus_strict = asyncio.run(cp.ai_reclassify(s, plan))
    # Seul un salon incertain peut être resserré ; « discussion »/inconnu ignorés,
    # et un salon déjà classé (staff) n'est jamais soumis ni modifié.
    assert plus_strict == {incertain.id: cp.STAFF}


def test_ia_indisponible_le_classement_par_nom_s_applique(monkeypatch):
    s = Serveur()
    plan = cp.plan_profiles(s, verified_role=s.verifie)
    from utils import ai_service

    monkeypatch.setattr(ai_service, "get_client", lambda: None)
    assert asyncio.run(cp.ai_reclassify(s, plan)) == {}
    monkeypatch.setattr(ai_service, "get_client", lambda: object())
    monkeypatch.setattr(ai_service, "generate", AsyncMock(side_effect=RuntimeError("panne")))
    assert asyncio.run(cp.ai_reclassify(s, plan)) == {}


def test_le_panneau_du_reglement_repart_sans_son_image_si_elle_est_refusee(tmp_path):
    """Mis à jour le 01/01/2027 : le règlement est publié en grand panneau, avec l'image
    choisie par le serveur en haut (plus de bannière SentriX imposée). La garantie reste
    la même : une image refusée par Discord ne fait jamais manquer le règlement."""
    from database.db import Database

    envois = []

    class _Salon:
        id = 10

        async def send(self, **kwargs):
            envois.append(str(kwargs["view"].to_components()))
            if "https://a.b/r.png" in envois[-1]:
                raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad"), "image refusée")
            return SimpleNamespace(id=99)

    async def publier(image_url):
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        try:
            return await rules._publish_public_panel(
                SimpleNamespace(get_cog=lambda _n: None, db=db),
                SimpleNamespace(id=1, get_channel=lambda _i: None), _Salon(), rules="Respect",
                image_url=image_url, previous_channel_id=None, message_id=None,
            )
        finally:
            await db.close()

    assert asyncio.run(publier("https://a.b/r.png")).id == 99
    assert len(envois) == 2 and "a.b" not in envois[1] and "Respect" in envois[1]
    envois.clear()
    asyncio.run(publier(""))
    assert len(envois) == 1 and "media" not in envois[0]   # rien de configuré : aucune image

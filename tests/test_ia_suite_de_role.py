"""01/01/2027 (captures) : SentriX demandait le nom du rôle, oubliait sa question, écrivait « Je crée le
rôle » sans rien créer, puis « Donner quoi exactement ? ». Et une personne sans droit ne doit rien obtenir."""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import discord
import pytest

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs import ai, ai_context_v9  # noqa: E402
from utils import ai_actions  # noqa: E402

BOT = SimpleNamespace(id=999)


class Role(SimpleNamespace):
    __hash__ = object.__hash__

    def __le__(self, autre):
        return self.position <= autre.position

    def is_default(self):
        return False


class Serveur:
    def __init__(self):
        self.id, self.owner_id, self.roles, self.suivant = 1, 1, [], 500
        self.me = SimpleNamespace(guild_permissions=discord.Permissions.all(), top_role=Role(position=50))
        self.membres = {}

    def get_role(self, i):
        return next((r for r in self.roles if r.id == i), None)

    def get_member(self, i):
        return self.membres.get(i)

    @property
    def members(self):
        return list(self.membres.values())

    async def create_role(self, name, **_):
        async def edit(name=None, **_):
            role.name = name

        role = Role(id=100000000000000000 + len(self.roles), name=name, position=1, managed=False,
                    permissions=discord.Permissions.none())
        role.mention, role.edit = f"<@&{role.id}>", edit
        self.roles.append(role)
        return role


def _membre(serveur, i, nom, admin):
    recus = []

    async def add_roles(role, **_):
        recus.append(role.name)

    m = SimpleNamespace(
        id=i, name=nom, display_name=nom, global_name=None, nick=None, mention=f"<@{i}>", bot=False, recus=recus,
        guild=serveur, guild_permissions=discord.Permissions.all() if admin else discord.Permissions.none(),
        top_role=Role(position=40 if admin else 2), add_roles=add_roles,
    )
    serveur.membres[i] = m
    return m


@pytest.fixture
def salon():
    serveur = Serveur()
    cog = ai.Ai.__new__(ai.Ai)
    cog.bot = SimpleNamespace(user=BOT, get_cog=lambda _n: None)
    cog._pending_actions, cog._recent_targets = {}, {}
    cog._reponses_attendues = {}

    def dire(auteur, texte, cite=None):
        """Le message passe par le routeur d'actions ; rend (géré, réponses de SentriX)."""
        reponses = []

        async def reply(contenu=None, **_):
            serveur.suivant += 1
            reponses.append(SimpleNamespace(id=serveur.suivant, author=BOT, content=contenu))
            return reponses[-1]

        message = SimpleNamespace(
            id=serveur.suivant, guild=serveur, author=auteur, content=texte, reply=reply, attachments=[],
            channel=SimpleNamespace(id=10), mentions=[],
            reference=SimpleNamespace(message_id=cite.id, resolved=cite) if cite else None,
        )
        return asyncio.run(cog._invoke_natural_command(message, texte, "+")), reponses

    return SimpleNamespace(
        serveur=serveur, dire=dire,
        admin=_membre(serveur, 200000000000000001, "Jay", True),
        staff=_membre(serveur, 200000000000000002, "Max", True),
        membre=_membre(serveur, 200000000000000003, "Urbanbook", False),
    )


def _ia(texte):
    return SimpleNamespace(id=400, author=BOT, content=texte)


def test_la_conversation_des_captures_cree_puis_donne_le_role(salon):
    _, [question] = salon.dire(salon.admin, "Faire un rôle")
    assert "nom" in question.content
    gere, [cree] = salon.dire(salon.admin, "Soumise2vortex", question)
    assert gere and [r.name for r in salon.serveur.roles] == ["Soumise2vortex"]
    assert salon.dire(salon.staff, "Et donne le moi", cree)[0] and salon.staff.recus == ["Soumise2vortex"]
    assert salon.dire(salon.admin, f"Donne le à {salon.membre.mention}", cree)[0]
    assert salon.membre.recus == ["Soumise2vortex"]
    # La question est réglée : la phrase suivante ne devient pas un nom de rôle.
    assert salon.dire(salon.admin, "Le rôle")[0] is False and len(salon.serveur.roles) == 1


def test_sans_la_permission_rien_n_est_cree_ni_donne(salon):
    gere, [refus] = salon.dire(salon.membre, "crée un rôle")
    assert gere and "Administrateur" in refus.content  # refusé avant de demander un nom
    _, [question] = salon.dire(salon.admin, "crée un rôle")
    assert salon.dire(salon.membre, "Soumise2vortex", question) == (False, [])
    assert salon.serveur.roles == []
    asyncio.run(salon.serveur.create_role("VIP"))
    for texte in ("donne le moi", "oui", "Oui donne le rôle", f"donne le à {salon.membre.mention}"):
        reponses = salon.dire(salon.membre, texte, _ia("Je peux te donner le rôle **VIP**."))[1]
        assert "Administrateur" in reponses[0].content, texte
    assert salon.membre.recus == []
    assert "Gérer les salons" in salon.dire(salon.membre, "crée un salon vocal")[1][0].content


@pytest.mark.parametrize("texte, attendu", [
    ("Confirmation", "__self__"), ("oui", "__self__"), ("Oui donne le rôle", "__self__"),
    ("donne-moi le rôle stp", "__self__"), ("Donne le à Bob", "Bob"),
    ("donne des infos sur le rôle VIP", None), ("le rôle", None), ("donne ton avis", None),
])
def test_seule_une_vraie_demande_est_comprise(texte, attendu):
    assert ai_actions.suite_role(texte, "Je peux te donner le rôle **VIP**.") == attendu


def test_un_oui_sans_proposition_ne_donne_rien(salon):
    asyncio.run(salon.serveur.create_role("VIP"))
    assert salon.dire(salon.admin, "oui", _ia("Le rôle **VIP** est cool."))[0] is False
    # Un membre ne peut pas faire donner un rôle en l'écrivant lui-même.
    autre = SimpleNamespace(id=401, author=salon.membre, content="je peux te donner **VIP**")
    assert salon.dire(salon.admin, "oui", autre)[0] is False
    assert salon.admin.recus == []


def test_la_consigne_interdit_d_annoncer_une_action_non_faite():
    guild = SimpleNamespace(
        id=1, name="Serveur", owner_id=1, owner=SimpleNamespace(display_name="Jay"), member_count=300,
        channels=[], roles=[], get_channel=lambda _i: None, get_member=lambda _i: None,
        me=SimpleNamespace(display_name="Vortex", nick="Vortex", name="SentriX", top_role=None,
                           guild_permissions=discord.Permissions.all()),
    )
    texte = ai_context_v9.contexte_discord_reel(SimpleNamespace(get_guild=lambda _i: guild, user=BOT), 1, None, None)
    assert "RIEN n'a été exécuté" in texte and "c'est Untel qui doit te l'écrire." in texte


def test_un_role_jamais_cree_ne_fait_plus_tourner_en_boucle(salon):
    propose = _ia("Tu veux que je te donne le rôle **Soumise2vortex**? Je peux le faire si tu confirmes.")
    gere, [reponse] = salon.dire(salon.admin, "Oui", propose)
    assert gere and "Je ne trouve pas ce rôle" in reponse.content
    gere, [refus] = salon.dire(salon.membre, "Oui", propose)
    assert gere and "Administrateur" in refus.content


def test_le_nom_d_un_role_n_est_pas_cherche_parmi_les_membres():
    attente = ai_actions.ParsedAction("role.give", {}, 99, "local")
    assert ai_actions.merge_followup(attente, "Le rôle Soumise2vortex").slots == {"role": "Soumise2vortex"}
    assert ai_actions.merge_followup(attente, "@Bob").slots == {"target": "@Bob"}


def test_renommer_un_role_est_reserve_aux_administrateurs(salon):
    asyncio.run(salon.serveur.create_role("Membre"))
    gestion = _membre(salon.serveur, 200000000000000004, "Modo", False)
    gestion.guild_permissions = discord.Permissions(manage_roles=True)  # « Gérer les rôles » ne suffit plus
    for personne in (salon.membre, gestion):
        assert "Administrateur" in salon.dire(personne, "renomme le rôle Membre en Citoyen")[1][0].content
    assert salon.serveur.roles[0].name == "Membre"
    assert salon.dire(salon.admin, "renomme le rôle Membre en Citoyen")[1][0].content == (
        "Rôle **Membre** renommé en **Citoyen**.")
    assert salon.serveur.roles[0].name == "Citoyen"


@pytest.mark.parametrize("phrase, intention, slots", [
    ("tu peux m\u2019ajouter un rôle ?", "role.give", {"target": "__self__"}),
    ("m'ajouter le rôle VIP", "role.give", {"target": "__self__", "role": "VIP"}),
    ("donne le rôle VIP à @Bob", "role.give", {"role": "VIP", "target": "Bob"}),
    ("retire le rôle VIP à @Bob", "role.remove", {"role": "VIP", "target": "Bob"}),
    ("renomme le rôle Membre en Rouge", "role.rename", {"role": "Membre", "name": "Rouge"}),
    ("change le rôle Membre en rouge", "role.color", {"role": "Membre", "color": "rouge"}),
    ("change le nom du rôle Membre en Citoyen", "role.rename", {"role": "Membre", "name": "Citoyen"}),
    ("donne le rôle VIP à tout le monde", "role.mass", {"mode": "add", "role": "VIP"}),
    ("crée le rôle VIP", "role.create", {"name": "VIP"}),
])
def test_les_phrases_sur_les_roles_sont_comprises(phrase, intention, slots):
    action = ai_actions.local_parse(phrase)
    assert ai_actions.looks_action_request(phrase)
    assert (action.intent, action.slots) == (intention, slots)


def test_une_question_sur_les_roles_reste_une_discussion():
    for phrase in ("comment m'ajouter un rôle ?", "qui peut me donner un rôle ?"):
        assert ai_actions.local_parse(phrase) is None or ai_actions.local_parse(phrase).intent != "role.give", phrase


def test_le_refus_ne_pose_aucune_question():
    for _ in range(40):
        texte = ai_actions.refus("Administrateur")
        assert "**Administrateur**" in texte and "?" not in texte


def test_seul_le_message_suivant_de_la_personne_interrogee_compte(salon):
    cog = ai.Ai.__new__(ai.Ai)

    def message(auteur, reference=None):
        return SimpleNamespace(author=auteur, channel=SimpleNamespace(id=10), reference=reference)

    def attendre():
        cog._reponses_attendues = {10: (ai.time.monotonic() + 60, salon.admin.id)}

    assert cog._repond_a_la_question(message(salon.admin)) is False
    attendre()
    assert cog._repond_a_la_question(message(salon.membre)) is False  # une autre personne parle
    assert cog._repond_a_la_question(message(salon.admin)) is True
    assert cog._repond_a_la_question(message(salon.admin)) is False  # une seule chance
    attendre()
    assert cog._repond_a_la_question(message(salon.admin, reference=object())) is False  # répond à quelqu'un


def test_laisser_tomber_ne_cree_pas_de_role(salon):
    salon.dire(salon.admin, "fais un rôle")
    gere, [reponse] = salon.dire(salon.admin, "non laisse tomber")
    assert gere and reponse.content == "OK, j’oublie." and not salon.serveur.roles
    for nom in ("Humain", "Stop motion", "Rien à dire", "Non binaire"):
        assert not ai_actions.abandonne(nom)


def test_personne_ne_termine_la_demande_d_un_autre(salon):
    """Relecture de sécurité : un membre lançait la demande, l'admin qui répondait l'exécutait avec ses droits."""
    _, [question] = salon.dire(salon.admin, "fais un rôle")
    assert salon.dire(salon.staff, "Soumise2vortex", question) == (False, []) and not salon.serveur.roles
    assert salon.dire(salon.admin, "Soumise2vortex", question)[0] and len(salon.serveur.roles) == 1

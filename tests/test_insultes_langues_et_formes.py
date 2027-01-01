"""27/12/2026 : « est-ce que SentriX bloque les insultes dans toutes les langues et
écritures, même les petites formes, pas les mots entiers ? » Mesuré : non pour
l'arabe, la darija, le russe courant, « connaaaard », « f.d.p », « grosconnard ».
"""
from __future__ import annotations

import os
import time

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import pytest  # noqa: E402

from utils import insultes_complementaires as complements  # noqa: E402
from utils.moderation_dataset import MultilingualModerationDataset  # noqa: E402

DATASET = MultilingualModerationDataset()

BANAL = (
    "la connexion est lente", "je mange un petit concombre", "j'ai mis ma salopette", "heyyyy ça va",
    "noooon c'est pas vrai", "trooooop bien merciiii", "ta mere est gentille", "la batterie est morte",
    "r.i.p mon pote", "g g w p", "c'est a b c d e", "ma plante va crever",
    "please don't kill yourself, talk to someone", "ne te suicide pas on est là", "tu as du retard",
    "enc le fichier avec ffmpeg", "la hora es", "كلب صغير", "אני אוהב אותך", "कल मिलते हैं",
    "j'ai une mere et un chien", "nike air force", "j'ai pu te voir", "ce bi te parle", "j e t a i m e", "je te baise au foot",
    "il baisse le son", "a b c d e f g", "un abatardissement",
)


def _bloque(texte: str) -> bool:
    resultat = DATASET.match(texte)
    return resultat is not None and resultat.confidence >= 0.70


@pytest.mark.parametrize("texte", [
    # étirées, épelées, collées, coupées, fautes
    "allez dans image en vif votre owner et un zgeg wallah", "ta gueu le", "ta g ueule", "co nnard",
    "encu lé", "sal ope", "b a i s e", "b ite", "t g ses un serv random", "t g", "T.G", "connaaaard", "coooonnard", "f.d.p", "f d p", "n t m", "grosconnard",
    "gr0sconn4rd", "connardos", "niquetamerelapute", "connar", "conar", "batar", "tepu", "ta geule",
    # langues et écritures
    "stfu", "kys", "you retard", "hdp", "spierdalaj", "сука", "сууууука", "иди нахуй", "amk",
    "كس امك", "ابن الشرموطة", "يا كلب", "kos omak", "nik mok", "9ahba", "wld l9ahba", "死ね",
    "मादरचोद", "בן זונה", "μαλακα", "kankerlijer", "địt mẹ mày",
])
def test_insulte_qui_passait(texte):
    assert _bloque(texte), texte
    # Élargir ne doit pas toucher aux phrases ordinaires.
    assert [phrase for phrase in BANAL if _bloque(phrase)] == []


def test_chaque_entree_ajoutee_est_reellement_detectee():
    """Une abréviation peut réécrire une expression (« nik » -> « nique ») et la rendre muette."""
    entrees = (*complements.MOTS, *complements.EXPRESSIONS, *complements.ABREVIATIONS)
    muettes = [e for e in entrees if not _bloque(e) and complements.ABREVIATIONS.get(e) != "gueule"]
    assert muettes == []


def test_un_message_piege_reste_rapide():
    for texte in ("aaaabbbbcccc " * 300, "aabbccddeeff " * 300, "xconnardx " * 400, "a b c " * 650):
        debut = time.perf_counter()
        DATASET.match(texte)
        assert time.perf_counter() - debut < 0.25
    assert _bloque("xconnardx " * 400)


def test_bite_est_bloque_selon_le_contexte():
    """28-29/12/2026 : « centrix ban pas le mot bite », puis « selon le contexte ».

    Le mot était ignoré exprès (anglais « mordre »). Sans réponse de l'IA, il est supprimé.
    """
    import asyncio
    from unittest.mock import AsyncMock

    from tests.test_automod_live_matrix import _base_conf, _cog, _member, _message

    async def supprime(texte, avis=None):
        cog = _cog(_base_conf(antiinsult=1))
        cog.bot.prefix_cache = {1: "+"}
        cog.moderation_dataset = DATASET
        cog._insulte_selon_contexte = AsyncMock(return_value=avis)
        await cog.on_message(_message(_member(), texte))
        return cog._delete_and_warn.await_count == 1

    async def scenario():
        for texte in ("bite", "ma bite", "BITE", "b1te", "b.i.t.e", "biiiite", "un zgeg", "+bite ma bite", "+fun bite ma bite", "+social bites", "ma bite dog", "the zgeg"):
            assert await supprime(texte), texte
            assert await supprime(texte, avis=True), texte
        assert not await supprime("le prix baise encore", avis=False)
        for texte in ("j'habite ici", "the dog bite", "want a bite to eat?", "mosquito bite", "+bite <@123456789012345678>",
                      "+fun bite <@123456789012345678>", "+Social bite <@123456789012345678>"):
            assert not await supprime(texte), texte

    asyncio.run(scenario())


def test_une_expression_de_jeu_n_excuse_qu_elle_meme():
    """Revue de sécurité du 29/12/2026 : l'expression excusée faisait passer tout le message."""
    import asyncio

    from tests.test_automod_live_matrix import _base_conf, _cog, _member, _message

    assert DATASET.match("je te baise au foot mdr") is None
    assert DATASET.match("je te baise au foot sale batard") is not None

    # Le mot interdit excusé, les filtres suivants (ici les invitations) tournent encore.
    cog = _cog(_base_conf(antiinvite=1))
    cog.blacklist_words_cache[1] = ["baise"]
    cog.moderation_dataset = DATASET
    asyncio.run(cog.on_message(_message(_member(), "je te baise au foot https://discord.gg/abcdef")))
    assert cog._delete_and_warn.await_count == 1
    assert cog._delete_and_warn.await_args.args[2] != "blacklist_word"


def test_parler_de_la_mere_de_quelqu_un_en_hindi_n_est_pas_une_insulte():
    """Codex (PR 831) : « quel est le nom de ta mère ? » valait un mute."""
    assert DATASET.match("teri maa ka naam kya hai") is None
    assert DATASET.match("teri maa ka birthday kab hai") is None
    assert DATASET.match("teri maa ka bhosda").confidence >= 0.92


def test_ni_que_ordinaire_n_est_pas_l_insulte_coupee():
    """Codex (PR 831) : « ni que ta mère a tort » valait un mute."""
    for texte in ("je ne dis ni que ta mère a tort ni que ton père a raison",
                  "j'ai pas dit ça ni que ta mère avait tort", "Ni que ta mère a tort, ni que ton père a raison"):
        assert DATASET.match(texte) is None, texte
    for texte in ("ni que ta mère", "wsh ni que ta mere", "n i q u e ta mere"):
        assert DATASET.match(texte) is not None, texte


@pytest.mark.parametrize("texte", [
    # « @Drayko nktmr » (capture du 01/01/2027) : une famille, pas une liste de formes.
    "<@1303426483297194106> nktmr", "NKTMR", "nktmrrrr", "nktm", "nqtmr", "niktmr", "niqtm", "jnktm", "jntm",
    "nktmrlp", "nktamere", "nktgm", "nktrc", "nktmorts", "jbztmr", "bstmr", "n.k.t.m.r", "n k t m r", "n1ktmr",
    "nik tmr", "nk ta mere", "nique ta mr", "va nktmr", "nique ta m3re", "nique bien ta mere", "jnique ta mere",
    "tmrlp", "tmlap", "fdpt", "fdpute", "fils2pute", "fils 2 chien", "fils dpute", "ftgl", "ta gle",
    "J'ai trouvé ton @dr€ss€ je vais venir Nike ta daronne", "nike ta reum", "niquer ton père", "baise ta sœur",
    "nik tes parents", "niquez vos mères", "s@lope", "$alope", "sale put€", "n!que ta mère", "nique ta m€re!",
    "vatefairefoutre", "fck u", "t'es un déchet", "espèce de clochard", "sale attardé", "bande de putes",
])
def test_une_abreviation_inventee_est_reconnue(texte):
    assert _bloque(texte), texte


@pytest.mark.parametrize("texte", [
    "on joue tmr ?", "à tmr", "tmr 18h entrainement", "on les nique tmr 3-0", "c'est un jeu f2p", "nkt",
    "jsuis tkt", "nvm", "nike tm", "nikon", "nikita arrive", "nokia 3310", "sors les déchets", "ordure ménagère",
    "le chien est sale", "mon frère est autiste", "t'es autiste ?", "le mur est d'un blanc sale",
    "mes nike ta vu", "j'ai payé 20€ mes nike", "truc@machin.fr", "salut!ça va", "donne 5$ à ta sœur", "ma sœur arrive",
    "je baisse ta musique", "ton père baisse le son",
    "ferme la porte", "ta mere va bien ?", "ta race de chien préférée ?", "m4 et ak47", "1v1 en b4", "h1z1",
])
def test_les_mots_proches_des_abreviations_passent(texte):
    assert not _bloque(texte), texte


def test_aucun_mot_ordinaire_du_depot_ne_ressemble_a_une_abreviation():
    """Les familles sont des motifs : vérifiées sur tous les mots de la documentation."""
    import re
    from pathlib import Path

    racine = Path(__file__).resolve().parents[1]
    mots = {
        mot for fichier in (*racine.glob("*.md"), *racine.glob("docs/**/*.md"))
        for mot in re.findall(r"[a-z0-9]+", fichier.read_text(encoding="utf-8", errors="ignore").lower())
    }
    assert len(mots) > 1000
    assert sorted(mot for mot in mots if complements.sens_abrege(mot)) == []

"""23/12/2026 : SentriX écoute, répond et modère en vocal. Coupé par défaut."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import struct
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import aiohttp  # noqa: E402
import davey  # noqa: E402
import discord  # noqa: E402
import nacl.secret  # noqa: E402
import pytest  # noqa: E402
from Cryptodome.Hash import SHA256  # noqa: E402
from Cryptodome.PublicKey import ECC  # noqa: E402
from Cryptodome.Signature import DSS  # noqa: E402
from discord.gateway import DiscordVoiceWebSocket  # noqa: E402
from discord.voice_state import VoiceConnectionState  # noqa: E402

from cogs import ai, language_runtime, voix_ia  # noqa: E402
from utils import ai_actions, ai_service, premium, voix_reception as vr  # noqa: E402

CLE = bytes(range(32))


def paquet(charge: bytes, *, ssrc=42, numero=7, premier=0x80, extra=b"", corps=b"", type_=120, cle=CLE):
    entete = struct.pack(">BBHII", premier, type_, numero, 960, ssrc) + extra
    nonce = b"\x01\0\0\0"
    chiffre = nacl.secret.Aead(cle).encrypt(corps + charge, entete, nonce + bytes(20)).ciphertext
    return entete + chiffre + nonce


# ------------------------------------------------------------------ écoute

def test_dechiffre_un_paquet_simple_et_un_paquet_avec_extension():
    assert vr.dechiffrer(paquet(b"opus"), CLE) == (42, 7, b"opus")
    extension = paquet(b"opus", premier=0x90, extra=b"\xbe\xde" + struct.pack(">H", 2), corps=b"12345678")
    assert vr.dechiffrer(extension, CLE) == (42, 7, b"opus")


def test_ignore_le_controle_une_mauvaise_cle_et_un_paquet_altere():
    assert vr.dechiffrer(paquet(b"opus", type_=73), CLE) is None
    assert vr.dechiffrer(paquet(b"opus", cle=bytes(32)), CLE) is None
    abime = bytearray(paquet(b"opus"))
    abime[3] ^= 1  # l'en-tête est authentifié
    assert vr.dechiffrer(bytes(abime), CLE) is None
    assert vr.dechiffrer(b"court", CLE) is None


@pytest.fixture
def ecoute(monkeypatch):
    class Decodeur:
        def decode(self, trame, *, fec):
            return b"\x01\x02" * 1920  # 20 ms, 48 kHz, stéréo
    monkeypatch.setattr(vr, "_Flux", lambda: SimpleNamespace(
        decodeur=Decodeur(), pcm=bytearray(), numero=None, dernier=0.0))
    dave = SimpleNamespace(ready=True, decrypt=MagicMock(side_effect=lambda _m, _t, trame: trame))
    vc = SimpleNamespace(mode=vr.MODE, secret_key=list(CLE), _connection=SimpleNamespace(
        dave_protocol_version=1, dave_session=dave))
    oreille = vr.Ecoute(vc)
    asyncio.run(oreille.evenement(None, {"op": 5, "d": {"user_id": "777", "ssrc": 42, "speaking": 1}}))
    return SimpleNamespace(oreille=oreille, dave=dave)


def test_une_phrase_sort_quand_la_personne_se_tait(ecoute, monkeypatch):
    heure = [100.0]
    monkeypatch.setattr(vr.time, "monotonic", lambda: heure[0])
    for numero in range(50):
        ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", numero=numero))
    assert ecoute.oreille.phrases() == []  # elle parle encore
    heure[0] += vr.SILENCE_FIN + 0.1
    [(membre, wav, duree)] = ecoute.oreille.phrases()
    assert (membre, duree) == (777, 1.0)
    assert ecoute.dave.decrypt.call_args.args[0] == 777
    with wave.open(io.BytesIO(wav)) as fichier:
        assert (fichier.getframerate(), fichier.getnchannels()) == (16000, 1)
        assert abs(fichier.getnframes() - 16000) < 10
    assert ecoute.oreille.phrases() == []  # rien n'est gardé


def test_inconnu_paquet_en_double_et_depart(ecoute):
    ecoute.oreille.recevoir(paquet(b"voix", ssrc=99))
    assert not ecoute.oreille._flux
    for _ in range(2):
        ecoute.oreille.recevoir(paquet(b"voix", numero=65535))
    ecoute.oreille.recevoir(paquet(b"voix", numero=0))  # le compteur repart à zéro
    ecoute.oreille.recevoir(paquet(b"voix", numero=65535))  # en retard : ignoré
    assert len(ecoute.oreille._flux[42].pcm) == 3 * 3840
    asyncio.run(ecoute.oreille.evenement(None, {"op": 13, "d": {"user_id": "777"}}))
    assert not ecoute.oreille._flux and not ecoute.oreille.utilisateurs


def test_reconnait_qui_parle_par_sa_cle_quand_discord_ne_l_a_pas_annonce(ecoute):
    def decrypt(membre, _media, trame):
        if membre != 778:
            raise ValueError("Failed to decrypt: NoDecryptorForUser")
        return trame[:-2]
    ecoute.dave.decrypt, ecoute.dave.user_id = MagicMock(side_effect=decrypt), 1
    ecoute.dave.get_user_ids = lambda: [1, 777, 778]
    for numero in range(3):
        ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", ssrc=99, numero=numero))
    assert ecoute.oreille.utilisateurs[99] == 778
    assert len(ecoute.oreille._flux[99].pcm) == 3 * 3840
    assert [a.args[0] for a in ecoute.dave.decrypt.call_args_list] == [777, 778, 778, 778]  # jamais lui-même
    assert not ecoute.oreille.bilan["auteur inconnu"]


def test_un_auteur_deduit_est_oublie_si_sa_cle_n_ouvre_plus_le_flux(ecoute):
    proprietaire = [777]

    def decrypt(membre, _media, trame):
        if membre != proprietaire[0]:
            raise ValueError("non")
        return trame[:-2]
    ecoute.dave.decrypt, ecoute.dave.user_id, ecoute.dave.get_user_ids = decrypt, 1, lambda: [1, 777, 778]
    ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", ssrc=99, numero=1))
    proprietaire[0] = 778
    ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", ssrc=99, numero=2))
    assert 99 not in ecoute.oreille.utilisateurs and 99 not in ecoute.oreille._flux
    ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", ssrc=99, numero=3))
    assert ecoute.oreille.utilisateurs[99] == 778


def test_une_trame_non_dechiffree_ne_designe_personne(ecoute):
    ecoute.dave.user_id, ecoute.dave.get_user_ids = 1, lambda: [1, 777]  # rend la trame telle quelle
    ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", ssrc=99))
    assert 99 not in ecoute.oreille.utilisateurs and not ecoute.oreille._flux


def test_une_trame_que_personne_ne_peut_ouvrir_est_comptee_sans_auteur(ecoute):
    ecoute.dave.decrypt, ecoute.dave.user_id = MagicMock(side_effect=ValueError("non")), 1
    ecoute.dave.get_user_ids = lambda: [1, 777]
    ecoute.oreille.recevoir(paquet(b"voix\xfa\xfa", ssrc=99))
    assert 99 not in ecoute.oreille.utilisateurs and not ecoute.oreille._flux
    assert ecoute.oreille.bilan["auteur inconnu"] == 1


def test_la_voix_est_jouee_pendant_qu_elle_arrive():
    source = vr.SourceFlux()
    assert source.read() == b"\0" * 3840  # la suite arrive
    source.ajouter(b"\x05\0" * 2400)      # 100 ms à 24 kHz
    trames = [source.read() for _ in range(3)]
    assert all(len(t) == 3840 for t in trames) and any(trames[1])
    source.finir()
    while source.read():
        pass
    assert source.read() == b""


# ------------------------------------------------------------------ vrai chiffrement (DAVE)

SALON = 1234567890


class ServeurVocal:
    """La part de Discord : il signe l'arrivée des membres dans le groupe chiffré."""

    def __init__(self):
        self.cle = ECC.generate(curve="P-256")
        point = self.cle.pointQ
        publique = b"\x04" + int(point.x).to_bytes(32, "big") + int(point.y).to_bytes(32, "big")
        self.identite = self.v(publique) + struct.pack(">H", 1) + self.v(struct.pack(">Q", 1))

    @staticmethod
    def v(octets):
        n = len(octets)
        return (bytes([n]) if n < 64 else struct.pack(">H", 0x4000 | n)) + octets

    def ajout(self, cle_membre, epoque):
        contenu = (self.v(struct.pack(">Q", SALON)) + struct.pack(">QBI", epoque, 2, 0) + self.v(b"")
                   + struct.pack(">BH", 2, 1) + cle_membre)
        a_signer = self.v(b"MLS 1.0 FramedContentTBS") + self.v(struct.pack(">HH", 1, 1) + contenu)
        signature = DSS.new(self.cle, "fips-186-3", encoding="der").sign(SHA256.new(a_signer))
        return struct.pack(">HH", 1, 1) + contenu + self.v(signature)


def _connexion_reelle():
    """L'état et le WebSocket vocal de discord.py, sans réseau."""
    etat = VoiceConnectionState.__new__(VoiceConnectionState)
    etat.voice_client = SimpleNamespace(channel=SimpleNamespace(id=SALON), user=SimpleNamespace(id=1))
    etat.dave_session, etat.dave_protocol_version = None, 1
    etat.dave_pending_transitions, etat.dave_downgraded = {}, False
    ws = DiscordVoiceWebSocket.__new__(DiscordVoiceWebSocket)
    ws._connection, ws.send_binary, ws.send_as_json = etat, AsyncMock(), AsyncMock()
    etat.voice_client.ws = ws
    return etat, ws


def test_entend_vraiment_un_membre_a_travers_le_chiffrement_de_discord(monkeypatch):
    """Essai réel du 23/12/2026 : 1003 trames reçues en 20 s, aucune lisible."""
    append = davey.ProposalsOperationType.append
    serveur = ServeurVocal()

    async def scenario():
        etat, ws = _connexion_reelle()
        await etat.reinit_dave_session()
        cle_bot = ws.send_binary.await_args.args[1]
        await ws.received_binary_message(b"\0\1" + bytes([ws.MLS_EXTERNAL_SENDER]) + serveur.identite)

        kam = davey.DaveSession(1, 777, SALON)
        kam.get_serialized_key_package()
        kam.set_external_sender(serveur.identite)
        accueil = kam.process_proposals(append, serveur.v(serveur.ajout(cle_bot, 0)))
        kam.process_commit(accueil.commit)
        kam.prepare_transition(0, 1)  # le client Discord, lui, active ses clés
        await ws.received_binary_message(
            b"\0\2" + bytes([ws.MLS_WELCOME]) + struct.pack(">H", 5) + accueil.welcome)
        await ws.received_message({"op": ws.DAVE_EXECUTE_TRANSITION, "d": {"transition_id": 5}})

        # Un troisième membre arrive : les clés changent pour tout le monde.
        lea = davey.DaveSession(1, 778, SALON)
        cle_lea = lea.get_serialized_key_package()
        lea.set_external_sender(serveur.identite)
        propositions = serveur.v(serveur.ajout(cle_lea, 1))
        etat.dave_session.process_proposals(append, propositions)
        accueil = kam.process_proposals(append, propositions)
        kam.process_commit(accueil.commit)
        kam.prepare_transition(0, 1)
        await ws.received_binary_message(
            b"\0\3" + bytes([ws.MLS_ANNOUNCE_COMMIT_TRANSITION]) + struct.pack(">H", 6) + accueil.commit)
        await ws.received_message({"op": ws.DAVE_EXECUTE_TRANSITION, "d": {"transition_id": 6}})
        lea.process_welcome(accueil.welcome)
        lea.prepare_transition(0, 1)
        return etat, kam, lea
    etat, kam, lea = asyncio.run(scenario())

    decodees = []
    monkeypatch.setattr(vr, "_Flux", lambda: SimpleNamespace(pcm=bytearray(), numero=None, dernier=0.0, decodeur=(
        SimpleNamespace(decode=lambda trame, **_k: decodees.append(trame) or b"\0" * 3840))))
    oreille = vr.Ecoute(SimpleNamespace(mode=vr.MODE, secret_key=list(CLE), _connection=etat))
    oreille.recevoir(paquet(kam.encrypt_opus(b"\x78 parole de kam"), ssrc=50))
    oreille.recevoir(paquet(lea.encrypt_opus(b"\x78 parole de lea"), ssrc=51))
    assert decodees == [b"\x78 parole de kam", b"\x78 parole de lea"], dict(oreille.bilan)
    assert oreille.utilisateurs == {50: 777, 51: 778}

    # Et dans l'autre sens : les membres entendent SentriX (et la musique).
    assert etat.can_encrypt
    trame = etat.dave_session.encrypt_opus(b"\x78 parole de SentriX")
    for membre in (kam, lea):
        assert membre.decrypt(1, davey.MediaType.audio, trame) == b"\x78 parole de SentriX"


# ------------------------------------------------------------------ le cog

@pytest.fixture
def scene(monkeypatch):
    lignes = {}

    async def execute(sql, params=()):
        if sql.startswith("INSERT INTO voix_ia"):
            lignes[params[0]] = {"enabled": params[1], "channel_id": params[2]}
    db = SimpleNamespace(
        execute=execute, fetchone=AsyncMock(side_effect=lambda _s, p: lignes.get(p[0])),
        fetchall=AsyncMock(return_value=[]), get_guild_config=AsyncMock(return_value=None))
    automod = SimpleNamespace(
        get_automod_cached=AsyncMock(return_value={"antiinsult": 1}),
        moderation_dataset=SimpleNamespace(match=lambda t: SimpleNamespace(confidence=0.95) if "fdp" in t else None),
        security_filter_applies_to=AsyncMock(return_value=True), _admin_exempte=AsyncMock(return_value=False),
        _proprietaire_protege=AsyncMock(return_value=False), _insulte_selon_contexte=AsyncMock(return_value=True),
        _maybe_escalate=AsyncMock(return_value=("mute", 2)), log_action=AsyncMock())
    musique = SimpleNamespace(queues={}, _advance=AsyncMock())
    cogs = {"Automod": automod, "Music": musique}
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=1), get_cog=cogs.get)
    monkeypatch.setattr(ai_service, "get_client", lambda: object())
    monkeypatch.setattr(ai_service, "get_settings", AsyncMock(return_value={"enabled": True}))
    monkeypatch.setattr(ai_service, "limite_atteinte", AsyncMock(return_value=None))
    monkeypatch.setattr(ai_service, "record_usage", AsyncMock())
    monkeypatch.setattr(language_runtime, "get_language", AsyncMock(return_value="fr"))
    monkeypatch.setattr(voix_ia, "assurer_opus", lambda: True)
    # 25/12/2026 : la voix est réservée à Premium ; ces tests décrivent un serveur abonné.
    monkeypatch.setattr(premium, "est_premium", AsyncMock(return_value=True))

    guild = SimpleNamespace(id=2, me=object(), voice_client=None)
    membre = SimpleNamespace(id=777, bot=False, mention="<@777>", display_name="kam", guild=guild)
    guild.get_member = lambda _i: membre
    vc = MagicMock(spec=vr.ClientVocal)
    vc.ecoute, vc._connection, vc.guild = MagicMock(phrases=lambda: []), MagicMock(), guild
    vc.is_playing.return_value = vc.is_paused.return_value = False
    vc.is_connected.return_value = True

    async def partir(**_k):
        guild.voice_client = None
    vc.disconnect = AsyncMock(side_effect=partir)
    droits = SimpleNamespace(view_channel=True, connect=True, speak=True)
    salon = SimpleNamespace(id=9, guild=guild, members=[membre], mention="<#9>",
                            permissions_for=lambda _m: droits, send=AsyncMock())

    async def connecter(**_k):
        guild.voice_client = vc
        return vc
    salon.connect = AsyncMock(side_effect=connecter)
    vc.channel = salon
    guild.get_channel = lambda _i: salon
    cog = voix_ia.VoixIA(bot)
    cog.parler = AsyncMock(return_value="Salut !")
    return SimpleNamespace(cog=cog, bot=bot, guild=guild, salon=salon, vc=vc, membre=membre,
                           automod=automod, musique=musique)


def jouer(scene, *etapes, active=True):
    async def scenario():
        if active:
            await voix_ia.regler(scene.bot, 2, True, 9)
        for etape in etapes:
            await etape()
            await asyncio.sleep(0)
        for session in scene.cog.sessions.values():
            session.tache.cancel()
    asyncio.run(scenario())


def test_coupee_par_defaut(scene):
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), active=False)
    scene.salon.connect.assert_not_awaited()


def test_previent_les_membres_avant_d_ecouter(scene):
    ordre = []
    scene.salon.send.side_effect = lambda *a, **_k: ordre.append(a[0]) or AsyncMock()
    scene.vc._connection.add_socket_listener.side_effect = lambda _c: ordre.append("écoute")
    jouer(scene, lambda: scene.cog.ajuster(scene.guild))
    assert "transcrites par une IA" in ordre[0] and ordre[1] == "écoute"
    scene.cog.parler.assert_not_awaited()  # il ne parle que si on l'appelle


def test_n_ecoute_pas_si_l_avis_est_refuse(scene):
    scene.salon.send.side_effect = discord.HTTPException(MagicMock(status=403), "non")
    jouer(scene, lambda: scene.cog.ajuster(scene.guild))
    scene.vc._connection.add_socket_listener.assert_not_called()
    assert not scene.cog.sessions and scene.guild.voice_client is None


def test_part_quand_le_salon_est_vide_et_ne_revient_pas_si_on_le_sort(scene):
    async def vider():
        scene.salon.members = []
        await scene.cog.ajuster(scene.guild)
        assert scene.guild.voice_client is None
        scene.salon.members = [scene.membre]
        await scene.cog.ajuster(scene.guild)

    async def expulser():
        scene.guild.voice_client = None
        await scene.cog.ajuster(scene.guild)
        await scene.cog.ajuster(scene.guild)
        assert scene.salon.connect.await_count == 2

    async def rappeler():
        assert await scene.cog.venir(scene.salon)
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), vider, expulser, rappeler)
    assert scene.salon.connect.await_count == 3


# 23/12/2026 : la musique, épinglée jour et nuit sur les vrais serveurs, tenait la seule place
# vocale et la voix de l'IA ne démarrait jamais ; ce test exigeait qu'elle lui cède la place.
@pytest.fixture
def musique_en_place(scene):
    vc = MagicMock(spec=discord.VoiceClient)
    vc.ecoute, vc._connection = MagicMock(phrases=lambda: []), MagicMock()
    vc.guild, vc.channel = scene.guild, scene.salon
    vc.is_connected.return_value = True
    scene.guild.voice_client = vc
    scene.musique.queues[2] = SimpleNamespace(tracks=[], current=None, keep_connected=True, voice_client=vc)
    return vc


def test_ecoute_par_la_connexion_de_la_musique_sans_jamais_la_couper(scene, musique_en_place):
    async def couper():
        assert scene.cog.sessions[2].vc is musique_en_place
        scene.salon.send.assert_awaited_once()  # les membres sont prévenus là aussi
        await scene.cog.ajuster(scene.guild)
        scene.salon.send.assert_awaited_once()
        await voix_ia.regler(scene.bot, 2, False, 9)
        await scene.cog.ajuster(scene.guild)
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), couper)
    scene.salon.connect.assert_not_awaited()
    musique_en_place._connection.add_socket_listener.assert_called_once()
    musique_en_place._connection.remove_socket_listener.assert_called_once()
    musique_en_place.disconnect.assert_not_called()
    assert not scene.cog.sessions


def test_n_ecoute_pas_un_salon_de_musique_qui_n_est_pas_choisi_sauf_demande(scene, musique_en_place):
    scene.salon.id = 12

    async def demander():
        assert not scene.cog.sessions
        assert await scene.cog.venir(scene.salon)
        await scene.cog.ajuster(scene.guild)
        assert scene.cog.sessions[2].salon_id == 12
        scene.salon.connect.assert_not_awaited()  # la musique tient déjà la connexion
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), demander)
    scene.salon.send.assert_awaited_once()


def test_la_reponse_ne_suit_pas_la_musique_dans_un_autre_salon(scene, musique_en_place):
    autre = SimpleNamespace(id=12, guild=scene.guild, members=[scene.membre], send=AsyncMock())
    musique_en_place.is_playing.return_value = musique_en_place.is_paused.return_value = False
    fini = []

    async def scenario():
        parle, jamais = asyncio.Event(), asyncio.Event()

        async def parler(*_a):
            parle.set()
            await jamais.wait()
            fini.append("réponse dite dans l'autre salon")
        scene.cog.parler = parler
        scene.cog.transcrire = AsyncMock(return_value="SentriX raconte")
        await voix_ia.regler(scene.bot, 2, True, 9)
        musique_en_place.ecoute.phrases = MagicMock(side_effect=[[(777, b"wav", 1.0)]] + [[]] * 99)
        await scene.cog.ajuster(scene.guild)
        await asyncio.wait_for(parle.wait(), 5)
        [travail] = scene.cog.sessions[2].travaux
        musique_en_place.channel = autre
        await scene.cog.ajuster(scene.guild)
        interrompue = travail.cancelled()
        jamais.set()
        await asyncio.gather(travail, return_exceptions=True)
        assert interrompue
    asyncio.run(scenario())
    assert not fini and not scene.cog.sessions
    musique_en_place.disconnect.assert_not_called()


def test_toute_connexion_vocale_note_qui_parle_sans_pouvoir_casser_la_musique():
    client = SimpleNamespace(loop=asyncio.new_event_loop())
    vc = discord.VoiceClient(SimpleNamespace(loop=client.loop, _connection=MagicMock()), MagicMock())
    assert vc._connection.hook == vc.ecoute.evenement
    client.loop.run_until_complete(vc._connection.hook(None, {"op": 5, "d": {"user_id": "7", "ssrc": 3}}))
    client.loop.run_until_complete(vc._connection.hook(None, {"op": 5, "d": ["inattendu"]}))
    assert vc.ecoute.utilisateurs == {3: 7}
    client.loop.close()


def test_desactiver_coupe_l_ecoute_sans_couper_la_musique(scene):
    async def desactiver():
        scene.musique.queues[2] = SimpleNamespace(tracks=[], current="titre", keep_connected=True, voice_client=scene.vc)
        await voix_ia.regler(scene.bot, 2, False, 9)
        await scene.cog.ajuster(scene.guild)
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), desactiver)
    scene.vc._connection.remove_socket_listener.assert_called_once_with(scene.vc.ecoute.recevoir)
    scene.vc.disconnect.assert_not_awaited()
    assert not scene.cog.sessions


def _dire(scene, texte):
    async def etape():
        session = scene.cog.sessions.get(2) or voix_ia.Session(scene.vc)
        session.tache = session.tache or asyncio.create_task(asyncio.sleep(0))
        scene.cog.sessions[2] = session
        scene.cog.transcrire = AsyncMock(return_value=texte)
        await scene.cog._traiter(session, scene.membre, b"wav", 2.0)
    return etape


@pytest.mark.parametrize("texte", ["SentriX, quelle heure est-il ?", "hé sentrix t'es là", "Dis donc, Centrix !",
                                   "Cent tricks, tu m'entends ?", "Cintrix ?"])
def test_repond_quand_la_phrase_commence_par_son_nom(scene, texte):
    jouer(scene, _dire(scene, "on joue à quoi ce soir"), _dire(scene, texte))
    scene.cog.parler.assert_awaited_once()
    assert "kam : on joue à quoi ce soir" in scene.cog.parler.await_args.args[2]


def test_reconnait_son_nom_mal_transcrit_mais_pas_les_mots_voisins():
    # 25/12/2026 : « Sentryx » (écrit ainsi par la transcription) ne le réveillait pas, et
    # « c'est SentriX qui… » le faisait parler pour rien.
    appels = ("Sentryx, est-ce que je peux mettre du son", "Santrix mets pause", "Saint-Rix, coupe", "Cendrix, stop",
              "Sentrex, volume", "Sen-Tryx ?", "Euh, bon, SentriX, mets Ninho", "S'il te plaît SentriX",
              "SentriX est-ce que tu dors", "SentriX il est quelle heure")
    autres = ("c'est SentriX qui l'a banni", "je crois SentriX dort", "SentriX est bugué", "SentriX n'entend rien",
              "Cédric, viens", "Hendrix c'est lourd", "regarde ce T-Rex", "c'est triste", "sans risque")
    assert [t for t in appels if not voix_ia._APPEL.search(t)] == []
    assert [t for t in autres if voix_ia._APPEL.search(t)] == []


def test_une_reponse_ne_peut_pas_durer(scene, monkeypatch):
    Socket = _fausse_voix(monkeypatch)
    Socket.envois.clear()
    asyncio.run(voix_ia.VoixIA.parler(scene.cog, scene.vc, voix_ia.CONSIGNE, "salut"))
    assert Socket.envois[-1]["response"]["max_output_tokens"] <= 400  # 20 s de voix
    assert "UNE seule phrase" in Socket.envois[0]["session"]["instructions"]


def test_un_titre_deja_en_train_de_se_lancer_n_est_pas_double(scene):
    async def scenario():
        verrou = asyncio.Lock()
        scene.musique.queues[2] = SimpleNamespace(tracks=[1], current=None, advance_lock=verrou)
        async with verrou:
            await scene.cog.rendre_la_musique(scene.guild)
    asyncio.run(scenario())
    scene.musique._advance.assert_not_awaited()


def test_se_tait_si_on_parle_de_lui_ou_apres_une_reponse(scene):
    # 23/12/2026 : « SentriX ? » tout seul attend désormais une suite (voir le test suivant),
    # la phrase d'appel est donc complète ici.
    jouer(scene, _dire(scene, "je crois que le bot SentriX est bugué"), _dire(scene, "SentriX ça va ?"),
          _dire(scene, "et toi alors ?"))
    scene.cog.parler.assert_awaited_once()


def test_son_nom_puis_une_pause_la_phrase_suivante_lui_est_adressee(scene):
    jouer(scene, _dire(scene, "SentriX…"), _dire(scene, "mets du Ninho"), _dire(scene, "bref, on y va"))
    assert scene.cog.parler.await_count == 2  # une seule suite, pas toute la conversation


# ------------------------------------------------------------------ agir

@pytest.fixture
def gestes(scene):
    """Ce que SentriX exécute quand le modèle appelle un outil."""
    ia = SimpleNamespace(_invoke_command_line=AsyncMock(return_value=True),
                         _invoke_natural_command=AsyncMock(return_value=True), vocal=[])

    async def naturel(*_a):
        ia.vocal.append(ai.DEMANDE_VOCALE.get())
        return True
    ia._invoke_natural_command.side_effect = naturel
    anciens = scene.bot.get_cog
    scene.bot.get_cog = lambda nom: ia if nom == "Ai" else anciens(nom)

    avis = discord.Message.__new__(discord.Message)
    avis.id, avis.author, avis.content, avis.channel = 55, "bot", "avis", scene.salon
    scene.salon.send.return_value = avis

    def demander(texte, *appels, dit="Je lance ça"):
        async def parler(_vc, _consigne, _texte, _ligne, muet, liste):
            ia.muet = muet
            liste.extend(appels)
            return dit
        scene.cog.parler = parler

        async def finir():
            await asyncio.gather(*scene.cog._actions)

        async def avec_avis():
            session = scene.cog.sessions[2]
            session.avis = avis
        jouer(scene, lambda: scene.cog.ajuster(scene.guild), avec_avis, _dire(scene, texte), finir)
    ia.demander, ia.avis = demander, avis
    return ia


@pytest.mark.parametrize("choix, commande", [
    ({"geste": "jouer", "recherche": "Ninho\nJefe"}, "+music play Ninho Jefe"),
    ({"geste": "suivant"}, "+music skip"), ({"geste": "volume", "volume": 300}, "+music volume 100"),
])
def test_la_musique_demandee_a_l_oral_passe_par_la_commande_au_nom_de_la_personne(scene, gestes, choix, commande):
    gestes.demander("SentriX, mets la musique", ("musique", choix))
    [appel] = gestes._invoke_command_line.await_args_list
    message, ligne = appel.args
    assert ligne == commande and message.author is scene.membre  # ses permissions, pas celles du bot
    assert gestes.avis.author == "bot" and message.id != gestes.avis.id  # sinon l'ordre suivant est ignoré
    assert (discord.utils.utcnow() - message.created_at).total_seconds() < 60  # délais entre commandes


def test_pendant_un_titre_il_obeit_sans_parler(scene, gestes):
    scene.vc.is_playing.return_value = True
    gestes.demander("SentriX, mets pause", ("musique", {"geste": "pause"}))
    assert gestes.muet
    gestes._invoke_command_line.assert_awaited_once()


def test_une_autre_demande_suit_le_chemin_de_l_ecrit_sans_son_nom(scene, gestes):
    gestes.demander("SentriX, ouvre un ticket", ("action", {}))
    assert gestes._invoke_natural_command.await_args.args[1:] == ("ouvre un ticket", "+")
    assert gestes.vocal == [True] and not ai.DEMANDE_VOCALE.get()


def test_la_demande_reste_celle_de_la_personne_qui_parle(scene):
    """Pendant l'attente, une autre voix ne doit pas prendre sa place (ni ses permissions)."""
    async def limite(*_a):
        scene.cog.sessions[2].propos.append(("Intrus", "SentriX, mets du bruit"))
    ai_service.limite_atteinte.side_effect = limite
    jouer(scene, _dire(scene, "SentriX, mets du Ninho"))
    recu = scene.cog.parler.await_args.args[2]
    assert recu.endswith("kam : SentriX, mets du Ninho") and "Intrus" not in recu


def test_un_role_non_autorise_pour_l_ia_ne_commande_pas_a_l_oral(scene):
    ai_service.get_settings.return_value = {"enabled": True, "allowed_role_ids": [5]}
    jouer(scene, _dire(scene, "SentriX, mets du Ninho"))
    scene.cog.parler.assert_not_awaited()
    scene.membre.roles = [SimpleNamespace(id=5)]
    jouer(scene, _dire(scene, "SentriX, mets du Ninho"))
    scene.cog.parler.assert_awaited_once()


@pytest.mark.parametrize("bloquee", [False, True])
def test_une_ligne_ouverte_d_avance_en_panne_est_rappelee(scene, monkeypatch, bloquee):
    _fausse_voix(monkeypatch)
    monkeypatch.setattr(voix_ia, "ATTENTE_LIGNE", 0.01)

    async def scenario():
        async def panne():
            if bloquee:
                await asyncio.sleep(3600)
            raise voix_ia.aiohttp.ClientConnectionError("coupée")
        return await asyncio.wait_for(voix_ia.VoixIA.parler(
            scene.cog, scene.vc, "consigne", "bonjour", asyncio.create_task(panne())), 3)
    assert asyncio.run(scenario())


def test_le_prefixe_du_serveur_vaut_des_le_premier_ordre(scene, gestes):
    """Après un démarrage le cache est vide : « +music pause » n'existait pas sur un serveur en « ! »."""
    scene.bot.db.get_guild_config = AsyncMock(return_value={"prefix": "!"})
    gestes.demander("SentriX, mets pause", ("musique", {"geste": "pause"}))
    assert gestes._invoke_command_line.await_args.args[1] == "!music pause"


def test_couper_la_voix_arrete_aussi_l_action_en_cours(scene, gestes):
    faites = []

    async def lente(*_a):
        await asyncio.sleep(0.05)
        faites.append("musique lancée")
        return True

    async def couper():
        await asyncio.sleep(0)
        await scene.cog.quitter(2, coupee=True)
        await asyncio.sleep(0.1)

    gestes._invoke_command_line.side_effect = lente

    async def scenario():
        session = SimpleNamespace(avis=gestes.avis, salon=scene.salon)
        tache = asyncio.create_task(scene.cog.agir(session, scene.membre, "SentriX, mets Ninho",
                                                   [("musique", {"geste": "jouer", "recherche": "Ninho"})]))
        scene.cog._actions[tache] = 2
        await couper()
    asyncio.run(scenario())
    assert faites == []


def test_une_demande_incomprise_est_dite_dans_le_tchat(scene, gestes):
    gestes.demander("SentriX, mets", ("musique", {"geste": "jouer"}))
    gestes._invoke_command_line.assert_not_awaited()
    assert "pas compris" in scene.salon.send.await_args.args[0]


@pytest.mark.parametrize("vocal", [True, False])
def test_une_demande_orale_qui_change_le_serveur_demande_un_clic(vocal):
    cog = object.__new__(ai.Ai)
    cog.bot = SimpleNamespace(user=None)
    cog._pending_actions = {}
    # 01/01/2027 : le droit est vérifié avant tout ; la personne qui parle doit donc l'avoir ici.
    auteur = SimpleNamespace(id=1, guild_permissions=discord.Permissions(manage_channels=True))
    message = SimpleNamespace(guild=None, author=auteur, reply=AsyncMock())
    action = ai_actions.ParsedAction("channel.create_text", {"name": "jeux"}, confidence=99, source="local")

    class Execute(Exception):
        pass
    cog._execute_native_action = AsyncMock(side_effect=Execute)

    async def scenario():
        ai.DEMANDE_VOCALE.set(vocal)
        await cog._handle_parsed_action(message, action, "+")
    if vocal:
        asyncio.run(scenario())
        assert "Confirmation requise" in message.reply.await_args.kwargs["embed"].title
    else:
        with pytest.raises(Execute):
            asyncio.run(scenario())


def test_la_musique_demandee_pendant_la_reponse_demarre_apres(scene):
    file = SimpleNamespace(tracks=[1], current=None, keep_connected=False, voice_client=None,
                           advance_lock=asyncio.Lock())
    scene.musique.queues[2] = file
    jouer(scene, _dire(scene, "SentriX raconte"))
    scene.musique._advance.assert_awaited_once_with(file)


def test_plafond_atteint_n_envoie_plus_rien_et_le_dit_une_fois(scene, monkeypatch):
    monkeypatch.setattr(voix_ia, "MINUTES_PAR_JOUR", 0)
    jouer(scene, _dire(scene, "SentriX ?"), _dire(scene, "SentriX ?"))
    scene.cog.transcrire.assert_not_awaited()
    scene.salon.send.assert_awaited_once()


def test_la_musique_demarre_aussi_si_la_voix_echoue(scene):
    file = SimpleNamespace(tracks=[1], current=None, keep_connected=False, voice_client=None,
                           advance_lock=asyncio.Lock())
    scene.musique.queues[2] = file
    scene.cog.parler.side_effect = RuntimeError("OpenAI en panne")
    jouer(scene, _dire(scene, "SentriX raconte"))
    scene.musique._advance.assert_awaited_once_with(file)


def test_changer_de_salon_dans_setup_deplace_sentrix(scene):
    ancien = scene.salon
    autre = SimpleNamespace(id=10, guild=scene.guild, members=[scene.membre], send=AsyncMock(),
                            permissions_for=ancien.permissions_for)

    async def connecter_autre(**_k):
        scene.vc.channel, scene.guild.voice_client = autre, scene.vc
        return scene.vc
    autre.connect = connecter_autre
    scene.guild.get_channel = lambda i: {9: ancien, 10: autre}[i]

    async def changer():
        await voix_ia.regler(scene.bot, 2, True, 10)
        await scene.cog.ajuster(scene.guild)
        scene.vc.disconnect.assert_awaited_once()
        autre.send.assert_awaited_once()  # les membres du nouveau salon sont prévenus

    async def sans_changement():
        await scene.cog.ajuster(scene.guild)
        scene.vc.disconnect.assert_awaited_once()
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), changer, sans_changement)


def test_desactiver_annule_une_phrase_deja_envoyee(scene):
    async def scenario():
        envoi = asyncio.Event()

        async def transcrire(*_a):
            envoi.set()
            await asyncio.sleep(3600)
        scene.cog.transcrire = transcrire
        await voix_ia.regler(scene.bot, 2, True, 9)
        scene.vc.ecoute.phrases = MagicMock(side_effect=[[(777, b"wav", 1.0)]] + [[]] * 99)
        await scene.cog.ajuster(scene.guild)
        await asyncio.wait_for(envoi.wait(), 5)
        [travail] = scene.cog.sessions[2].travaux
        await voix_ia.regler(scene.bot, 2, False, 9)
        await scene.cog.ajuster(scene.guild)
        assert travail.cancelled()
    asyncio.run(scenario())


def test_quitter_le_salon_n_efface_pas_l_insulte_deja_dite(scene):
    async def scenario():
        envoi, suite = asyncio.Event(), asyncio.Event()

        async def transcrire(*_a):
            envoi.set()
            await suite.wait()
            return "SentriX sale fdp"
        scene.cog.transcrire = transcrire
        await voix_ia.regler(scene.bot, 2, True, 9)
        scene.vc.ecoute.phrases = MagicMock(side_effect=[[(777, b"wav", 1.0)]] + [[]] * 99)
        await scene.cog.ajuster(scene.guild)
        await asyncio.wait_for(envoi.wait(), 5)
        travaux = list(scene.cog.sessions[2].travaux)
        scene.salon.members = []
        await scene.cog.ajuster(scene.guild)
        assert not scene.cog.sessions
        suite.set()
        await asyncio.gather(*travaux)
    asyncio.run(scenario())
    scene.automod._maybe_escalate.assert_awaited_once()
    scene.automod.log_action.assert_awaited_once()
    scene.cog.parler.assert_not_awaited()


def test_une_sanction_commencee_va_jusqu_au_journal(scene):
    async def scenario():
        commencee, suite = asyncio.Event(), asyncio.Event()

        async def escalader(*_a):
            commencee.set()
            await suite.wait()
            return "mute", 2
        scene.automod._maybe_escalate = escalader
        scene.salon.send.side_effect = discord.HTTPException(MagicMock(status=403), "non")
        session = voix_ia.Session(scene.vc)
        travail = asyncio.create_task(scene.cog.moderer(session, scene.membre, "sale fdp"))
        await asyncio.wait_for(commencee.wait(), 5)
        travail.cancel()
        suite.set()
        await asyncio.gather(travail, *scene.cog._sanctions, return_exceptions=True)
    asyncio.run(scenario())
    scene.automod.log_action.assert_awaited_once()


def test_retirer_le_salon_ou_le_changer_pendant_la_connexion_est_pris_en_compte(scene):
    vrai = scene.salon.connect.side_effect

    async def connecter(**k):
        await voix_ia.regler(scene.bot, 2, True, None)  # retiré pendant la connexion
        return await vrai(**k)
    scene.salon.connect.side_effect = connecter
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), lambda: scene.cog.ajuster(scene.guild))
    scene.vc.disconnect.assert_awaited_once()
    assert not scene.cog.sessions


def test_un_serveur_ne_prend_que_la_moitie_du_budget():
    budget = voix_ia.Budget()
    assert budget.prendre("minutes", 1, 45, 90) and not budget.prendre("minutes", 1, 1, 90)
    assert budget.prendre("minutes", 2, 45, 90) and not budget.prendre("minutes", 3, 1, 90)


def test_insulte_en_vocal_sanctionnee_et_journalisee(scene):
    jouer(scene, _dire(scene, "SentriX dis-lui que c'est un fdp"))
    scene.automod._maybe_escalate.assert_awaited_once_with(scene.guild, scene.membre, "Insulte en vocal")
    scene.automod.log_action.assert_awaited_once()
    scene.cog.parler.assert_not_awaited()


@pytest.mark.parametrize("nom, valeur", [
    ("get_automod_cached", {"antiinsult": 0}), ("security_filter_applies_to", False),
    ("_admin_exempte", True), ("_proprietaire_protege", True),
    ("_insulte_selon_contexte", False), ("_insulte_selon_contexte", None),
])
def test_pas_de_sanction_si_coupe_exempte_ou_non_confirme(scene, nom, valeur):
    getattr(scene.automod, nom).return_value = valeur
    jouer(scene, _dire(scene, "sale fdp"))
    scene.automod._maybe_escalate.assert_not_awaited()


def test_les_vraies_regles_d_automod_acceptent_une_phrase_dite(scene, monkeypatch):
    """Le vrai AutoMod, pas un double : une erreur d'attribut couperait la modération sans bruit."""
    from cogs.automod import AutoMod

    vrai = AutoMod(SimpleNamespace(user=SimpleNamespace(id=1), db=MagicMock()))
    vrai.get_security_filter_policy_cached = AsyncMock(
        return_value={"strict_channel_ids": set(), "role_ids": set(), "member_ids": set()})
    vrai.get_immunity_override_cached = AsyncMock(return_value=None)
    vrai.get_exempt_roles_cached = AsyncMock(return_value=set())
    vrai.get_ignored_channels_cached = AsyncMock(return_value=set())
    for nom in ("security_filter_applies_to", "_insulte_selon_contexte", "moderation_dataset"):
        monkeypatch.setattr(scene.automod, nom, getattr(vrai, nom))
    generer = AsyncMock(return_value=SimpleNamespace(ok=True, text="OFFENSANT"))
    monkeypatch.setattr(ai_service, "generate", generer)
    # Un vrai Member : sans lui, les exemptions par rôle ne seraient jamais lues.
    membre = MagicMock(spec=discord.Member)
    membre.id, membre.bot, membre.guild, membre.roles, membre.display_name = 777, False, scene.guild, [], "kam"
    membre.mention, membre.guild_permissions = "<@777>", discord.Permissions.none()
    scene.guild.owner_id = 1
    scene.membre = membre

    jouer(scene, _dire(scene, "il a encore perdu"), _dire(scene, "ferme ta gueule sale fils de pute"))
    scene.automod._maybe_escalate.assert_awaited_once()
    assert "kam : il a encore perdu" in generer.await_args.args[0]


# ------------------------------------------------------------------ OpenAI

def _fausse_voix(monkeypatch):
    evenements = [
        {"type": "response.output_audio.delta", "delta": base64.b64encode(b"\x05\0" * 2400).decode()},
        {"type": "response.output_audio_transcript.done", "transcript": "Bien et toi ?"},
        {"type": "response.done", "response": {"status": "completed", "output": [
            {"type": "message"},
            {"type": "function_call", "name": "musique", "arguments": '{"geste": "pause"}'},
            {"type": "function_call", "name": "musique", "arguments": '{"geste": "jou'}]}},
    ]

    class Socket:
        envois: list = []

        def __await__(self):  # 23/12/2026 : la ligne s'ouvre d'avance, donc « await » puis « with »
            yield from ()
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def send_json(self, charge):
            self.envois.append(charge)

        async def __aiter__(self):
            for evenement in evenements:
                yield SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(evenement))
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", lambda *_a, **_k: Socket())
    return Socket


def test_parler_joue_le_son_recu(scene, monkeypatch):
    Socket = _fausse_voix(monkeypatch)
    dit = asyncio.run(voix_ia.VoixIA.parler(scene.cog, scene.vc, "consigne", "salut"))
    assert dit == "Bien et toi ?"
    assert [e["type"] for e in Socket.envois] == ["session.update", "conversation.item.create", "response.create"]
    assert any(scene.vc.play.call_args.args[0].read())


def test_parler_rend_les_actions_demandees_et_reflechit_au_minimum(scene, monkeypatch):
    Socket, appels = _fausse_voix(monkeypatch), []
    Socket.envois.clear()
    asyncio.run(voix_ia.VoixIA.parler(scene.cog, scene.vc, "consigne", "pause", None, False, appels))
    assert appels == [("musique", {"geste": "pause"})]  # un appel coupé est ignoré
    session = Socket.envois[0]["session"]
    assert session["reasoning"] == {"effort": "minimal"}
    assert [o["name"] for o in session["tools"]] == ["musique", "action"]


def test_une_reponse_deja_recue_se_tait_quand_on_l_interrompt(scene, monkeypatch):
    _fausse_voix(monkeypatch)
    scene.vc.play.side_effect = lambda source: setattr(scene.vc, "source", source)
    scene.vc.is_playing.return_value = True

    async def scenario():
        parole = asyncio.create_task(voix_ia.VoixIA.parler(scene.cog, scene.vc, "consigne", "salut"))
        await asyncio.sleep(0.05)
        assert not parole.done()  # tout est reçu, SentriX finit de parler
        parole.cancel()
        await asyncio.gather(parole, return_exceptions=True)
    asyncio.run(scenario())
    scene.vc.stop.assert_called_once()


def test_transcription_envoie_langues_et_nom(scene, monkeypatch):
    import httpx2
    import openai

    recu = []

    async def repondre(requete):
        recu.append(await requete.aread())
        return httpx2.Response(200, json={"text": " Salut SentriX "})
    client = openai.AsyncOpenAI(api_key="x", http_client=httpx2.AsyncClient(
        transport=httpx2.MockTransport(repondre)))
    monkeypatch.setattr(ai_service, "get_image_client", lambda: client)
    assert asyncio.run(scene.cog.transcrire(b"RIFF", True)) == "Salut SentriX"
    for attendu in (b'name="languages[]"', b"\r\nfr\r\n", b"\r\nen\r\n", b'name="keywords[]"', b"gpt-transcribe"):
        assert attendu in recu[0], recu[0]


# ------------------------------------------------------------------ musique

def test_la_voix_de_l_ia_n_est_ni_epinglee_ni_bloquante(scene):
    from sentrix_ha_music_drain import music_activity_blocks_handoff
    from sentrix_music_voice_persistence import PersistentVoiceState

    file = SimpleNamespace(voice_client=None, keep_connected=False, current=None, tracks=[], text_channel=None)
    persistance = PersistentVoiceState(scene.bot, SimpleNamespace(get_queue=lambda _g: file))
    persistance.remember = AsyncMock()
    scene.guild.voice_client = scene.vc
    moi = SimpleNamespace(id=1, guild=scene.guild)
    asyncio.run(persistance.on_voice_state_update(moi, None, SimpleNamespace(channel=scene.salon)))
    persistance.remember.assert_not_awaited()
    assert not music_activity_blocks_handoff(SimpleNamespace(voice_clients=[scene.vc], get_cog=lambda _n: None))


# ------------------------------------------------------------------ /setup

def _panneau(scene, anglais=False):
    from cogs.setup_experience_v74 import SentriXSetupV74

    page = SimpleNamespace(bot=scene.bot, guild=scene.guild, refresh=AsyncMock(),
                           backend=SimpleNamespace(audit=AsyncMock()))
    boite = discord.ui.Container()
    asyncio.run(SentriXSetupV74._ajouter_voix_ia(page, boite, anglais))
    return page, boite


def test_sans_premium_la_voix_ne_vient_pas_et_garde_son_reglage(scene, monkeypatch):
    monkeypatch.setattr(premium, "est_premium", AsyncMock(return_value=False))
    jouer(scene, lambda: scene.cog.ajuster(scene.guild))
    scene.salon.connect.assert_not_awaited()
    assert not scene.cog.sessions
    for anglais in (False, True):
        boite = _panneau(scene, anglais)[1]
        [bouton] = [i for i in boite.walk_children() if isinstance(i, discord.ui.Button)]
        assert bouton.disabled and bouton.label == "Premium"
        assert not any(isinstance(i, discord.ui.ChannelSelect) for i in boite.walk_children())
    assert asyncio.run(voix_ia.reglages(scene.bot, 2)) == (True, 9)


def test_perdre_premium_coupe_l_ecoute_en_cours(scene, monkeypatch):
    async def fin():
        monkeypatch.setattr(premium, "est_premium", AsyncMock(return_value=False))
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), fin, lambda: scene.cog.ajuster(scene.guild))
    scene.salon.connect.assert_awaited_once()
    assert not scene.cog.sessions and scene.guild.voice_client is None


def test_setup_active_la_voix_puis_propose_le_salon(scene):
    scene.cog.ajuster = AsyncMock()
    voisins = scene.bot.get_cog
    scene.bot.get_cog = lambda nom: scene.cog if nom == "VoixIA" else voisins(nom)
    clic = SimpleNamespace(user=SimpleNamespace(id=5))

    page, boite = _panneau(scene)
    bouton = next(i for i in boite.walk_children() if isinstance(i, discord.ui.Button))
    assert bouton.label == "Activer"
    assert not any(isinstance(i, discord.ui.ChannelSelect) for i in boite.walk_children())
    asyncio.run(bouton.callback(clic))
    page.refresh.assert_awaited_once()
    scene.cog.ajuster.assert_awaited_once_with(scene.guild)
    assert asyncio.run(voix_ia.reglages(scene.bot, 2)) == (True, None)

    _page, boite = _panneau(scene, anglais=True)
    assert any(isinstance(i, discord.ui.ChannelSelect) for i in boite.walk_children())
    assert next(i for i in boite.walk_children() if isinstance(i, discord.ui.Button)).label == "Disable"


def test_setup_dit_quand_la_musique_retient_sentrix_ailleurs(scene, musique_en_place):
    scene.bot.get_cog = {"VoixIA": scene.cog, "Music": scene.musique}.get
    asyncio.run(voix_ia.regler(scene.bot, 2, True, 9))
    textes = [getattr(i, "content", "") for i in _panneau(scene)[1].walk_children()]
    assert not any("La musique garde" in t for t in textes)
    asyncio.run(voix_ia.regler(scene.bot, 2, True, 10))
    textes = [getattr(i, "content", "") for i in _panneau(scene)[1].walk_children()]
    assert any("La musique garde SentriX dans <#9>" in t for t in textes)


@pytest.mark.parametrize("reconnecte", [True, False])
def test_viens_en_vocal_ne_laisse_pas_une_connexion_fermee_a_la_musique(scene, reconnecte):
    """Changer de salon ferme la connexion de l'IA puis en ouvre une autre : la musique doit recevoir la neuve."""
    neuve = MagicMock(spec=vr.ClientVocal)
    neuve.ecoute, neuve._connection, neuve.guild = MagicMock(phrases=lambda: []), MagicMock(), scene.guild
    neuve.is_connected.return_value = True
    autre = SimpleNamespace(id=10, name="Autre", guild=scene.guild, members=[scene.membre], mention="<#10>",
                            permissions_for=scene.salon.permissions_for, send=AsyncMock())
    neuve.channel = autre

    async def connecter(**_k):
        if not reconnecte:
            raise asyncio.TimeoutError
        scene.guild.voice_client = neuve
        return neuve
    autre.connect = connecter

    async def deplacer(salon):
        scene.vc.channel = salon
    scene.vc.move_to = AsyncMock(side_effect=deplacer)
    file = SimpleNamespace(voice_client=None, text_channel=None, tracks=[], current=None, keep_connected=False)
    scene.musique.get_queue = lambda _g: file
    scene.musique.queues[2] = file
    scene.bot.get_cog = {"VoixIA": scene.cog, "Music": scene.musique}.get
    scene.membre.id, scene.membre.voice = 777, SimpleNamespace(channel=autre)
    message = SimpleNamespace(guild=scene.guild, author=scene.membre, channel=object(), reply=AsyncMock())
    cog = ai.Ai.__new__(ai.Ai)
    cog.bot = scene.bot
    action = ai_actions.ParsedAction("voice.join", {}, confidence=99, source="local")
    jouer(scene, lambda: scene.cog.ajuster(scene.guild), lambda: cog._execute_native_action(message, action))
    scene.vc.disconnect.assert_awaited_once()
    assert file.voice_client is (neuve if reconnecte else None)
    assert ("J’ai rejoint" in message.reply.await_args.args[0]) is reconnecte


def test_garde_le_chemin_du_son_ouvert_et_note_pourquoi_il_n_entend_rien(scene, monkeypatch, caplog):
    vrai = asyncio.sleep
    monkeypatch.setattr(voix_ia.asyncio, "sleep", lambda _d: vrai(0))
    ecoute = vr.Ecoute(scene.vc)
    ecoute.bilan["auteur inconnu"] = 4
    scene.vc.ecoute, scene.vc.ws = ecoute, SimpleNamespace(speak=AsyncMock())

    async def scenario():
        tache = asyncio.create_task(scene.cog._ecouter(scene.guild, voix_ia.Session(scene.vc)))
        for _ in range(130):
            await vrai(0)
        tache.cancel()
        await asyncio.gather(tache, return_exceptions=True)
    with caplog.at_level("WARNING", logger="bot.voix"):
        asyncio.run(scenario())
    assert scene.vc.send_audio_packet.call_count >= 5 + 4  # à l'arrivée, puis toutes les 5 s
    assert [a.args for a in scene.vc.ws.speak.await_args_list] == [(), (discord.SpeakingState.none,)]
    assert "membres=1 " in caplog.text and "kam" not in caplog.text  # un nombre, jamais de nom
    assert "aucune parole comprise" in caplog.text and "'auteur inconnu': 4" in caplog.text


def test_n_envoie_pas_de_blanc_pendant_un_titre(scene):
    scene.vc.is_playing.return_value = True
    vr.Ecoute(scene.vc).entretenir()
    scene.vc.send_audio_packet.assert_not_called()

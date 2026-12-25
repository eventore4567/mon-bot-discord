"""Écouter un salon vocal : déchiffrement, décodage et découpage en phrases.

discord.py sait parler, pas écouter ; les extensions d'écoute ne gèrent pas encore le
chiffrement de bout en bout (DAVE) obligatoire depuis mars 2026. Tout le nécessaire est
déjà installé avec discord.py : PyNaCl (transport), davey (DAVE) et Opus.
"""
from __future__ import annotations

import audioop
import io
import logging
import struct
import threading
import time
import wave
from collections import Counter

import davey
import discord
import nacl.secret
from discord import opus
from discord.voice_state import VoiceConnectionState

logger = logging.getLogger("bot.voix")

MODE = "aead_xchacha20_poly1305_rtpsize"
_SILENCE = b"\xf8\xff\xfe"
_DAVE = b"\xfa\xfa"     # fin de toute trame chiffrée de bout en bout ; sinon c'est de l'Opus en clair
_OPUS = 120            # type RTP de l'audio Discord ; le reste est vidéo ou contrôle
SILENCE_FIN = 0.8      # secondes sans paquet : la phrase est finie (0,6 coupait les demandes en deux)
PHRASE_MIN = 0.5
PHRASE_MAX = 15.0
_OCTETS_SECONDE = opus.Decoder.SAMPLING_RATE * opus.Decoder.SAMPLE_SIZE


def dechiffrer(paquet: bytes, cle: bytes) -> tuple[int, int, bytes] | None:
    """(ssrc, numéro, trame) d'un paquet audio, ou None s'il n'en est pas un.

    L'en-tête RTP (12 octets, les CSRC et les 4 octets qui annoncent l'extension) est en
    clair mais authentifié ; le corps de l'extension est chiffré avec l'audio.
    """
    if len(paquet) < 33 or paquet[0] >> 6 != 2 or paquet[1] & 0x7F != _OPUS:
        return None
    entete = 12 + 4 * (paquet[0] & 0x0F)
    extension = 0
    if paquet[0] & 0x10:
        extension = 4 * struct.unpack_from(">H", paquet, entete + 2)[0]
        entete += 4
    try:
        clair = nacl.secret.Aead(cle).decrypt(
            paquet[entete:-4], paquet[:entete], paquet[-4:] + bytes(20),
        )
    except Exception:  # noqa: BLE001 — paquet d'une ancienne clé, ou altéré
        return None
    if paquet[0] & 0x20 and clair:
        clair = clair[:-clair[-1]]
    numero, _horloge, ssrc = struct.unpack_from(">HII", paquet, 2)
    return ssrc, numero, clair[extension:]


class _Flux:
    def __init__(self) -> None:
        self.decodeur = opus.Decoder()
        self.pcm = bytearray()
        self.numero: int | None = None
        self.dernier = 0.0


class Ecoute:
    """Reçoit les paquets (fil réseau) et rend des phrases complètes (boucle du bot)."""

    def __init__(self, vc) -> None:
        self.vc = vc
        self.utilisateurs: dict[int, int] = {}
        self._flux: dict[int, _Flux] = {}
        self._verrou = threading.Lock()
        self._refus = 0
        self._mode_signale = False
        self._deduits: set[int] = set()  # auteurs trouvés par leur clé, pas annoncés par Discord
        self.bilan: Counter[str] = Counter()  # où le son se perd, pour le journal

    async def evenement(self, _ws, message: dict) -> None:
        """Discord annonce qui parle derrière chaque flux (5) et qui part (13)."""
        try:
            self._noter(message)
        except Exception:  # noqa: BLE001 — une exception ici couperait aussi la musique
            logger.debug("Événement vocal ignoré", exc_info=True)

    def _noter(self, message: dict) -> None:
        donnees = message.get("d") or {}
        if message.get("op") == 5 and donnees.get("user_id") and donnees.get("ssrc"):
            with self._verrou:
                self.utilisateurs[int(donnees["ssrc"])] = int(donnees["user_id"])
                self._deduits.discard(int(donnees["ssrc"]))
        elif message.get("op") == 13 and donnees.get("user_id"):
            parti = int(donnees["user_id"])
            with self._verrou:
                for ssrc in [s for s, u in self.utilisateurs.items() if u == parti]:
                    del self.utilisateurs[ssrc]
                    self._flux.pop(ssrc, None)

    def _reconnaitre(self, ssrc: int, trame: bytes, session) -> bytes | None:
        """Discord n'annonce pas toujours qui parle à un bot arrivé après. Chaque membre chiffre
        avec sa propre clé : celle qui ouvre la trame dit, sans doute possible, de qui elle vient."""
        for membre in map(int, session.get_user_ids()):
            if membre == session.user_id:
                continue
            try:
                clair = session.decrypt(membre, davey.MediaType.audio, trame)
            except Exception:  # noqa: BLE001 — pas la clé de ce membre
                continue
            # Une trame rendue telle quelle n'a pas été déchiffrée : elle ne prouve pas l'auteur.
            if clair and len(clair) < len(trame):
                with self._verrou:
                    self.utilisateurs[ssrc] = membre
                    self._deduits.add(ssrc)
                return clair
        return None

    def entretenir(self) -> None:
        """Un blanc envoyé quand SentriX se tait : sans rien émettre, le réseau finit par
        fermer le chemin par lequel arrive la voix des autres."""
        if not self.vc.is_playing():
            self.vc.send_audio_packet(_SILENCE, encode=False)

    def recevoir(self, paquet: bytes) -> None:
        self.bilan["paquets"] += 1
        if self.vc.mode != MODE:
            if not self._mode_signale:
                self._mode_signale = True
                logger.warning("Écoute vocale impossible : chiffrement %s non géré", self.vc.mode)
            return
        recu = dechiffrer(paquet, bytes(self.vc.secret_key))
        if recu is None:
            return
        ssrc, numero, trame = recu
        if trame == _SILENCE or not trame:
            return
        self.bilan["audio"] += 1
        membre = self.utilisateurs.get(ssrc)
        etat = self.vc._connection
        if trame.endswith(_DAVE):
            if etat.dave_session is None or not etat.dave_session.ready:
                self.bilan["chiffrement pas prêt"] += 1
                return
            try:
                if membre is None:
                    trame = self._reconnaitre(ssrc, trame, etat.dave_session)
                else:
                    trame = etat.dave_session.decrypt(membre, davey.MediaType.audio, trame)
            except BaseException as exc:  # noqa: BLE001 — davey (Rust) peut lever hors d'Exception ; on perd 20 ms
                self._refus += 1
                self.bilan["illisible"] += 1
                with self._verrou:
                    if ssrc in self._deduits:  # le flux a changé de main : à reconnaître de nouveau
                        self._deduits.discard(ssrc)
                        self.utilisateurs.pop(ssrc, None)
                        self._flux.pop(ssrc, None)
                if self._refus in (1, 500):
                    logger.warning("Voix illisible (%s trame(s)) : %s", self._refus, exc)
                return
        if not trame or ssrc not in self.utilisateurs:
            self.bilan["auteur inconnu"] += 1
            return
        with self._verrou:
            flux = self._flux.setdefault(ssrc, _Flux())
            # shortcut: un paquet arrivé en retard est perdu, pas remis en ordre ; à revoir
            # si les transcriptions sont mauvaises.
            if flux.numero is not None and (numero - flux.numero) & 0xFFFF >= 0x8000:
                return
            flux.numero = numero
            try:
                flux.pcm += flux.decodeur.decode(trame, fec=False)
            except opus.OpusError:
                self.bilan["son abîmé"] += 1
                return
            self.bilan["décodé"] += 1
            flux.dernier = time.monotonic()

    def vider(self) -> None:
        with self._verrou:
            self._flux.clear()

    def phrases(self) -> list[tuple[int, bytes, float]]:
        """(membre, WAV 16 kHz mono, durée) de chaque phrase terminée depuis le dernier appel."""
        finies = []
        maintenant = time.monotonic()
        with self._verrou:
            for ssrc, flux in self._flux.items():
                duree = len(flux.pcm) / _OCTETS_SECONDE
                if not duree or (maintenant - flux.dernier < SILENCE_FIN and duree < PHRASE_MAX):
                    continue
                pcm, flux.pcm = bytes(flux.pcm), bytearray()
                if duree >= PHRASE_MIN and ssrc in self.utilisateurs:
                    finies.append((self.utilisateurs[ssrc], pcm, duree))
        return [(membre, en_wav(pcm), duree) for membre, pcm, duree in finies]


def en_wav(pcm: bytes) -> bytes:
    mono = audioop.tomono(pcm, 2, 0.5, 0.5)
    mono, _ = audioop.ratecv(mono, 2, 1, opus.Decoder.SAMPLING_RATE, 16000, None)
    sortie = io.BytesIO()
    with wave.open(sortie, "wb") as fichier:
        fichier.setnchannels(1)
        fichier.setsampwidth(2)
        fichier.setframerate(16000)
        fichier.writeframes(mono)
    return sortie.getvalue()


class SessionDave:
    """La session de chiffrement de davey, clés activées dès que le groupe change.

    Depuis davey 0.2, il faut le demander (`prepare_transition`) ; discord.py 2.7.1 ne le fait
    pas, et rien n'était chiffré ni déchiffré : SentriX restait sourd (vu le 23/12/2026).
    shortcut: à retirer quand discord.py inclura https://github.com/Rapptz/discord.py/pull/10548.
    """

    _origine = davey.DaveSession

    def __init__(self, *args) -> None:
        self._session = self._origine(*args)

    def __getattr__(self, nom: str):
        return getattr(self._session, nom)

    def process_commit(self, commit: bytes) -> bool:
        accepte = self._session.process_commit(commit)
        if accepte:
            self._session.prepare_transition(0, self._session.protocol_version)  # 0 : tout de suite
        return accepte

    def process_welcome(self, welcome: bytes, *args) -> None:
        self._session.process_welcome(welcome, *args)
        self._session.prepare_transition(0, self._session.protocol_version)


davey.DaveSession = SessionDave  # c'est par ce nom que discord.py crée ses sessions


def _avec_oreille(client) -> VoiceConnectionState:
    client.ecoute = Ecoute(client)
    return VoiceConnectionState(client, hook=client.ecoute.evenement)


# Toutes les connexions, celle de la musique comprise : SentriX n'a qu'une place par serveur, et
# Discord n'annonce qui parle qu'une fois, donc l'oreille doit être là dès la connexion.
# Elle ne fait que noter ces annonces : l'audio n'est reçu que si cogs/voix_ia s'y branche.
discord.VoiceClient.create_connection_state = _avec_oreille


class ClientVocal(discord.VoiceClient):
    """Connexion ouverte par l'IA, à distinguer de celle de la musique."""


class SourceFlux(discord.AudioSource):
    """Joue la voix pendant qu'elle arrive (PCM 24 kHz mono → 48 kHz stéréo)."""

    def __init__(self) -> None:
        self._tampon = bytearray()
        self._etat = None
        self._fini = False
        self._verrou = threading.Lock()

    def ajouter(self, pcm: bytes) -> None:
        with self._verrou:
            pcm, self._etat = audioop.ratecv(pcm, 2, 1, 24000, 48000, self._etat)
            self._tampon += audioop.tostereo(pcm, 2, 1, 1)

    def finir(self) -> None:
        self._fini = True

    def read(self) -> bytes:
        taille = opus.Encoder.FRAME_SIZE
        with self._verrou:
            trame = bytes(self._tampon[:taille])
            del self._tampon[:taille]
        if not trame and self._fini:
            return b""
        return trame.ljust(taille, b"\0")  # la suite arrive : un blanc, pas une coupure

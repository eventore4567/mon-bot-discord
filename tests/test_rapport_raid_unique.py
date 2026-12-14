"""Un seul rapport par raid (12/12/2026).

Raid Saturn : une carte par sanction et par restauration, pour deux bots, et
les cartes de restauration perdaient leurs chiffres à la mise en page
(« Sanction : Protection automatique »). Demande : « enlève le système de
carte, fait juste un rapport ».
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

from cogs import automod as automod_mod  # noqa: E402
from cogs.antinuke_emergency_v55 import AntiNukeEmergencyV55  # noqa: E402

BOT_A, BOT_B = 1580931108109819936, 1580732372926730385


def test_un_raid_a_deux_bots_donne_un_seul_rapport(monkeypatch):
    monkeypatch.setattr(automod_mod, "RAPPORT_RAID_CALME_S", 0.2)
    cog = automod_mod.AutoMod.__new__(automod_mod.AutoMod)
    # Le rapport attend la fin d'une restauration en cours (13/12/2026) : aucune ici.
    cog.bot = SimpleNamespace(get_cog=lambda _nom: None)
    cog.log_action = AsyncMock()
    guild = SimpleNamespace(id=1, name="Serveur", get_member=lambda _i: None)
    restaurateur = AntiNukeEmergencyV55.__new__(AntiNukeEmergencyV55)
    restaurateur.bot = SimpleNamespace(get_cog=lambda nom: cog if nom == "Automod" else None)
    restaurateur._last_summary = {}
    bilan = {"channels_restored": 41, "roles_restored": 0, "unbanned": 0, "channels_deleted": 300,
             "roles_deleted": 0, "channels_reverted": 0, "roles_reverted": 0, "failed": 0}

    async def scenario():
        for bot_id, motif in ((BOT_A, "Création de salons en rafale"), (BOT_B, "Bot qui mentionne @everyone avec une invitation")):
            await cog._journal_securite(
                guild, titre="Anti-nuke déclenché", auteur=bot_id, protection="Anti-nuke",
                regle="r", motif=motif, action="Auteur banni du serveur",
            )
            await restaurateur._send_summary(guild, bot_id, motif, bilan)
        assert cog.log_action.await_count == 0  # rien pendant le raid
        await asyncio.sleep(0.5)

    asyncio.run(scenario())
    assert cog.log_action.await_count == 1
    champs = {f.name: f.value for f in cog.log_action.await_args.args[1].fields}
    texte = " ".join(champs.values())
    # 14/12/2026 (refonte des cartes) : « Compte » → « Raideurs », « Action » → « Bilan ».
    assert str(BOT_A) in champs["Raideurs"] and str(BOT_B) in champs["Raideurs"]
    # 14/12/2026 : le déroulé étape par étape n'apparaît plus quand tout a réussi
    # (« trop de trucs ») ; la carte donne le bilan additionné des deux restaurations.
    assert "Déroulé" not in champs
    assert "2 compte(s) sanctionné(s)" in texte and "banni" not in champs["Bilan"]
    assert "82 salon(s) recréé(s)" in texte and "600 salon(s) du raid supprimé(s)" in texte


def test_un_raid_rate_garde_le_deroule(monkeypatch):
    """Un échec doit rester compréhensible : le déroulé reste affiché."""
    monkeypatch.setattr(automod_mod, "RAPPORT_RAID_CALME_S", 0.1)
    cog = automod_mod.AutoMod.__new__(automod_mod.AutoMod)
    cog.bot = SimpleNamespace(get_cog=lambda _nom: None)
    cog.log_action = AsyncMock()
    guild = SimpleNamespace(id=4, name="Serveur")

    async def scenario():
        cog.noter_rapport_raid(guild, "Restauration terminée : 2 échec(s)", compte=BOT_A, echec=True,
                               bilan={"channels_restored": 3, "failed": 2})
        await asyncio.sleep(0.4)

    asyncio.run(scenario())
    champs = {f.name: f.value for f in cog.log_action.await_args.args[1].fields}
    assert "2 échec(s)" in champs["Déroulé"] and "2 échec(s)" in champs["Bilan"]


def test_les_autres_protections_gardent_leur_carte():
    cog = automod_mod.AutoMod.__new__(automod_mod.AutoMod)
    # Le rapport attend la fin d'une restauration en cours (13/12/2026) : aucune ici.
    cog.bot = SimpleNamespace(get_cog=lambda _nom: None)
    cog.log_action = AsyncMock()
    guild = SimpleNamespace(id=1, name="Serveur")
    asyncio.run(cog._journal_securite(
        guild, titre="Vanity modifié", auteur=5, protection="Vanity", regle="r", motif="m", action="a",
    ))
    cog.log_action.assert_awaited_once()


def test_une_sanction_ratee_part_tout_de_suite():
    """Revue de sécurité : un ban refusé demande une action du staff, sans attendre le rapport."""
    cog = automod_mod.AutoMod.__new__(automod_mod.AutoMod)
    # Le rapport attend la fin d'une restauration en cours (13/12/2026) : aucune ici.
    cog.bot = SimpleNamespace(get_cog=lambda _nom: None)
    cog.log_action = AsyncMock()
    guild = SimpleNamespace(id=2, name="Serveur")

    async def scenario():
        await cog._journal_securite(
            guild, titre="Anti-nuke déclenché", auteur=BOT_A, protection="Anti-nuke",
            regle="r", motif="m", action="Auteur aucune action possible", echec=True,
        )
        assert cog.log_action.await_count == 1
        for tache in list(cog.__dict__.get("_taches_purge", ())):
            tache.cancel()

    asyncio.run(scenario())


def test_un_long_raid_garde_les_dernieres_issues(monkeypatch):
    """Codex PR 766 : au-delà de 1 000 caractères, la fin du déroulé (sanctions, restauration) disparaissait."""
    monkeypatch.setattr(automod_mod, "RAPPORT_RAID_CALME_S", 0.1)
    cog = automod_mod.AutoMod.__new__(automod_mod.AutoMod)
    # Le rapport attend la fin d'une restauration en cours (13/12/2026) : aucune ici.
    cog.bot = SimpleNamespace(get_cog=lambda _nom: None)
    cog.log_action = AsyncMock()
    guild = SimpleNamespace(id=3, name="Serveur")

    async def scenario():
        for i in range(12):
            cog.noter_rapport_raid(guild, f"Étape {i} " + "x" * 120, compte=1000 + i)
        cog.noter_rapport_raid(guild, "Restauration terminée : 41 salon(s) recréés", compte=1)
        await asyncio.sleep(0.4)

    asyncio.run(scenario())
    champs = {f.name: f.value for f in cog.log_action.await_args.args[1].fields}
    texte = " ".join(v for n, v in champs.items() if n.startswith("Déroulé"))
    assert "Restauration terminée : 41 salon(s) recréés" in texte
    assert all(len(v) <= 1024 for v in champs.values())

"""03/12/2026 : miniature = icône du serveur par défaut, ghost ping optionnel du panneau de rôles."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("DISCORD_TOKEN", "ci.fake.token")

import discord

from cogs.reaction_role_wizard import ReactionRoleWizard
from utils.ticket_panel_design import SlimTicketPanel

ICONE = "https://cdn.discordapp.com/icons/1/abc.png"


def _panel(**kw):
    row = {"title": "Ticket", "description": "CP, Compagnie ou Autre.", "color": 0x5865F2,
           "image_url": None, "thumbnail_url": None, "footer_text": None, "banner_enabled": 0}
    row.update(kw)
    return row


class IconeServeur(unittest.TestCase):
    def _miniature(self, pane):
        return [c for c in pane.walk_children() if isinstance(c, discord.ui.Thumbnail)]

    def test_icone_du_serveur_par_defaut(self):
        thumbs = self._miniature(SlimTicketPanel(_panel(), ICONE))
        self.assertEqual([t.media.url for t in thumbs], [ICONE])

    def test_miniature_choisie_reste_prioritaire(self):
        thumbs = self._miniature(SlimTicketPanel(_panel(thumbnail_url="https://x.test/a.png"), ICONE))
        self.assertEqual([t.media.url for t in thumbs], ["https://x.test/a.png"])


def _wizard(ping, mention_everyone=True):
    w = ReactionRoleWizard.__new__(ReactionRoleWizard)
    w.ping = ping
    w.guild = SimpleNamespace(me=object())
    channel = SimpleNamespace(
        permissions_for=lambda _m: SimpleNamespace(mention_everyone=mention_everyone),
        send=AsyncMock(),
    )
    return w, channel


class GhostPing(unittest.TestCase):
    def test_aucun_ping_par_defaut(self):
        w, ch = _wizard("")
        self.assertEqual(asyncio.run(w.ghost_ping(ch)), "")
        ch.send.assert_not_awaited()

    def test_ghost_ping_everyone_supprime(self):
        w, ch = _wizard("everyone")
        note = asyncio.run(w.ghost_ping(ch))
        args, kwargs = ch.send.await_args
        self.assertEqual(args, ("@everyone",))
        self.assertTrue(kwargs["allowed_mentions"].everyone)
        self.assertEqual(kwargs["delete_after"], 1)
        self.assertIn("envoyé", note)

    def test_sans_permission_pas_d_envoi(self):
        w, ch = _wizard("here", mention_everyone=False)
        self.assertIn("permission", asyncio.run(w.ghost_ping(ch)))
        ch.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

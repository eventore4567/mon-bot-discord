"""Synthetic roundtrip for panel text metadata; no Discord SDK or network."""
from __future__ import annotations
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

class TextDisplay:
    type = NS(value=10)
    def __init__(self, content, id=None): self.content, self.id = content, id

class Container:
    def __init__(self, accent_colour=None, id=None):
        self.accent_colour = NS(value=accent_colour) if accent_colour is not None else None
        self.id, self.children = id, []
    def add_item(self, item): self.children.append(item)

class LayoutView:
    def __init__(self, **kw): self.children = []
    def add_item(self, item): self.children.append(item)

class Button:
    label = property(lambda self: None)
    emoji = property(lambda self: None)
class Separator: pass
class Gallery: pass
class ActionRow: pass
class Section:
    def __init__(self, *children, accessory): self.children, self.accessory = children, accessory
class Thumbnail:
    def __init__(self, url): self.media = NS(url=url)

def load():
    fake = NS(Embed=type("Embed", (), {}),
              ui=NS(TextDisplay=TextDisplay, Container=Container, LayoutView=LayoutView,
                    Button=Button, Separator=Separator, Section=Section, Thumbnail=Thumbnail),
              components=NS(TextDisplay=TextDisplay, Container=Container, SectionComponent=Section,
                            MediaGalleryComponent=Gallery, ActionRow=ActionRow))
    src = Path(__file__).resolve().parents[1] / "utils/panneau_perso.py"
    spec = importlib.util.spec_from_file_location("isolated_panel", src)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"discord": fake}):
        spec.loader.exec_module(module)
    return module

M = load()

def roundtrip(**kw):
    view = M.panneau(**kw)
    assert view is not None
    return M.relire(NS(components=view.children)), view

class FooterRoundTrip(unittest.TestCase):
    def test_normal_single_line_footer(self):
        d, _ = roundtrip(titre="Rules", texte="Hello", pied="Staff")
        self.assertEqual((d["title"], d["description"], d["footer_text"]), ("Rules", "Hello", "Staff"))
    def test_multiline_footer(self):
        d, _ = roundtrip(titre="Rules", texte="Hello", pied="Staff\nContact")
        self.assertEqual((d["description"], d["footer_text"]), ("Hello", "Staff\nContact"))
    def test_footer_only_multiline(self):
        d, _ = roundtrip(pied="Staff\nContact")
        self.assertEqual((d["description"], d["footer_text"]), (None, "Staff\nContact"))
    def test_last_description_is_small_text_not_footer(self):
        d, _ = roundtrip(texte="Hello\n---\n-# Note")
        self.assertEqual((d["description"], d["footer_text"]), ("Hello\n---\n-# Note", None))
    def test_text_only_small_text(self):
        d, _ = roundtrip(texte="-# Note")
        self.assertEqual((d["description"], d["footer_text"]), ("-# Note", None))
    def test_small_text_and_explicit_footer(self):
        d, _ = roundtrip(texte="Hello\n---\n-# Note", pied="Staff\nContact")
        self.assertEqual((d["description"], d["footer_text"]), ("Hello\n---\n-# Note", "Staff\nContact"))
    def test_fields_and_multiline_footer(self):
        d, _ = roundtrip(titre="T", champs=[("A", "B"), ("C", "D")], pied="X\nY")
        self.assertEqual(d["fields"], [{"name":"A","value":"B","inline":False},{"name":"C","value":"D","inline":False}])
        self.assertEqual(d["footer_text"], "X\nY")
    def test_small_text_before_fields_is_not_footer(self):
        d, _ = roundtrip(texte="Hello\n---\n-# Note", champs=[("A","B")])
        self.assertEqual((d["description"], d["footer_text"]), ("Hello\n---\n-# Note", None))
        self.assertEqual(d["fields"][0]["value"], "B")
    def test_distinct_ids_and_republication(self):
        d, v = roundtrip(texte="Hello\n---\n-# Note", champs=[("A","B")], pied="X\nY")
        ids = [c.id for c in v.children[0].children if isinstance(c, TextDisplay) and c.id]
        self.assertEqual(len(set(ids)), 2)
        d2, _ = roundtrip(texte=d["description"], champs=[(f["name"],f["value"]) for f in d["fields"]], pied=d["footer_text"])
        self.assertEqual(d2, d)
    def test_legacy_footer(self):
        box = Container(id=M.MARQUE)
        box.add_item(TextDisplay("# Rules\nHello",id=1))
        box.add_item(TextDisplay("-# Staff",id=2))
        d = M.relire(NS(components=[box]))
        self.assertEqual((d["description"], d["footer_text"]), ("Hello", "Staff"))
    def test_no_change_to_visible_text_or_component_count(self):
        _, v = roundtrip(titre="T", texte="Hello", pied="Staff\nContact", vignette="x")
        box = v.children[0]
        self.assertEqual(len(box.children), 3)
        self.assertEqual(box.children[0].children[0].content, "# T\nHello")
        self.assertEqual(box.children[-1].content, "-# Staff\nContact")

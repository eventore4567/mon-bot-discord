import asyncio
import unittest

from utils.compteur_groupe import CompteurGroupe


class FermetureTests(unittest.IsolatedAsyncioTestCase):
    async def test_deux_fermetures_terminent_le_meme_lot_sans_doublon(self):
        commence = asyncio.Event()
        liberer = asyncio.Event()
        ecrits = []

        async def ecrire(cle, total):
            if cle == "premier":
                commence.set()
                await liberer.wait()
            ecrits.append((cle, total))

        compteur = CompteurGroupe(ecrire, intervalle=0)
        compteur.ajouter("premier", 2)
        compteur.ajouter("suite", 3)
        await asyncio.wait_for(commence.wait(), 1)
        compteur.ajouter("ajoute", 4)
        fermetures = [asyncio.create_task(compteur.fermer()) for _ in range(2)]
        try:
            await asyncio.sleep(0)
        finally:
            liberer.set()
            await asyncio.wait_for(asyncio.gather(*fermetures), 1)
        self.assertEqual(ecrits, [("premier", 2), ("suite", 3), ("ajoute", 4)])
        self.assertFalse(compteur.en_attente())

    async def test_fermeture_pendant_la_minuterie(self):
        ecrits = []

        async def ecrire(cle, total):
            ecrits.append((cle, total))

        compteur = CompteurGroupe(ecrire, intervalle=60)
        compteur.ajouter("dernier", 3)
        await asyncio.sleep(0)
        await asyncio.wait_for(compteur.fermer(), 1)
        self.assertEqual(ecrits, [("dernier", 3)])
        self.assertTrue(compteur._tache.done())

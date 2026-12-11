"""Contrato puro del prefiltro del listado; no requiere DB, Sonarr ni red."""

import unittest

from services.metadata.title_filter import THRESHOLD, title_match, tokens


class TitleFilterTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Corpus público de títulos/aliases observado en Sonarr: cinco animes,
    # cuarenta nombres. Sin IDs locales, URLs, claves ni respuestas completas.
    # Conserva regresiones reproducibles sin depender de la instancia de prueba.
    # ------------------------------------------------------------
    def test_sonarr_name_corpus(self):
        groups = [
            ['The Quintessential Quintuplets', 'Go-Toubun no Hanayome', '5-toubun no Hanayome',
             'Go-Toubun no Hanayome S2', 'Go-Toubun no Hanayome ∬', '5-toubun no Hanayome ∬',
             'Go-Toubun no Hanayome 2', 'The Quintessential Quintuplets S2', 'Gotoubun no Hanayome'],
            ['Wistoria: Wand and Sword', 'Tsue to Tsurugi no Wistoria', 'Tsue to Tsurugi no Wistoria S2',
             'Tsue to Tsurugi no Wistoria 2nd Season', 'Wistorias Wand and Sword 2024'],
            ['GATE', 'GATE - Thus the JSDF Fought There!', 'Gate: Jieitai Kanochi Nite, Kaku Tatakaeri'],
            ['Rent-a-Girlfriend', 'Kanojo, Okarishimasu', 'KanoKari', 'Kanojo, Okarishimasu S2',
             'Kanojo, Okarishimasu Season 2', 'Kanojo, Okarishimasu (2022)', 'Kanojo Okarishimasu 2nd Season',
             'Kanojo Okarishimasu', 'Kanojo Okarishimasu 2', 'Rental Girlfriend', 'Rent a Girlfriend',
             'Kanojo, Okarishimasu 3rd Season', 'Kanojo, Okarishimasu S3', 'Kanojo, Okarishimasu (2023)',
             'Kanojo Okarishimasu 4th Season', 'Kanojo, Okarishimasu (2025)', 'Kanojo, Okarishimasu S4',
             'RentAGirlfriend', 'Kanojo Okarishimasu 5th Season'],
            ['From Old Country Bumpkin to Master Swordsman', 'Katainaka no Ossan, Kensei ni Naru',
             'Katainaka no Ossan, Kensei ni Naru II', 'Vom Landei zum Schwertheiligen'],
        ]
        for names in groups:
            for name in names:
                with self.subTest(name=name):
                    decorated = '[XMX] ' + name.casefold() + ' Temporada 2 [1080p]'
                    self.assertEqual(title_match(name, decorated), (True, 1.0))
                    self.assertEqual(title_match(names[0], decorated, aliases=names), (True, 1.0))

    # ------------------------------------------------------------
    # Nombre completo contenido da 100%, con prefijos/sufijos, cambios de caja,
    # separadores, Unicode y palabras repetidas. No atribuye identidad al match.
    # ------------------------------------------------------------
    def test_contained_names_are_exact(self):
        cases = [
            ('Rent-a-Girlfriend', 'XMX Rent-a-Girlfriend temporada 2'),
            ('Rent-a-Girlfriend', 'XMX rent a girlfriend temporada 2'),
            ('Rent-a-Girlfriend', '[Fansub] RENT.A.GIRLFRIEND S02 [1080p HEVC]'),
            ('GATE', 'Gate: Jieitai Kanochi nite, Kaku Tatakaeri'),
            ('GATE', '[XMX] GATE: Jieitai Kanochi nite, Kaku Tatakaeri S2'),
            ('GATE', 'Steins;Gate'),  # Prefiltro permisivo, NO vínculo a GATE.
            ('Re:Zero', 'XMX ReZero kara Hajimeru Isekai Seikatsu'),
            ('ReZero', 'XMX Re:Zero kara Hajimeru Isekai Seikatsu'),
            ('Go-Toubun no Hanayome', 'XMX Gotoubun no Hanayome S2'),
            ('Gotoubun no Hanayome', 'XMX Go-Toubun no Hanayome S2'),
            ('Kanojo mo Kanojo', 'Kanojo Fansub: Kanojo mo Kanojo Temporada 2'),
            ('Wistoria: Wand and Sword', '[XMX] WISTORIA - WAND AND SWORD S02'),
            ('The Quintessential Quintuplets', '[XMX] The Quintessential Quintuplets Movie'),
            ('Pokémon', '[Fansub] Poke\u0301mon [BD]'),
            ('東京喰種', '[Fansub] 東京喰種 S02'),
            ('86', '[Group] 86 Eighty Six S01'),
            ('Rent-a-Girlfriend', 'Extras ' * 100 + 'Rent a Girlfriend ' + 'BD ' * 100),
        ]
        for query, title in cases:
            with self.subTest(query=query, title=title[:120]):
                self.assertEqual(title_match(query, title), (True, 1.0))

    # ------------------------------------------------------------
    # Erratas antes descartadas por el mínimo 84% por palabra se admiten con
    # 70%; prefijos/sufijos no reducen el score. El número no es probabilidad.
    # ------------------------------------------------------------
    def test_typos_use_seventy_percent_without_extra_text_penalty(self):
        cases = [
            ('Rent a girlfriend', 'Rnet a Girlfrend'),
            ('Rent a girlfriend', 'Rnt a Girlfriend'),
            ('GATE', 'Gat'),
            ('Wistoria: Wand and Sword', 'Wistora Wand and Swrod'),
            ('The Quintessential Quintuplets', 'The Quintessential Qintuplets'),
            ('Kanojo Okarishimasu', 'Kanojo Okarisimashu'),
            ('abcdefghij', 'abcdefgXYZ'),
        ]
        for query, title in cases:
            with self.subTest(query=query):
                accepted, score = title_match(query, title)
                self.assertTrue(accepted)
                self.assertGreaterEqual(score, THRESHOLD)
                self.assertLess(score, 1.0)
                self.assertEqual(title_match(query, '[XMX] ' + title + ' Temporada 2 [BD]'), (accepted, score))
        self.assertEqual(title_match('abcdefghij', 'abcdefgXYZ'), (True, THRESHOLD))
        self.assertFalse(title_match('abcdefghij', 'abcdefWXYZ')[0])

    # ------------------------------------------------------------
    # Compartir una palabra no basta; números y nombres cortos no son trozos
    # internos de otros. Una ocurrencia no acredita dos palabras repetidas.
    # ------------------------------------------------------------
    def test_unrelated_and_partial_names_are_rejected(self):
        cases = [
            ('Rent a girlfriend', 'Girlfriend X Girlfriend'),
            ('Rent a girlfriend', 'Mysterious Girlfriend X'),
            ('Rent a girlfriend', 'Girlfriend'),
            ('Kanojo Okarishimasu', 'Kanojo mo Kanojo'),
            ('Kanojo mo Kanojo', 'Kanojo'),
            ('Wistoria Wand and Sword', 'Sword Art Online'),
            ('GATE', 'Stargate'),
            ('86', '186 [1080p]'),
            ('86', 'X86X'),
            ('3-gatsu no Lion', 'Sangatsu no Lion'),
            ('東京喰種', '東京リベンジャーズ'),
        ]
        for query, title in cases:
            with self.subTest(query=query, title=title):
                self.assertFalse(title_match(query, title)[0])

    # ------------------------------------------------------------
    # Contrato de límites, datos remotos inválidos, RSS sin texto y pureza.
    # Normalizar no pierde repeticiones/orden ni números propios del nombre.
    # ------------------------------------------------------------
    def test_input_contract_and_repetitions(self):
        self.assertEqual(tokens('Kanojo mo Kanojo'), ('kanojo', 'mo', 'kanojo'))
        self.assertEqual(tokens('86 S02'), ('86',))
        for query, title in [(None, 'Anime'), ('Anime', None), ('!!!', 'Anime'),
                             ('Anime', ''), ('a' * 2001, 'Anime'), ('Anime', 'a' * 2001)]:
            with self.subTest(query=str(query)[:20], title=str(title)[:20]):
                self.assertEqual(title_match(query, title), (False, 0.0))
        self.assertEqual(title_match('  ', 'Cualquier resultado RSS'), (True, 1.0))

    # ------------------------------------------------------------
    # Traducciones/romanizaciones solo pasan si el caller aporta aliases Sonarr
    # de la misma serie. Vacíos/invalidos no abren RSS; se recorren todos los
    # aliases sin corte50, aplicando el comparador de la consulta principal.
    # ------------------------------------------------------------
    def test_explicit_aliases_without_invented_translations(self):
        query = 'Go-Toubun no Hanayome'
        title = '[XMX] The Quintessential Quintuplets 2 [BD]'
        self.assertFalse(title_match(query, title)[0])
        self.assertEqual(title_match(query, title, aliases=['The Quintessential Quintuplets']), (True, 1.0))
        self.assertEqual(title_match(query, '5-toubun no Hanayome ∬', aliases=['5-toubun no Hanayome']), (True, 1.0))
        self.assertFalse(title_match(query, 'Seto no Hanayome', aliases=['The Quintessential Quintuplets', '5-toubun no Hanayome'])[0])
        self.assertFalse(title_match('Rent a girlfriend', 'Kanojo mo Kanojo', aliases=['Kanojo Okarishimasu'])[0])
        for title in ['Girlfriend', 'Girlfriend, Girlfriend Season 2', 'Girlfriend (Kari)']:
            self.assertFalse(title_match('Rent-a-Girlfriend', title,
                aliases=['RentAGirlfriend', 'KanoKari', 'Kanojo, Okarishimasu'])[0])
        self.assertFalse(title_match(query, title, aliases=['', '  ', None, 123, '!!!'])[0])
        self.assertFalse(title_match(query, title, aliases=['Unrelated'] * 50 + ['The Quintessential Quintuplets'])[0])
        self.assertEqual(title_match(query, 'The Quintessential Quintuplets 2',
            aliases=['Unrelated'] * 50 + ['The Quintessential Quintuplets']), (True, 1.0))

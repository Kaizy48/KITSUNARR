"""Búsqueda por frase en el tracker: plan de consultas, variantes y reserva amplia."""

import unittest

from core.app.indexers.base import SearchResults
from services.metadata.search import (SearchContext, has_latin, phrase_variants, search_context_indexer,
                                      search_plan)


class FakeIndexer:
    """Indexador en memoria que registra cada consulta y su modo."""
    supports_filter_aliases = True
    supports_phrase_search = True

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    # ------------------------------------------------------------
    # Devuelve las filas configuradas para (consulta, modo) o una lista vacía.
    # ------------------------------------------------------------
    async def search_for_context(self, query, cookie, *, budget_seconds, max_results=None,
                                 filter_aliases=(), phrase=False):
        self.calls.append((query, phrase))
        return SearchResults(self.answers.get((query, phrase), []))


class PhrasePlanTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Los nombres sin letras latinas no se consultan; las variantes cubren el
    # prefijo antes de separadores, el año final y el prefijo común de dos nombres.
    # ------------------------------------------------------------
    def test_plan_variants_and_latin_filter(self):
        names = ('Serie: Subtítulo largo', 'Obra Común parte uno', 'Obra Común parte dos', 'シリーズ', 'Otra (2019)')
        plan, broad = search_plan(names, phrase=True)
        self.assertEqual([name for name, _ in plan[:4]], ['Serie: Subtítulo largo', 'Obra Común parte uno',
                                                          'Obra Común parte dos', 'Otra (2019)'])
        self.assertTrue(all(phrase for _, phrase in plan))
        self.assertEqual(set(phrase_variants(list(names[:3]) + ['Otra (2019)'])),
                         {'Serie', 'Otra', 'Obra Común parte'})
        self.assertNotIn('シリーズ', [name for name, _ in broad])
        self.assertFalse(has_latin('シリーズ'))
        self.assertEqual(search_plan(('A', 'B'), phrase=False), ([('A', False), ('B', False)], []))


    # ------------------------------------------------------------
    # Signos tipográficos («×») pasan a ASCII antes de consultar; dos nombres
    # que solo difieren en ellos son una consulta y no generan un prefijo común
    # sin la palabra distintiva («Obra Común» de «Obra Común A×B» y «Obra Común AxB Dos»).
    # ------------------------------------------------------------
    def test_typographic_signs_fold_before_querying(self):
        plan, _ = search_plan(('Obra Común A×B', 'Obra Común AxB Dos', 'Obra Común AxB'), phrase=True)
        self.assertEqual([name for name, _ in plan], ['Obra Común AxB', 'Obra Común AxB Dos'])


class PhraseSearchTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Con fichas por frase no se repite nada en modo amplio; sin ninguna, se
    # repiten los nombres como consulta amplia. La WebUI literal no usa frase.
    # ------------------------------------------------------------
    async def test_broad_only_when_phrase_finds_nothing(self):
        context = SearchContext(action='tvsearch', tracker_query='Serie', tracker_aliases=('Serie', 'Alias'))
        found = FakeIndexer({('Serie', True): [{'guid': 'UNF-1'}]})
        rows = await search_context_indexer(found, context, '', 10**9)
        self.assertEqual([row['guid'] for row in rows], ['UNF-1'])
        self.assertEqual(found.calls, [('Serie', True), ('Alias', True)])
        empty = FakeIndexer({('Alias', False): [{'guid': 'UNF-2'}]})
        rows = await search_context_indexer(empty, context, '', 10**9)
        self.assertEqual([row['guid'] for row in rows], ['UNF-2'])
        self.assertEqual(empty.calls, [('Serie', True), ('Alias', True), ('Serie', False), ('Alias', False)])
        literal = FakeIndexer({})
        from dataclasses import replace
        await search_context_indexer(literal, replace(context, interactive=True), '', 10**9)
        self.assertEqual(literal.calls, [('Serie', False)])


if __name__ == '__main__':
    unittest.main()

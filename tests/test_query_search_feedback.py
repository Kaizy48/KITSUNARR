"""Prefiltro antes de raspar y evidencia de consulta: DB efímera, HTTP simulado."""

import asyncio
from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import FastAPI
from dataclasses import replace
from sqlmodel import SQLModel, Session, select

from core.app.catalog_io import catalog_session
from core.database.connection import create_sqlite_engine
from core.database.models import Series, Season, SystemConfig, TorrentCache, TorrentSeriesCandidate, TorrentCandidatePool
from services.metadata.search import SearchContext, resolve_search, search_context_indexer
from services.metadata.title_filter import title_match
from services.metadata.query_identity import query_candidate, seed_query_identity, seeded_candidates
from services.metadata.identity_store import prepare_identity, commit_identity
from services.metadata.identity_runner import IdentityRunner
from services.metadata.identity import IdentityAnswer, IdentityCandidate, CandidateSet, deterministic_identity, identity_title
import core.app.indexers.unionfansub as union
import api.ui.system as system


class QuerySearchTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Esquema temporal completo y maestros acreditados sintéticos; nunca datos
    # de instalación ni red. Limpieza devuelve conexiones antes de borrar carpeta.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='query-search-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='test', sonarr_url='http://sonarr.test', sonarr_key='a'*32))
            session.add(Series(id=1, tvdb_id=100, title='Rent a Girlfriend', aliases=['Kanojo Okarishimasu'],
                origin='sonarr_library', in_sonarr_library=True, sonarr_series_id=9,
                identity_verified_at=datetime(2026, 1, 1), metadata_synced_at=datetime(2026, 1, 1)))
            session.commit()
            session.add(Season(series_id=1, season_number=2))
            session.add(TorrentCache(guid='UNF-1_base', original_title='Rent a Girlfriend S02',
                enriched_title='Rent a Girlfriend S02', size_bytes=1024))
            session.commit()
        self.context = SearchContext(text='Rent a girlfriend', tracker_query='Rent a girlfriend',
            query_candidates=query_candidate(self.engine, 100))

    # ------------------------------------------------------------
    # Casos positivos con sufijos y negativos con palabras compartidas, números
    # cortos, CJK, Unicode/acentos y entradas inválidas. Similitud != identidad.
    # ------------------------------------------------------------
    def test_prefilter_matrix(self):
        cases = [('Rent a girlfriend', 'Girlfriend X Girlfriend', False),
            ('Rent a girlfriend', 'Mysterious Girlfriend X', False),
            ('Rent a girlfriend', '[Group] Rent-a-Girlfriend Temporada 2 [1080p HEVC]', True),
            ('Rent a girlfriend', 'Rent a Girlfriend S2', True),
            ('Rent a girlfriend', 'Rent a Girlfreind [BD]', True),
            ('Kanojo Okarishimasu', 'Kanojo mo Kanojo', False),
            ('Kanojo Okarishimasu', 'Kanojo, Okarishimasu 2 (Fansub)', True),
            ('Go-Toubun no Hanayome', 'Gotoubun no Hanayome S2', True),
            ('Gotoubun no Hanayome', 'Go-Toubun no Hanayome', True),
            ('86', '186 [1080p]', False), ('86', '86 Eighty Six S01', True),
            ('Re:Zero', 'Re Zero kara Hajimeru Isekai Seikatsu Season 3', True),
            ('東京喰種', '東京喰種 S2', True), ('東京喰種', '東京リベンジャーズ', False),
            ('Pokémon', 'Pokemon Temporada 1', True), ('', 'RSS sin filtrar', True),
            ('!!!', 'Anime', False), ('Rent a girlfriend', None, False),
            ('a'*2001, 'a'*2001, False), ('3-gatsu no Lion', 'Sangatsu no Lion', False)]
        for query, title, accepted in cases:
            with self.subTest(query=query[:50], title=title):
                self.assertEqual(title_match(query, title)[0], accepted)

    # ------------------------------------------------------------
    # Demuestra frontera real: rechazo del listado nunca lee ficha de detalle.
    # El válido usa caché y solo se emite una petición browse, no detalles/AJAX.
    # ------------------------------------------------------------
    async def test_reject_before_details_and_cache(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = httpx.Response(200, text='page', request=httpx.Request('GET', 'https://test/'))
        rows = [dict(guid='UNF-2_base', source_guid='2', raw_title='Girlfriend X Girlfriend', original_title='Girlfriend X Girlfriend', fansub='Group'),
                dict(guid='UNF-1_base', source_guid='1', raw_title='Rent a Girlfriend S02', original_title='Rent a Girlfriend S02', fansub='Group')]
        indexer = union.UnionFansubIndexer()
        with patch.object(union, 'engine', self.engine), patch.object(union.httpx, 'AsyncClient', return_value=client), patch.object(indexer, '_is_authenticated_tracker_page', return_value=True), patch.object(indexer, '_parse_search_rows', return_value=rows), patch.object(indexer, '_has_next_search_page', return_value=False):
            found = await indexer.search_for_context('Rent a girlfriend', '', budget_seconds=5, max_results=50)
        self.assertEqual([row['guid'] for row in found], ['UNF-1_base'])
        client.get.assert_awaited_once()
        self.assertIn('browse.php', client.get.call_args.args[0])

    # ------------------------------------------------------------
    # Una fila de otra categoría (novelas, música…) se descarta en el listado
    # aunque el título coincida; la URL pide solo las categorías de anime.
    # ------------------------------------------------------------
    async def test_non_anime_rows_are_rejected_before_details(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = httpx.Response(200, text='page', request=httpx.Request('GET', 'https://test/'))
        rows = [dict(guid='UNF-3_base', source_guid='3', raw_title='Rent a Girlfriend', original_title='Rent a Girlfriend',
                     fansub='Group', category='17'),
                dict(guid='UNF-1_base', source_guid='1', raw_title='Rent a Girlfriend S02', original_title='Rent a Girlfriend S02',
                     fansub='Group', category='1')]
        indexer = union.UnionFansubIndexer()
        with patch.object(union, 'engine', self.engine), patch.object(union.httpx, 'AsyncClient', return_value=client), patch.object(indexer, '_is_authenticated_tracker_page', return_value=True), patch.object(indexer, '_parse_search_rows', return_value=rows), patch.object(indexer, '_has_next_search_page', return_value=False):
            found = await indexer.search_for_context('Rent a girlfriend', '', budget_seconds=5, max_results=50)
        self.assertEqual([row['guid'] for row in found], ['UNF-1_base'])
        self.assertIn('&c13=1&c1=1&c2=1&c3=1', client.get.call_args.args[0])

    # ------------------------------------------------------------
    # El mismo listado admite nombre alternativo solo en modo Sonarr. Ejercita
    # dispatcher y scraper real con SQL temporal/HTTP simulado: una consulta,
    # ningún details/AJAX y nunca alta/vínculo automático por el prefiltro.
    # ------------------------------------------------------------
    async def test_alias_filter_reaches_scraper_and_interactive_stays_literal(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = httpx.Response(200, text='page', request=httpx.Request('GET', 'https://test/'))
        rows = [dict(guid='UNF-1_base', source_guid='1', raw_title='Kanojo Okarishimasu S2', original_title='Kanojo Okarishimasu S2', fansub='Group'),
                dict(guid='UNF-2_base', source_guid='2', raw_title='Girlfriend X Girlfriend', original_title='Girlfriend X Girlfriend', fansub='Group')]
        indexer = union.UnionFansubIndexer()
        context = replace(self.context, filter_aliases=('Rent a girlfriend', 'Kanojo Okarishimasu'))
        with patch.object(union, 'engine', self.engine), patch.object(union.httpx, 'AsyncClient', return_value=client), patch.object(indexer, '_is_authenticated_tracker_page', return_value=True), patch.object(indexer, '_parse_search_rows', return_value=rows), patch.object(indexer, '_has_next_search_page', return_value=False):
            found = await search_context_indexer(indexer, context, '', asyncio.get_running_loop().time() + 5)
            self.assertEqual([row['guid'] for row in found], ['UNF-1_base'])
            literal = await search_context_indexer(indexer, replace(context, interactive=True,
                tracker_aliases=('Kanojo Okarishimasu',)), '', asyncio.get_running_loop().time() + 5)
            self.assertEqual(literal, [])
        self.assertEqual(client.get.await_count, 2)
        phrase, literal = (call.args[0] for call in client.get.call_args_list)
        self.assertIn('search=%22Rent+a+girlfriend%22', phrase)
        self.assertIn('search=Rent+a+girlfriend&', literal)
        with Session(self.engine) as session:
            self.assertIsNone(session.get(TorrentCache, 'UNF-1_base').series_id)

    # ------------------------------------------------------------
    # Resolución por ID transmite todos los aliases de la serie elegida al
    # prefiltro, pero mantiene tres consultas máximo y no mezcla otros IDs.
    # Sonarr real sustituido por hipótesis en memoria, sin red ni maestros extra.
    # ------------------------------------------------------------
    async def test_resolve_scopes_filter_aliases_to_chosen_series(self):
        from services.metadata.catalog import SonarrCatalog
        chosen = IdentityCandidate(tvdb_id=100, title='Rent a girlfriend',
            aliases=['Kanojo Okarishimasu', 'KanoKari', 'Rental Girlfriend', 'RentAGirlfriend'])
        other = IdentityCandidate(tvdb_id=200, title='Girlfriend X Girlfriend')
        found = replace(self.context.query_candidates, candidates=(chosen, other))
        catalog = SonarrCatalog(self.engine)
        with patch.object(catalog, 'query_hypothesis', new=AsyncMock(return_value=found)):
            context = await resolve_search(replace(self.context, tvdb_id=100), self.engine, catalog)
        self.assertEqual(len(context.tracker_aliases), 5)
        self.assertIn('Rental Girlfriend', context.filter_aliases)
        self.assertNotIn(other.title, context.filter_aliases)
        literal = await resolve_search(replace(context, interactive=True), self.engine, catalog)
        self.assertEqual(literal.filter_aliases, ())
        self.assertEqual(literal.tracker_aliases, ())

    # ------------------------------------------------------------
    # Inserta semillas mediante la misma transacción usada por ambos endpoints.
    # Devuelve copia sin sesión; no participa ningún worker/red.
    # ------------------------------------------------------------
    def seed(self, context=None):
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'UNF-1_base')
            seed_query_identity(session, row, context or self.context)
            return row.model_dump()


    # Sembrar nunca vincula, repeticiones no reinician terminales y consulta UI
    # no crea ninguna hipótesis aunque reciba por error un contexto con IDs.
    async def test_seed_only_and_interactive_isolation(self):
        self.assertIsNone(self.seed()['series_id'])
        snapshot = prepare_identity(self.engine, 'UNF-1_base')
        self.assertEqual([c.tvdb_id for c in seeded_candidates(self.engine, snapshot).candidates], [100])
        with Session(self.engine) as session:
            row = session.get(TorrentCache, snapshot.guid)
            row.identification_status = 'blocked'
            session.add(row); session.commit()
        self.assertEqual(self.seed()['identification_status'], 'blocked')
        remote = SimpleNamespace(find_candidates=AsyncMock(), discover_candidates=AsyncMock())
        result = await resolve_search(replace(self.context, interactive=True), self.engine, remote)
        self.assertIsNone(result.query_candidates)
        remote.find_candidates.assert_not_awaited()
        remote.discover_candidates.assert_not_awaited()
        with catalog_session(self.engine, write=True) as session:
            session.add(TorrentCache(guid='new', original_title='Anime', enriched_title='Anime'))
            session.flush()
            seed_query_identity(session, session.get(TorrentCache, 'new'), replace(self.context, interactive=True))
            self.assertIsNone(session.get(TorrentCandidatePool, 'new'))

    # Dos búsquedas añaden IDs sin reemplazar; invalida snapshots en vuelo sin
    # generar maestros. Una conexión modificada y decisiones manuales se protegen.
    def test_additive_pool_revision_and_connection_guard(self):
        snapshot = prepare_identity(self.engine, 'UNF-1_base')
        self.seed()
        other = IdentityCandidate(tvdb_id=200, title='Another')
        self.seed(replace(self.context, query_candidates=replace(self.context.query_candidates, candidates=(other,), evidence=())))
        found = seeded_candidates(self.engine, prepare_identity(self.engine, snapshot.guid))
        self.assertEqual({c.tvdb_id for c in found.candidates}, {100, 200})
        self.assertFalse(commit_identity(self.engine, snapshot, [], None))
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Series)).all()), 1)
            row = session.get(TorrentCache, snapshot.guid)
            row.identity_source = 'manual'; session.add(row); session.commit()
        self.assertIsNone(self.seed()['series_id'])

    # Umbral completo, temporadas explícitas y alias. GATE no equivale a Steins;
    # los números sin etiqueta se conservan, empates no seleccionan el primero.
    def test_deterministic_threshold_and_gate(self):
        gate = IdentityCandidate(tvdb_id=295222, title='Gate: Jieitai Kanochi nite, Kaku Tatakaeri', aliases=['GATE'])
        steins = IdentityCandidate(tvdb_id=244061, title='Steins;Gate')
        self.assertEqual(deterministic_identity('GATE S2', [gate, steins]), 295222)
        self.assertEqual(deterministic_identity('Steins;Gate', [gate, steins]), 244061)
        self.assertIsNone(deterministic_identity('GATE', [steins]))
        self.assertEqual(identity_title('[Union Fansub | Group] Anime Temporada2 [1080p]'), 'Anime')
        self.assertEqual(identity_title('Anime 2'), 'Anime 2')
        self.assertEqual(identity_title('Anime 2nd Season'), 'Anime')
        self.assertEqual(identity_title('[Oshi no Ko]'), 'Oshi no Ko')
        duplicate = IdentityCandidate(tvdb_id=999, title='GATE')
        self.assertIsNone(deterministic_identity('GATE', [gate, duplicate]))

    # Endpoint de la opción retirada no existe y tampoco se registra su modelo
    # en un esquema nuevo; no se elimina destructivamente ninguna tabla antigua.
    async def test_removed_setting(self):
        app = FastAPI(); app.include_router(system.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            self.assertEqual((await client.post('/api/ui/system/search-policy', json={})).status_code, 404)
        self.assertNotIn('search_policy', SQLModel.metadata.tables)

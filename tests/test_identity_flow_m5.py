"""Identidad: candidatos, lote finito y transporte IA; SQLite temporal/red simulada."""

import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from sqlmodel import Session, SQLModel, select

from core.database.connection import create_sqlite_engine
from core.database.models import Series, SystemConfig, TorrentCache, TorrentCandidatePool, Episode
from services.arr.sonarr_contracts import SonarrSeries, SonarrSeason, SonarrEpisode
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import SonarrCatalog, CatalogError
from services.metadata.contracts import SeriesData
from services.metadata.identity import IdentityAnswer, IdentityCandidate
from services.metadata.identity_runner import IdentityRunner
from services.metadata import identity_store as store
from services.ai.identity import identify_ollama, IdentityAIError


# ------------------------------------------------------------
# DTO Sonarr sintético y acreditado con ID interno distinto del externo; origen
# lookup si local=None. Sin red ni estado compartido, fecha nueva por llamada.
# ------------------------------------------------------------
def remote_series(identifier=101, title="Anime", aliases=(), local=7):
    return SonarrSeries(series=SeriesData(tvdb_id=identifier, title=title, aliases=list(aliases),
        sonarr_series_id=local, origin="sonarr_library" if local else "sonarr_lookup",
        in_sonarr_library=local is not None, identity_verified_at=datetime.now(),
        metadata_synced_at=datetime.now()), seasons=[SonarrSeason(season_number=1)])


class IdentityFlowTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB/FKs temporal y cliente Sonarr mock cerrado por catálogo. No secretos ni
    # sockets reales; cleanup registrado antes de crear tablas/configuración.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix="kitsunarr-m5-flow-")
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / "test.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key="fake", sonarr_url="http://sonarr.test", sonarr_key="fake"))
            session.add(TorrentCache(guid="a", original_title="Anime", enriched_title="Anime"))
            session.add(TorrentCache(guid="b", original_title="Anime", enriched_title="Anime"))
            session.commit()
        self.remote = AsyncMock()
        self.remote.__aenter__.return_value = self.remote
        self.remote.list_series.return_value = [remote_series()]
        self.remote.lookup_series.return_value = [remote_series()]
        self.remote.get_series_by_tvdb_id.return_value = remote_series()
        self.remote.get_series.return_value = remote_series()
        self.remote.get_episodes.return_value = [SonarrEpisode(sonarr_series_id=7,
            sonarr_episode_id=99, season_number=1, episode_number=1, title='Pilot')]
        # ------------------------------------------------------------
        # Devuelve el cliente inyectado; catálogo posee su contexto/cierre.
        # ------------------------------------------------------------
        def factory(*auth):
            return self.remote
        self.catalog = SonarrCatalog(self.engine, client_factory=factory)
        self.runner = IdentityRunner(self.catalog)

    # ------------------------------------------------------------
    # Devuelve copia de una fila con sesión cerrada para assertions del test.
    # ------------------------------------------------------------
    def row(self, guid="a"):
        with Session(self.engine) as session:
            return session.get(TorrentCache, guid).model_dump()

    # ------------------------------------------------------------
    # recognize identifica una ficha sin guardar con las reglas del worker y no
    # escribe maestros; un título ajeno a la biblioteca devuelve None.
    # ------------------------------------------------------------
    async def test_recognize_does_not_write(self):
        from types import SimpleNamespace
        for title, expected in (('Anime', remote_series().series.tvdb_id), ('Otra obra distinta', None)):
            snapshot = SimpleNamespace(guid='n', title=title, fansub=None, description='', files_json=None, forum_title=None)
            self.assertEqual(await self.runner.recognize(snapshot), expected)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # Descubrimiento conserva cinco adicionales de biblioteca, pero cero maestros.
    # Query por ID tampoco materializa maestros antes de confirmar episodios.
    async def test_discovery_and_query_do_not_create_metadata(self):
        self.remote.list_series.return_value = [remote_series(i, 'Anime') for i in range(1, 13)]
        result = await self.catalog.discover_candidates('Anime')
        self.assertEqual(len(result.candidates), 5)
        # Una petición por ID no queda bloqueada por el worker del catálogo.
        async with self.catalog._lock:
            await self.catalog.query_hypothesis(101)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])
        self.remote.get_episodes.assert_not_awaited()

    # Sonarr lookup omite aliases; el índice RAM los completa sin persistirlo.
    # Gotoubun se compara con alias japonés sin necesidad de IA ni hardcodes.
    async def test_lookup_aliases_cached_without_metadata(self):
        self.remote.lookup_series.return_value = [remote_series(355966, 'The Quintessential Quintuplets', local=None)]
        self.remote.list_series.return_value = [remote_series(355966, 'The Quintessential Quintuplets', ['Gotoubun no Hanayome'])]
        from services.metadata.identity import deterministic_identity
        for _ in range(2):
            found = await self.catalog.discover_candidates('Gotoubun no Hanayome')
            self.assertEqual(deterministic_identity('Gotoubun no Hanayome', found.candidates), 355966)
        self.remote.list_series.assert_awaited_once()
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # Sin biblioteca o episodios, no hay vínculo ni maestro. Resultado terminal
    # conserva DTO para recordar recomendaciones; el ID sale del conjunto elegible.
    async def test_missing_or_empty_library_is_rejected(self):
        self.remote.get_series_by_tvdb_id.return_value = None
        await self.runner.process(['a'])
        self.remote.get_series_by_tvdb_id.return_value = remote_series()
        self.remote.get_episodes.return_value = []
        await self.runner.process(['b'])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])
            for guid in ('a', 'b'):
                self.assertEqual(session.get(TorrentCache, guid).identification_status, 'blocked')
                pool = session.get(TorrentCandidatePool, guid)
                self.assertEqual([item['tvdb_id'] for item in pool.candidates], [101])
                self.assertEqual(pool.rejected, [101])
        from services.metadata.query_identity import seeded_candidates
        self.assertEqual(seeded_candidates(self.engine, store.prepare_identity(self.engine, 'a')).candidates, ())

    # La IA no puede puentear null con un exacto. Null termina tras una petición,
    # sin confirmar ni reintentar. Toda elección se limita a IDs enviados.
    async def test_ai_null_stops_without_automatic_exact(self):
        self.runner.infer = AsyncMock(return_value=IdentityAnswer(tvdb_id=None, translated_title='Anime'))
        await self.runner.process(['a'])
        self.runner.infer.assert_awaited_once()
        self.remote.get_series_by_tvdb_id.assert_not_awaited()
        self.assertEqual(self.row()['identification_status'], 'blocked')

    # Repetir una consulta con un ID ya descartado no reactiva el error terminal.
    # Solo una hipótesis nueva o reintento explícito vuelve a abrir la revisión.
    async def test_query_does_not_reopen_rejected_candidate(self):
        from core.app.catalog_io import catalog_session
        from services.metadata.query_identity import seed_query_identity
        from services.metadata.search import SearchContext
        found = await self.catalog.query_hypothesis(101)
        self.remote.get_series_by_tvdb_id.return_value = None
        await self.runner.process(['a'])
        previous = self.row()['identity_input_revision']
        with catalog_session(self.engine, write=True) as session:
            seed_query_identity(session, session.get(TorrentCache, 'a'), SearchContext(query_candidates=found))
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.assertEqual(self.row()['identity_input_revision'], previous)

    # Cinco selecciones como máximo, sin repetir IDs rechazados. Lista residual
    # elegible queda disponible, junto a memoria de rechazos, sin sexto intento.
    async def test_five_rejections_bound(self):
        self.remote.list_series.return_value = [remote_series(i, 'Anime') for i in range(1, 11)]
        self.remote.get_series_by_tvdb_id.return_value = None
        seen = []
        # ------------------------------------------------------------
        # Selección controlada del primer ID restante, para verificar exclusión.
        # ------------------------------------------------------------
        async def choose(snapshot, found):
            identifier = found.candidates[0].tvdb_id
            seen.append(identifier)
            return IdentityAnswer(tvdb_id=identifier, translated_title='Anime')
        self.runner.infer = choose
        await self.runner.process(['a'])
        self.assertEqual(seen, [1, 2, 3, 4, 5])
        self.assertEqual(self.remote.get_series_by_tvdb_id.await_count, 5)
        self.assertEqual(self.row()['identification_status'], 'blocked')
        with Session(self.engine) as session:
            pool = session.get(TorrentCandidatePool, 'a')
            self.assertEqual(len(pool.candidates), 5)
            self.assertEqual(pool.rejected, [1, 2, 3, 4, 5])
            self.assertEqual(session.exec(select(Series)).all(), [])

    # Caída remota no prueba candidato incorrecto: conserva hipótesis y backoff.
    # Éxito posterior confirma episodios/serie antes del vínculo de torrent.
    async def test_transport_preserves_candidate_then_confirms(self):
        self.remote.get_episodes.side_effect = SonarrError('timeout')
        await self.runner.process(['a'])
        self.assertEqual(self.row()['identification_status'], 'transient_error')
        with Session(self.engine) as session:
            self.assertEqual(session.get(TorrentCandidatePool, 'a').rejected, [])
            self.assertEqual(session.exec(select(Series)).all(), [])
        self.remote.get_episodes.side_effect = None
        await self.runner.process(['a'])
        self.assertEqual(self.row()['identification_status'], 'ready')
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Episode)).all()), 1)

    # Portabilidad de hipótesis sin crear maestros ni exportar huella privada.
    # Importar conserva pistas, pero exige nueva autoridad Sonarr en destino.
    async def test_pending_candidate_export_import(self):
        from core.app.catalog_io import export_catalog, import_catalog
        from services.metadata.query_identity import save_hypotheses
        found = await self.catalog.discover_candidates('Anime')
        save_hypotheses(self.engine, store.prepare_identity(self.engine, 'a'), found)
        raw = export_catalog(self.engine)
        self.assertNotIn(found.connection.hex().encode(), raw)
        with tempfile.TemporaryDirectory(prefix='identity-portable-') as root:
            destination = create_sqlite_engine(Path(root) / 'copy.db')
            try:
                SQLModel.metadata.create_all(destination)
                import_catalog(destination, raw)
                with Session(destination) as session:
                    pool = session.get(TorrentCandidatePool, 'a')
                    self.assertEqual(pool.candidates[0]['tvdb_id'], 101)
                    self.assertEqual(pool.connection, '')
                    self.assertEqual(session.exec(select(Series)).all(), [])
            finally:
                destination.dispose()

    # ------------------------------------------------------------
    # Alias realista que lookup textual puede ignorar: biblioteca gana, consulta
    # fría una vez y caliente cero. Sin IA, episodios o altas de series.
    # ------------------------------------------------------------
    async def test_library_alias_before_lookup_and_cache(self):
        self.remote.list_series.return_value = [remote_series(355966, "The Quintessential Quintuplets", ["Gotoubun no Hanayome"])]
        for _ in range(2):
            result = await self.catalog.find_candidates("Gotoubun no Hanayome")
            self.assertEqual(result.obvious_id, 355966)
            self.assertEqual(result.candidates[0].tvdb_id, 355966)
            self.assertFalse(result.evidence)
        self.assertEqual(await self.catalog.read(), [])
        self.remote.list_series.assert_awaited_once()
        self.remote.lookup_series.assert_not_awaited()

    # ------------------------------------------------------------
    # Lookup no hereda prioridad de orden, acredita solo candidatos plausibles
    # y rechaza lista vacía como match. IDs de Sonarr y PK locales no se mezclan.
    # ------------------------------------------------------------
    async def test_lookup_reorders_candidates_and_empty(self):
        self.remote.lookup_series.return_value = [remote_series(83359, "Ga-Rei-Zero", local=None),
            remote_series(305089, "Re:Zero", local=None)]
        result = await self.catalog.find_candidates("Re:Zero")
        self.assertEqual(result.obvious_id, 305089)
        self.assertFalse(result.evidence)
        self.assertEqual(await self.catalog.read(), [])
        self.remote.lookup_series.return_value = []
        result = await self.catalog.find_candidates("Título inexistente")
        self.assertEqual(result.candidates, ())
        self.assertIsNone(result.obvious_id)

    # ------------------------------------------------------------
    # Consulta nominal: un exacto inequívoco no queda oculto por >8 similares.
    # Dos exactos conservan ambigüedad; nunca elegir solo el primero de Sonarr.
    # ------------------------------------------------------------
    async def test_query_exact_preference_before_overflow(self):
        self.remote.lookup_series.return_value = [remote_series(100, 'Rent-a-Girlfriend', local=None)] + [
            remote_series(i, f'Rent Girlfriend {i}', local=None) for i in range(101, 112)]
        found = await self.catalog.find_candidates('Rent a girlfriend', prefer_exact=True)
        self.assertEqual(found.obvious_id, 100)
        self.assertFalse(found.overflow)
        self.assertEqual(len(found.candidates), 1)
        self.remote.lookup_series.return_value.append(remote_series(200, 'Rent a girlfriend', local=None))
        found = await self.catalog.find_candidates('Rent a girlfriend', prefer_exact=True)
        self.assertIsNone(found.obvious_id)
        self.assertEqual(len(found.candidates), 2)

    # ------------------------------------------------------------
    # Nueve exactos no se transforman en un match único ni se envían a IA después
    # de truncar; exige revisión y memoria/contexto limitados a ocho candidatos.
    # ------------------------------------------------------------
    async def test_overflow_blocks_ai_choice(self):
        self.remote.list_series.return_value = [remote_series(i, local=i) for i in range(1, 10)]
        infer = AsyncMock()
        self.runner.infer = infer
        result = await self.catalog.find_candidates("Anime")
        self.assertTrue(result.overflow)
        self.assertIsNone(result.obvious_id)
        self.assertEqual(len(result.candidates), 8)
        self.remote.lookup_series.return_value = []
        with patch.object(self.catalog, "discover_candidates", new=AsyncMock(return_value=result)):
            await self.runner.process(["a"])
        infer.assert_not_awaited()
        self.assertEqual(self.row()["identification_status"], "blocked")

    # Checker fuerza una inferencia incluso con coincidencia exacta Sonarr;
    # conserva autoridad del ID Sonarr y confirma resultado por el runner real.
    async def test_import_checker_forces_inference_on_exact_match(self):
        self.runner.infer = AsyncMock(return_value=IdentityAnswer(tvdb_id=101, translated_title='Anime'))
        result = await self.runner.process(['a'], force_ai=True)
        self.assertEqual(result['processed'], 1)
        self.runner.infer.assert_awaited_once()
        self.assertEqual(self.row()['identification_status'], 'ready')

    # Una reserva de importación excluye trabajo implícito, sin pausar búsquedas
    # globalmente; su revisión explícita sigue permitida para el supervisor.
    async def test_import_reservations_exclude_background_only(self):
        self.runner.import_review_guids.add('a')
        await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'pending')
        self.assertEqual(self.row('b')['identification_status'], 'ready')
        await self.runner.process(['a'])
        self.assertEqual(self.row()['identification_status'], 'ready')

    # ------------------------------------------------------------
    # [] significa cero trabajo y no activa red; selección agotada no cae a cola
    # global. None sí consume pendientes; terminales no se repiten.
    # ------------------------------------------------------------
    async def test_empty_specific_and_automatic_scopes(self):
        self.assertEqual((await self.runner.process([]))["processed"], 0)
        self.remote.list_series.assert_not_awaited()
        result = await self.runner.process(["a", "a", "missing"])
        self.assertEqual(result, {"processed": 1, "skipped": 1, "failed": 0})
        self.assertEqual(self.row("b")["identification_status"], "pending")
        self.assertEqual((await self.runner.process())["processed"], 1)
        self.assertEqual((await self.runner.process())["processed"], 0)

    # ------------------------------------------------------------
    # Sin candidatos se admite limpieza textual sin identidad; no bloquea las
    # siguientes fichas ni vuelve a consultar terminales. La aplicación
    # legacy no usa todavía este runner; la regresión cubre el nuevo contrato.
    # ------------------------------------------------------------
    async def test_no_candidates_is_terminal_and_ai_cannot_invent(self):
        self.remote.list_series.return_value = []
        self.remote.lookup_series.return_value = []
        infer = AsyncMock(return_value=IdentityAnswer(tvdb_id=None, translated_title="Anime"))
        self.runner.infer = infer
        await self.runner.process(["a"])
        self.assertEqual(self.row()["identification_status"], "blocked")
        infer.assert_not_awaited()
        self.remote.lookup_series.return_value = [remote_series()]
        # Simula una nueva ventana de caché tras cambiar el proveedor ficticio.
        self.remote.list_series.return_value = [remote_series()]
        self.catalog._hypothesis_until = 0
        infer.return_value = IdentityAnswer(tvdb_id=999, translated_title="Anime")
        self.assertEqual((await self.runner.process(["b"]))["failed"], 1)
        self.assertIsNone(self.row("b")["series_id"])
        self.assertEqual(self.row("b")["identification_status"], "blocked")
        self.assertEqual(store.pending_identities(self.engine), [])

    # ------------------------------------------------------------
    # Identidad manual no recibe consultas/reset, pero normalización independiente
    # sí se procesa. Dos llamadas comparten claim del lote.
    # Cancelar libera lock y no confirma un snapshot incompleto; sin tareas hijas.
    # ------------------------------------------------------------
    async def test_manual_claim_and_cancellation(self):
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "a");row.identity_source = "manual"
            session.add(row);session.commit()
        self.assertEqual((await self.runner.process(["a"]))["processed"], 1)
        self.remote.list_series.assert_not_awaited()
        entered, release = asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Simula red pendiente; cancelación del caller debe llegar a esta espera.
        # ------------------------------------------------------------
        async def wait(*args):
            entered.set();await release.wait()
            return []
        self.remote.list_series.side_effect = wait
        task = asyncio.create_task(self.runner.process(["b"]))
        await entered.wait()
        with self.assertRaises(CatalogError):
            await self.runner.process(["b"])
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.runner._lock.locked())
        self.assertEqual(self.row("b")["identification_status"], "pending")

    # ------------------------------------------------------------
    # Fallo por ficha no monopoliza el lote; next_retry expone vencimiento exacto
    # y excluye errores antes de plazo. Simula caída lookup, no configuración.
    # ------------------------------------------------------------
    async def test_transient_backoff_without_starvation(self):
        self.remote.list_series.return_value = []
        self.remote.list_series.side_effect = [SonarrError("timeout"), []]
        self.assertEqual(await self.runner.process(), {"processed": 1, "skipped": 0, "failed": 1})
        self.assertEqual(store.pending_identities(self.engine), [])
        due = store.next_identity_retry(self.engine)
        self.assertEqual(due, self.row()["identification_next_retry_at"])
        self.assertEqual(store.pending_identities(self.engine, now=due+timedelta(seconds=1)), ["a"])

    # ------------------------------------------------------------
    # Edición/borrado del catálogo después de staging no vincula una respuesta
    # obsoleta. También retirar configuración invalida snapshot sin lanzar secreto.
    # ------------------------------------------------------------
    async def test_evidence_and_removed_connection_reject_commit(self):
        snapshot = store.prepare_identity(self.engine, "a")
        staged = await self.catalog.prepare_series(101, expected_connection=snapshot.connection)
        self.assertEqual(await self.catalog.read(), [])
        await self.catalog.resolve(101, force=True)
        with self.assertRaises(CatalogError) as error:
            await self.catalog.commit_staged(staged, store.commit_identity, snapshot)
        self.assertEqual(error.exception.code, "changed")
        self.assertIsNone(self.row()["series_id"])
        staged = await self.catalog.prepare_series(101, expected_connection=snapshot.connection)
        with Session(self.engine) as session:
            conf = session.get(SystemConfig, 1);conf.sonarr_key = None
            session.add(conf);session.commit()
        self.assertFalse(await self.catalog.commit_staged(staged, store.commit_identity, snapshot))

    # Si desaparece el torrent durante HTTP, el commit no crea maestro ni
    # episodios. La misma preparación puede consultarse sin efectos SQLite.
    async def test_deleted_torrent_cannot_materialize_staged_series(self):
        snapshot = store.prepare_identity(self.engine, 'a')
        staged = await self.catalog.prepare_series(101, expected_connection=snapshot.connection)
        with Session(self.engine) as session:
            session.delete(session.get(TorrentCache, 'a'))
            session.commit()
        self.assertFalse(await self.catalog.commit_staged(staged, store.commit_identity, snapshot))
        self.assertEqual(await self.catalog.read(), [])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Episode)).all(), [])

    # ------------------------------------------------------------
    # Una decisión manual tomada mientras IA espera no recibe la escritura vieja.
    # Callback simula una edición concurrente, sin sockets ni datos reales.
    # ------------------------------------------------------------
    async def test_manual_edit_during_inference_wins(self):
        self.remote.list_series.return_value = [remote_series(101, 'Anime nuevo')]
        self.remote.lookup_series.return_value = [remote_series(101, "Anime nuevo", local=None)]
        # ------------------------------------------------------------
        # Simula usuario que confirma una ausencia manual durante la inferencia.
        # ------------------------------------------------------------
        async def infer(snapshot, found):
            with Session(self.engine) as session:
                row = session.get(TorrentCache, snapshot.guid)
                row.identity_source = "manual"
                session.add(row);session.commit()
            return IdentityAnswer(tvdb_id=101, translated_title="Anime")
        self.runner.infer = infer
        self.assertEqual((await self.runner.process(["a"]))["skipped"], 1)
        self.assertIsNone(self.row()["series_id"])
        self.assertEqual(self.row()["identity_source"], "manual")

    # ------------------------------------------------------------
    # Cambiar Sonarr durante lookup impide acreditar respuestas del destino viejo;
    # un borrado de configuración tampoco se transforma en not_found terminal.
    # ------------------------------------------------------------
    async def test_configuration_change_during_lookup(self):
        self.remote.list_series.return_value = []
        # ------------------------------------------------------------
        # Modifica solo config ficticia cuando la consulta remota estaría en
        # vuelo.
        # ------------------------------------------------------------
        async def lookup(title):
            with Session(self.engine) as session:
                config = session.get(SystemConfig, 1)
                config.sonarr_url = "http://changed.test"
                session.add(config);session.commit()
            return [remote_series(local=None)]
        self.remote.lookup_series.side_effect = lookup
        with self.assertRaises(CatalogError) as error:
            await self.catalog.find_candidates("Anime")
        self.assertEqual(error.exception.code, "changed")
        self.assertIsNone(self.row()["series_id"])

    # ------------------------------------------------------------
    # Falta de configuración no realiza red ni consume la cola. La composición
    # deberá esperar un evento de configuración, nunca reintentar en bucle.
    # ------------------------------------------------------------
    async def test_unconfigured_stops_before_network(self):
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1);config.sonarr_url = None
            session.add(config);session.commit()
        with self.assertRaises(SonarrError):
            await self.runner.process()
        self.remote.list_series.assert_not_awaited()
        self.assertEqual(self.row()["identification_attempt_count"], 0)


class BodyStream(httpx.AsyncByteStream):
    # ------------------------------------------------------------
    # Stream raw sintético para verificar límite/cierre HTTP sin conexiones
    # reales.
    # ------------------------------------------------------------
    def __init__(self, body):
        self.body, self.closed = body, False

    # ------------------------------------------------------------
    # Un bloque de bytes simula el stream recibido por HTTPX; no escribe disco.
    # ------------------------------------------------------------
    async def __aiter__(self):
        yield self.body

    # ------------------------------------------------------------
    # Marca cierre observable incluso ante fallo de validación o límite.
    # ------------------------------------------------------------
    async def aclose(self):
        self.closed = True


class OllamaIdentityTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Respuesta estándar completa de Ollama, con answer configurable y serializada
    # como bytes; solo datos sintéticos. No se invoca ningún modelo real.
    # ------------------------------------------------------------
    def body(self, answer=None, **extra):
        return json.dumps({"done": True, "done_reason": "stop", "message": {"content": json.dumps(
            answer or {"tvdb_id": None, "translated_title": "Anime"})}, **extra}).encode()

    # ------------------------------------------------------------
    # Transporte con payload inspeccionable y cierre exigido por finally. Devuelve
    # DTO o propaga IdentityAIError para subtests de fallo seguro.
    # ------------------------------------------------------------
    async def invoke(self, body, *, status=200, headers=None, candidates=()):
        stream = BodyStream(body)
        # ------------------------------------------------------------
        # Solo acepta POST al endpoint previsto, sin query ni credenciales.
        # ------------------------------------------------------------
        def handler(request):
            self.assertEqual(str(request.url), "http://ollama.test/api/chat")
            payload = json.loads(request.content)
            self.assertFalse(payload["stream"])
            self.assertEqual(payload["format"]["properties"]["tvdb_id"]["enum"], [None, *[r.tvdb_id for r in candidates]])
            self.assertEqual(payload["messages"][0]["role"], "system")
            return httpx.Response(status, headers=headers or {"Content-Type": "application/json"}, stream=stream)
        try:
            return await identify_ollama("http://ollama.test", "qwen2.5-coder:7b", "Anime", "", candidates,
                                         transport=httpx.MockTransport(handler))
        finally:
            self.assertTrue(stream.closed)

    # ------------------------------------------------------------
    # Schema limita IDs, pero la validación local sigue siendo la autoridad final.
    # Lista vacía admite solo null; con candidato admite exactamente su ID.
    # ------------------------------------------------------------
    async def test_closed_schema_and_valid_answer(self):
        self.assertIsNone((await self.invoke(self.body())).tvdb_id)
        candidate = IdentityCandidate(tvdb_id=101, title="Anime")
        self.assertEqual((await self.invoke(self.body({"tvdb_id":101,"translated_title":"Anime"}), candidates=[candidate])).tvdb_id, 101)
        with self.assertRaises(IdentityAIError):
            await self.invoke(self.body({"tvdb_id":999,"translated_title":"Anime"}), candidates=[candidate])

    # ------------------------------------------------------------
    # HTTP auth/modelo/rate-limit/transporte/redirect no conserva body remoto en
    # errores; no reintenta ni sigue destinos proporcionados por el servidor.
    # ------------------------------------------------------------
    async def test_status_errors_are_safe(self):
        for status, code in ((401,"auth"),(403,"auth"),(404,"model"),(429,"rate_limited"),(503,"unavailable"),(302,"protocol")):
            with self.subTest(status=status), self.assertRaises(IdentityAIError) as error:
                await self.invoke(b"PRIVATE TOKEN", status=status)
            self.assertEqual(error.exception.code, code)
            self.assertNotIn("PRIVATE", str(error.exception))

    # ------------------------------------------------------------
    # Rechaza envelope incompleto/truncado/duplicado, MIME/encoding hostil y bytes
    # excesivos. Cada recurso se cierra aunque su contenido no se acepte.
    # ------------------------------------------------------------
    async def test_invalid_or_large_envelope(self):
        for body in (b"[]", b"{", self.body(done=False), self.body(done_reason="length"),
                     b'{"done":true,"done":false}', b"x"*65537):
            with self.assertRaises(IdentityAIError):
                await self.invoke(body)
        for headers in ({"Content-Type":"text/html"}, {"Content-Type":"application/json","Content-Encoding":"gzip"}):
            with self.assertRaises(IdentityAIError):
                await self.invoke(self.body(), headers=headers)

    # ------------------------------------------------------------
    # Configuración inválida no alcanza HTTP; timeout/red solo retornan códigos
    # cerrados. El callback no permite loguear la excepción HTTP original.
    # ------------------------------------------------------------
    async def test_configuration_and_transport(self):
        for url, model in (("http://user:secret@host", "model"), ("http://ollama.test", "bad\nmodel")):
            with self.assertRaises(IdentityAIError) as error:
                await identify_ollama(url, model, "Anime", "", [])
            self.assertEqual(error.exception.code, "configuration")
        # ------------------------------------------------------------
        # Simula timeout del proveedor con texto sensible que no debe escapar.
        # ------------------------------------------------------------
        def handler(request):
            raise httpx.ReadTimeout("PRIVATE TOKEN", request=request)
        with self.assertRaises(IdentityAIError) as error:
            await identify_ollama("http://ollama.test", "model", "Anime", "", [], transport=httpx.MockTransport(handler))
        self.assertEqual(error.exception.code, "timeout")
        self.assertNotIn("PRIVATE", str(error.exception))

    # ------------------------------------------------------------
    # Cancelación durante stream HTTP se propaga y cierra respuesta/cliente; no
    # queda inferencia local huérfana ni se registra una respuesta incompleta.
    # ------------------------------------------------------------
    async def test_cancellation_closes_stream(self):
        entered = asyncio.Event()
        class WaitingStream(BodyStream):
            # ------------------------------------------------------------
            # Espera indefinida simulada hasta cancelación; no usa red real.
            # ------------------------------------------------------------
            async def __aiter__(self):
                entered.set()
                await asyncio.Event().wait()
                yield b""
        stream = WaitingStream(b"")
        # ------------------------------------------------------------
        # Entrega respuesta abierta sintética cuyo cierre comprueba el test.
        # ------------------------------------------------------------
        def handler(request):
            return httpx.Response(200, headers={"Content-Type":"application/json"}, stream=stream)
        task = asyncio.create_task(identify_ollama("http://ollama.test", "model", "Anime", "", [],
            transport=httpx.MockTransport(handler)))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)

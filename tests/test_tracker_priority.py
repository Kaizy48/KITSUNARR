"""Prioridad de Sonarr en el acceso al tracker: cola, cesión entre fichas y huecos de búsqueda."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from core.app.indexers import pacing
from core.app.indexers.pacing import BACKGROUND, SONARR, WEBUI, ScrapePacer, paced_get, priority, sonarr_work, wait_turn
from services.metadata.forum_discovery import ForumDiscovery
from services.metadata.search_jobs import SearchBusy, SearchJobs


class TrackerPriorityTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Puerta con reloj virtual instalada como la del event loop del test. `seen`
    # guarda el orden real de las peticiones. Sin red ni esperas reales.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.now, self.seen = 0.0, []
        self.gate = ScrapePacer(clock=lambda: self.now, sleep=self.sleep)
        self.enterContext(patch.object(pacing, '_pacer', self.gate))
        self.enterContext(patch.object(pacing, '_loop', asyncio.get_running_loop()))
        self.client = SimpleNamespace(get=self.remote)

    # ------------------------------------------------------------
    # Avanza el reloj virtual y cede la ejecución, como una pausa real.
    # ------------------------------------------------------------
    async def sleep(self, delay):
        self.now += delay
        await asyncio.sleep(0)

    # ------------------------------------------------------------
    # Tracker simulado: anota la URL y responde 200.
    # ------------------------------------------------------------
    async def remote(self, url, **kwargs):
        self.seen.append(url)
        await asyncio.sleep(0)
        return httpx.Response(200)

    # ------------------------------------------------------------
    # Crea una tarea que pide `url` con la prioridad indicada y la deja en cola.
    # ------------------------------------------------------------
    async def queue(self, url, level):
        with priority(level):
            task = asyncio.create_task(paced_get(self.client, url))
        await asyncio.sleep(0)
        return task

    # ------------------------------------------------------------
    # Con todo en cola sale primero Sonarr, luego el fondo y al final la WebUI; a
    # igual prioridad, por orden de llegada.
    # ------------------------------------------------------------
    async def test_queue_is_served_by_priority(self):
        self.gate.busy = True
        tasks = [await self.queue(url, level) for url, level in (
            ('web1', WEBUI), ('fondo1', BACKGROUND), ('web2', WEBUI),
            ('sonarr1', SONARR), ('fondo2', BACKGROUND), ('sonarr2', SONARR))]
        self.gate._release()
        await asyncio.gather(*tasks)
        self.assertEqual(self.seen, ['sonarr1', 'sonarr2', 'fondo1', 'fondo2', 'web1', 'web2'])
        self.assertEqual((self.gate.pending, self.gate.busy, self.gate.waiting), (0, False, []))

    # ------------------------------------------------------------
    # Una petición de Sonarr que llega durante la pausa adelanta a la que ya tenía
    # el turno; la espera larga de una petición de fondo la promociona.
    # ------------------------------------------------------------
    async def test_sonarr_overtakes_during_the_pause_and_old_requests_are_promoted(self):
        self.gate.next_at, resume = 5.0, asyncio.Event()

        # --------------------------------------------------------
        # Pausa controlada: solo termina cuando el test lo indica.
        # --------------------------------------------------------
        async def sleep(delay):
            await resume.wait()
            self.now += delay
        self.gate.sleep = sleep
        tasks = [await self.queue('fondo', BACKGROUND), await self.queue('sonarr', SONARR)]
        resume.set()
        await asyncio.gather(*tasks)
        self.assertEqual(self.seen, ['sonarr', 'fondo'])

        self.seen.clear()
        self.gate.busy = True
        tasks = [await self.queue('antigua', WEBUI)]
        self.now += pacing.PROMOTE_SECONDS
        tasks.append(await self.queue('sonarr', SONARR))
        self.gate._release()
        await asyncio.gather(*tasks)
        self.assertEqual(self.seen, ['antigua', 'sonarr'])

    # ------------------------------------------------------------
    # Cancelar en cola, o con el turno recién entregado, no bloquea a los demás.
    # ------------------------------------------------------------
    async def test_cancelled_waiters_do_not_keep_the_turn(self):
        self.gate.busy = True
        first, second, third = [await self.queue(url, BACKGROUND) for url in ('a', 'b', 'c')]
        first.cancel()
        self.gate._release()
        second.cancel()
        await asyncio.gather(first, second, third, return_exceptions=True)
        self.assertEqual(self.seen, ['c'])
        self.assertEqual((self.gate.pending, self.gate.busy), (0, False))

    # ------------------------------------------------------------
    # La cola llena rechaza al resto, pero no a Sonarr hasta su propio límite.
    # ------------------------------------------------------------
    async def test_full_queue_still_admits_sonarr(self):
        self.gate.pending = pacing.MAX_PENDING
        with self.assertRaises(httpx.PoolTimeout):
            await paced_get(self.client, 'fondo')
        with priority(SONARR):
            await paced_get(self.client, 'sonarr')
            self.gate.pending = pacing.MAX_PENDING_SONARR
            with self.assertRaises(httpx.PoolTimeout):
                await paced_get(self.client, 'sonarr')
        self.assertEqual(self.seen, ['sonarr'])

    # ------------------------------------------------------------
    # El resto cede hasta que acaba el último trabajo de Sonarr, aunque falle;
    # Sonarr nunca se espera a sí mismo y un límite devuelve False.
    # ------------------------------------------------------------
    async def test_others_yield_until_sonarr_finishes(self):
        self.assertTrue(await wait_turn())
        with self.assertRaises(ValueError):
            with sonarr_work():
                self.assertTrue(await wait_turn())
                with priority(WEBUI):
                    self.assertFalse(await wait_turn(0))
                    waiter = asyncio.create_task(wait_turn())
                with sonarr_work():
                    pass
                await asyncio.sleep(0)
                self.assertFalse(waiter.done())
                raise ValueError
        self.assertTrue(await waiter)
        self.assertEqual(pacing._priority.get(), BACKGROUND)

    # ------------------------------------------------------------
    # El tiempo cedido por la exploración de fansubs no consume su plazo.
    # ------------------------------------------------------------
    async def test_yielding_extends_the_exploration_deadline(self):
        discovery = ForumDiscovery.__new__(ForumDiscovery)
        with sonarr_work():
            with priority(BACKGROUND):
                # ----------------------------------------------------
                # Plazo muy corto: solo se cumple si el tiempo cedido se descuenta.
                # ----------------------------------------------------
                async def explore():
                    async with asyncio.timeout(.05) as limit:
                        await discovery._yield_tracker(limit)
                        self.assertGreater(limit.when(), asyncio.get_running_loop().time())
                task = asyncio.create_task(explore())
            await asyncio.sleep(.1)
            self.assertFalse(task.done())
        await task


    # ------------------------------------------------------------
    # Durante una búsqueda larga de Sonarr la exploración conserva todas las fichas
    # avisadas, no se marca activa (se puede borrar) y las recorre al terminar.
    # ------------------------------------------------------------
    async def test_exploration_keeps_its_queue_while_sonarr_works(self):
        discovery = ForumDiscovery(None, changed=lambda: None, paused=lambda: False, indexer=SimpleNamespace())
        discovery.explore = AsyncMock()
        self.addAsyncCleanup(discovery.close)
        guids = [f'UNF-{number}' for number in range(100)]
        with sonarr_work():
            with priority(BACKGROUND):
                discovery.start()
            for guid in guids:
                discovery.submit(guid)
            await asyncio.sleep(0)
            with discovery.deletion_slot():
                discovery.explore.assert_not_awaited()
        await asyncio.wait_for(discovery.queue.join(), 5)
        self.assertEqual([call.args[0] for call in discovery.explore.await_args_list], guids)


class InteractiveSlotTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Con los huecos de la WebUI ocupados, una búsqueda de Sonarr empieza al
    # momento; y la WebUI no puede llenar toda la capacidad.
    # ------------------------------------------------------------
    async def test_webui_searches_do_not_take_sonarr_slots(self):
        jobs, release = SearchJobs(capacity=4, concurrency=1), asyncio.Event()
        self.addAsyncCleanup(jobs.close)

        # --------------------------------------------------------
        # Productor de la WebUI que no termina hasta que el test lo libera.
        # --------------------------------------------------------
        async def slow(emit, deadline):
            await release.wait()
            return False, False
        deadline = asyncio.get_running_loop().time() + 5
        web = [asyncio.create_task(jobs.collect(key, slow, deadline, interactive=True)) for key in (b'1', b'2')]
        await asyncio.sleep(0)
        with self.assertRaises(SearchBusy):
            await jobs.collect(b'3', slow, deadline, interactive=True)
        result = await jobs.collect(b's', AsyncMock(return_value=(False, False)), deadline)
        self.assertFalse(result.partial)
        release.set()
        await asyncio.gather(*web)


if __name__ == '__main__':
    unittest.main()

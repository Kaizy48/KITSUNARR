"""Runner compartido por worker, acciones manuales y laboratorio."""

import asyncio
from core.app.logger import logger

from services.arr.sonarr_client import SonarrError
from services.ai.identity import IdentityAIError
from services.metadata.catalog import CatalogError, database_call
from services.metadata import identity_store as store
from services.metadata.identity import (IdentityAnswer, CandidateSet, parse_answer, identity_title,
                                        progressive_identity, numbered_identity_conflict,
                                        candidate_from_sonarr, compatible_series_title)
from services.metadata import normalization_store as normalization
from services.ai.runtime import load_config
from services.metadata.trace import log_torrent_state
from services.metadata.metadata_wait import MetadataProgress


class IdentityRunner:
    # ------------------------------------------------------------
    # Recibe catálogo compartido y callback IA opcional (async(snapshot,set)).
    # Un slot por runner serializa el lote completo; sin colas/tasks huérfanas ni
    # I/O al construir. La composición deberá compartir UNA instancia por proceso.
    # IA configurada usa IdentityAI compartido; callback opcional permite pruebas.
    # Normalización offline no depende de que haya candidatos o configuración.
    # ------------------------------------------------------------
    def __init__(self, catalog, *, infer=None, ai=None):
        self.catalog = catalog
        self.engine = catalog.engine
        self.infer = infer
        self.ai = ai
        self._lock = asyncio.Lock()
        self.import_review_guids = set()
        self.progress = MetadataProgress()
        self.forum_jobs = None

    # ------------------------------------------------------------
    # Procesa un lote finito. None selecciona hasta 50 elegibles; [] no hace nada;
    # selección explícita (máximo 500 GUIDs) solo procesa esos GUIDs tras reset
    # explícito de revisión, conservando manuales. Concurrencia devuelve busy.
    # Captura por ficha errores esperados y continúa, sin consumir cola global.
    # Cancelación se propaga y libera slot; DB iniciada se drena por database_call.
    # Normaliza antes de identificar; identify=False permite trabajo offline.
    # Emite estado confirmado por GUID tras cada ficha, sin prompts/secretos.
    # should_stop aplica pausa/cierre entre fichas, sin abandonar una transacción.
    # Un reproceso solicitado mantiene la decisión publicada hasta confirmarla.
    # Selección automática se revisa entre fichas: alterna prioridad HTTP con
    # cola ordinaria para evitar inanición, sin reset ni política IA manual.
    # Señala progreso tras commit incluso en fallos/cancelación.
    # force_ai obliga inferencia incluso con match exacto; falta de IA/overflow
    # produce fallo. El worker excluye fichas reservadas por importación supervisada.
    # ------------------------------------------------------------
    async def process(self, specific_guids=None, *, identify=True, should_stop=None, force_ai=False):
        explicit = specific_guids is not None
        if explicit:
            if (not isinstance(specific_guids, (list, tuple)) or len(specific_guids) > 500
                    or any(not isinstance(guid, str) or not 1 <= len(guid) <= 300 for guid in specific_guids)):
                raise ValueError("Selección de fichas inválida.")
            selection = list(dict.fromkeys(specific_guids))
            if not selection:
                return {"processed": 0, "skipped": 0, "failed": 0}
        if self._lock.locked():
            raise CatalogError("busy")
        async with self._lock:
            counts = {"processed": 0, "skipped": 0, "failed": 0}
            seen = set()
            for position in range(len(selection) if explicit else 50):
                if explicit:
                    guid = selection[position]
                else:
                    preferred = self.progress.preferred() if position % 2 == 0 else ()
                    excluded = seen | self.import_review_guids
                    options = await database_call(normalization.pending_normalizations, self.engine,
                                                  preferred=preferred, exclude=excluded)
                    if identify:
                        options += await database_call(store.pending_identities, self.engine,
                                                       preferred=preferred, exclude=excluded)
                    options = list(dict.fromkeys(options))
                    if not options:
                        break
                    preferred_set = set(preferred)
                    guid = next((value for value in options if value in preferred_set), options[0])
                    seen.add(guid)
                if not explicit and guid in self.import_review_guids:
                    continue
                if should_stop is not None and should_stop():
                    break
                if explicit:
                    await database_call(store.reset_identity, self.engine, guid, keep_published=identify)
                try:
                    outcome = await self._one(guid, identify=identify, manual=explicit, force_ai=force_ai)
                    from services.metadata.forum_resolution import apply_forum, related_guids
                    related = await database_call(related_guids, self.engine, guid)
                    for neighbor in dict.fromkeys((guid, *related)):
                        await database_call(apply_forum, self.engine, neighbor, anchor_guid=guid)
                    if self.forum_jobs is not None:
                        self.forum_jobs.submit(guid)
                finally:
                    self.progress.notify()
                await database_call(log_torrent_state, self.engine, guid)
                counts[outcome] += 1
            return counts

    # ------------------------------------------------------------
    # Normaliza offline → snapshot cerrado → candidatos Sonarr → IA → commit.
    # Revalida DTO IA aun con callback inyectado y jamás lo usa ante overflow.
    # Una salida inventada no escribe identidad; fallos temporales tienen backoff
    # finito. Error de configuración anterior al snapshot se propaga sin afirmar
    # ausencia: la composición espera cambio de configuración. Una ficha manual
    # puede normalizarse sin reidentificarse; terminales no se consultan otra vez.
    # Fallos registran solo código cerrado y política, nunca cuerpos ni secretos.
    # Un snapshot invalidado se omite, sin registrar un fallo de transporte falso.
    # Una equivalencia local del foro validada evita descubrimiento/IA repetidos;
    # force_ai del laboratorio conserva su inferencia explícita.
    # ------------------------------------------------------------
    async def _one(self, guid, *, identify=True, manual=False, force_ai=False):
        if identify and not force_ai:
            from services.metadata.forum_resolution import apply_forum
            if await database_call(apply_forum, self.engine, guid):
                return 'processed'
        normal = await database_call(normalization.prepare_normalization, self.engine, guid)
        if normal is None:
            return "skipped"
        normalized = False
        if not normal.manual and (normal.status == "pending" or (manual and (not identify or normal.status != "ready"))):
            try:
                normalized = await database_call(normalization.commit_normalization, self.engine, normal)
            except ValueError:
                await database_call(normalization.block_normalization, self.engine, normal)
        if not identify or not await database_call(store.identity_is_pending, self.engine, guid, include_ready=manual):
            return "processed" if normalized else "skipped"
        snapshot = await database_call(store.prepare_identity, self.engine, guid)
        if snapshot is None or snapshot.manual:
            return "skipped"
        try:
            async with asyncio.timeout(960):
                config = await database_call(load_config, self.engine, manual=manual) if self.ai is not None else None
                if force_ai and config is None and self.infer is None:
                    raise IdentityAIError('configuration')
                found, _, translated_title, staged = await self._resolve(snapshot, config, preview=force_ai)
                if force_ai and found.overflow:
                    raise CatalogError('limit')
                if found.connection != snapshot.connection:
                    return "skipped"
                if staged is None:
                    changed = await database_call(store.commit_identity, self.engine, snapshot,
                        translated_title=translated_title)
                else:
                    changed = await self.catalog.commit_staged(staged, store.commit_identity, snapshot,
                        translated_title=translated_title)
                return "processed" if changed else "skipped"
        except (SonarrError, IdentityAIError, CatalogError, ValueError, TimeoutError) as error:
            code = getattr(error, "code", None)
            if code == 'changed':
                logger.info('Identificación omitida: cambió la evidencia durante el proceso | guid=%s',
                    guid, extra={'category': 'METADATA'})
                return 'skipped'
            configuration = isinstance(error, ValueError) or code in (
                "configuration", "auth", "model", "unsupported", "protocol", "limit",
                "sonarr_url_missing", "sonarr_key_missing", "sonarr_endpoint")
            await database_call(store.fail_identity, self.engine, snapshot, configuration=configuration,
                                retry_after=getattr(error, "retry_after", None), keep_published=manual)
            logger.warning("Identificación no confirmada | guid=%s | motivo=%s | %s.", guid, code or "invalid_or_timeout",
                "requiere revisión/configuración" if configuration else "reintento limitado por backoff",
                extra={"category": "AI" if isinstance(error, IdentityAIError) else "WORKER"})
            return "failed"

    # ------------------------------------------------------------
    # Biblioteca Sonarr + recomendaciones aditivas, sin lookup ni maestros previos.
    # Limpia títulos y fansub para descubrir y comparar sin confundir sus números.
    # Reúne todos los recomendados elegibles y 5 extras, compara globalmente todos
    # los prefijos/IDs con traza por GUID, penalizando recortes respecto al completo.
    # IA habilitada elige siempre, recibe variantes en un solo prompt; null no se
    # sustituye por el comparador. Sin IA usa >=80% sin empates/prefijos genéricos.
    # Hasta 5+recomendados selecciones (una por ID), repite tras descarte del elegido;
    # falta de elección termina inmediatamente. Red/auth conserva hipótesis.
    # Preview no persiste maestro/pool. Los datos de la elección se devuelven
    # preparados y el escritor del vínculo decide si puede materializarlos.
    # Las cifras del título oficial y el año explícito se revalidan con el DTO
    # preparado. Contradicción base/secuela rechaza también elecciones IA. Registra
    # por GUID selección, causa y agotamiento; intentos no equivalen al backoff HTTP.
    # Al descartar un ID se retira también su traducción, para no publicarla por error.
    # Si otra búsqueda renueva revisión entre escrituras/lecturas, aborta con changed.
    # Número final positivo solo se relaja con match exacto y temporada Sonarr
    # existente; no infiere parsed_season. Candidatos completos de referencia
    # evitan sustituir una secuela exacta por su base tras descartarla.
    # Sin elección determinista, un subtítulo bajo un padre exacto puede
    # contrastarse contra S00 de Sonarr, por título o por año y duración del hilo. Solo
    # una coincidencia de padre acredita;
    # no añade temporadas ni mezcla una serie con otra que solo añade una cifra
    # pegada al título (`Título0` frente a `Título`).
    # Si el título no encaja con nadie (no por empate), un nombre alternativo puede
    # acreditar identidad con coincidencia EXACTA (_identity_from_name): primero el
    # «Título original» del hilo del foro y después el nombre común de los vídeos.
    # ------------------------------------------------------------
    async def _resolve(self, snapshot, config, *, preview=False):
        logger.debug('Identificación iniciada | guid=%s | vista_previa=%s', snapshot.guid, preview, extra={'category': 'METADATA'})
        from services.metadata.query_identity import seeded_candidates, save_hypotheses
        title = identity_title(snapshot.title, getattr(snapshot, 'fansub', None))
        persistent = hasattr(snapshot, 'revision')
        seeded = await database_call(seeded_candidates, self.engine, snapshot) if persistent else None
        rejected = await database_call(seeded_candidates, self.engine, snapshot, rejected=True) if persistent else None
        recommended_ids = tuple(item.tvdb_id for item in seeded.candidates if item.query_recommended) if seeded else ()
        excluded_ids = tuple(item.tvdb_id for item in rejected.candidates) if rejected else ()
        discovered = await self.catalog.discover_candidates(title, progressive=True, guid=snapshot.guid,
            recommended_ids=recommended_ids, excluded_ids=excluded_ids)
        if discovered.overflow or len(discovered.candidates) > 100:
            raise CatalogError('limit')
        found = discovered
        reference_candidates = (*found.candidates, *self.catalog.library_candidates(excluded_ids, found.connection))
        if persistent:
            if found.connection != snapshot.connection or not await database_call(save_hypotheses, self.engine, snapshot, found,
                    replace_additional=True):
                raise CatalogError('changed')
            if await database_call(seeded_candidates, self.engine, snapshot) is None:
                raise CatalogError('changed')
        translated = None
        maximum = len(found.candidates)
        for attempt in range(maximum):
            logger.debug('Hipótesis Sonarr | guid=%s | intento=%s/%s | tvdb=%s', snapshot.guid, attempt + 1, maximum,
                ','.join(str(row.tvdb_id) for row in found.candidates) or 'ninguno', extra={'category': 'SONARR'})
            if not found.candidates:
                logger.warning('Identificación terminada: sin candidatos elegibles | guid=%s | selecciones=%s/%s',
                    snapshot.guid, attempt, maximum, extra={'category': 'METADATA'})
                return found, None, translated, None
            comparison = progressive_identity(title, found.candidates, reference_candidates=reference_candidates)
            variant_count = len(comparison.steps)
            for iteration, step in enumerate(comparison.steps, 1):
                logger.debug('Comparación de identidad | guid=%s | intento=%s/%s | evaluacion=%s/%s | titulo=%s | tvdb=%s | puntuacion=%.1f%% | decision=%s',
                    snapshot.guid, attempt + 1, maximum, iteration, variant_count, step.title,
                    step.candidate_id or 'ninguno', step.score * 100, step.reason, extra={'category': 'METADATA'})
            if self.infer is not None or config is not None:
                logger.info('Procesando ficha con IA | guid=%s | intento=%s', snapshot.guid, attempt + 1, extra={'category': 'AI'})
                answer = (await self.infer(snapshot, found) if self.infer is not None else
                          await self.ai.infer(config, snapshot.title, snapshot.description[:6000], found.candidates))
                if not isinstance(answer, IdentityAnswer):
                    raise ValueError("Respuesta IA inválida.")
                answer = parse_answer(answer.model_dump_json(), found.candidates)
                selected = answer.tvdb_id
                translated = answer.translated_title
                logger.info('Respuesta IA validada | guid=%s | tvdb_propuesto=%s | nombre_limpio=%s',
                    snapshot.guid, answer.tvdb_id or 'ninguno', bool(translated), extra={'category': 'AI'})
            else:
                selected = comparison.tvdb_id
                if selected is None:
                    from services.metadata.specials import special_subtitle
                    specials = []
                    for parent in found.candidates:
                        if special_subtitle(title, [parent.title, *parent.aliases]) is None:
                            continue
                        evidence = await self.catalog.prepare_series(parent.tvdb_id, expected_connection=found.connection,
                            special_title=title, special_work=getattr(snapshot, 'single_work', None))
                        if evidence is not None and compatible_series_title(title, candidate_from_sonarr(evidence.item)):
                            specials.append((parent.tvdb_id, evidence))
                    if len(specials) == 1:
                        selected, confirmed = specials[0]
                        logger.info('Especial confirmado por episodio S00 de Sonarr | guid=%s | tvdb=%s',
                            snapshot.guid, selected, extra={'category': 'METADATA'})
                        return found, selected, translated, confirmed
                    if attempt == 0 and comparison.steps and comparison.steps[-1].reason == 'sin_eleccion_global':
                        for origin, name in (('foro', getattr(snapshot, 'forum_title', None)),
                                             ('archivos', self._files_title(snapshot))):
                            by_name = await self._identity_from_name(snapshot, title, found, excluded_ids, name, origin)
                            if by_name is not None:
                                return found, by_name[0], translated, by_name[1]
            if selected is None:
                logger.info('Identificación terminada: sin elección suficiente; repetir la misma evidencia no ayuda | guid=%s | intento=%s/%s',
                    snapshot.guid, attempt + 1, maximum, extra={'category': 'METADATA'})
                return found, None, translated, None
            candidate = next(item for item in found.candidates if item.tvdb_id == selected)
            required_season = comparison.required_season if comparison.tvdb_id == selected else None
            conflict = numbered_identity_conflict(title, candidate) and required_season is None
            logger.info('Candidato elegido | guid=%s | tvdb=%s | recomendado=%s | intento=%s/%s',
                snapshot.guid, selected, candidate.query_recommended, attempt + 1, maximum, extra={'category': 'METADATA'})
            if required_season is not None:
                logger.info('Contraste de sufijo numérico | guid=%s | tvdb=%s | temporada_requerida=%s',
                    snapshot.guid, selected, required_season, extra={'category': 'SONARR'})
            confirmed = None if conflict else await self.catalog.prepare_series(selected, expected_connection=found.connection,
                **({'required_season': required_season} if required_season is not None else {}))
            if confirmed is not None:
                conflict = not compatible_series_title(title, candidate_from_sonarr(confirmed.item))
                if not conflict:
                    logger.info('Identidad y episodios confirmados | guid=%s | tvdb=%s', snapshot.guid, selected, extra={'category': 'METADATA'})
                    return found, selected, translated, confirmed
            logger.warning('Candidato descartado | guid=%s | tvdb=%s | intento=%s/%s | motivo=%s',
                snapshot.guid, selected, attempt + 1, maximum,
                'número o año incompatible con el título de la ficha' if conflict else
                'serie, episodios o temporada requerida ausentes en biblioteca Sonarr',
                extra={'category': 'SONARR'})
            if persistent and not await database_call(save_hypotheses, self.engine, snapshot, found, selected):
                raise CatalogError('changed')
            translated = None
            found = CandidateSet(tuple(item for item in found.candidates if item.tvdb_id != selected),
                (), None, False, found.connection)
        logger.warning('Identificación terminada: candidatos agotados | guid=%s | selecciones=%s | restantes=%s',
            snapshot.guid, maximum, len(found.candidates), extra={'category': 'METADATA'})
        return found, None, translated, None

    # ------------------------------------------------------------
    # Indica qué serie de la biblioteca de Sonarr corresponde a una ficha que aún no
    # está guardada, con las mismas reglas que el worker y sin IA. Recibe un objeto
    # con guid, title, fansub, description, files_json, forum_title y single_work; devuelve el id
    # TVDB o None. No escribe nada. Espera el slot del runner, porque el catálogo no
    # admite operaciones simultáneas. Errores de Sonarr/catálogo se propagan.
    # Depende de _resolve. La usa RecentUploads.match.
    # ------------------------------------------------------------
    async def recognize(self, snapshot):
        async with self._lock:
            async with asyncio.timeout(180):
                _, _, _, staged = await self._resolve(snapshot, None)
        return staged.item.series.tvdb_id if staged is not None else None

    # ------------------------------------------------------------
    # Nombre común de los vídeos de la ficha (file_identity_title) o None si no
    # hay lista de archivos legible. Sin I/O. La usa _resolve para pasarlo a
    # _identity_from_name como evidencia de origen «archivos».
    # ------------------------------------------------------------
    def _files_title(self, snapshot):
        from services.metadata.identity import file_identity_title
        raw = getattr(snapshot, 'files_json', None)
        if not raw or len(raw) > 2 * 1024 * 1024:
            return None
        from core.app.catalog_format import strict_loads, CatalogFormatError
        try:
            files = strict_loads(raw.encode('utf-8'))
        except (CatalogFormatError, UnicodeError):
            return None
        return file_identity_title(files)

    # ------------------------------------------------------------
    # Evidencia secundaria sin IA: un nombre alternativo de la obra (el «Título
    # original» del foro o el nombre común de los vídeos) contra la biblioteca
    # Sonarr. Retira antes sufijos de temporada/técnicos (identity_title). Exige
    # coincidencia exacta con nombre/alias de UN solo ID no rechazado, cifras
    # compatibles con el título de la ficha y con ese nombre, sin marcador de
    # película/OVA en la ficha ni conflicto base/secuela. Confirma con
    # prepare_series como el camino principal. Devuelve (tvdb, staged) o None;
    # no persiste nada. Caso típico: ficha titulada en español.
    # Usa: identity.identity_title, title_key, rank_variants,
    # catalog.discover_candidates y catalog.prepare_series. La usa: _resolve
    # (rama sin IA tras `sin_eleccion_global`).
    # ------------------------------------------------------------
    async def _identity_from_name(self, snapshot, title, found, excluded_ids, name, origin):
        from services.metadata.identity import title_key, rank_variants
        alternate = identity_title(name) if name else None
        if alternate is None or title_key(alternate) == title_key(title):
            return None
        if set(title_key(title).split()) & {'movie', 'film', 'pelicula', 'ova', 'oad', 'special', 'especial'}:
            return None
        discovered = await self.catalog.discover_candidates(alternate, guid=snapshot.guid, excluded_ids=excluded_ids)
        if discovered.connection != found.connection:
            raise CatalogError('changed')
        ranked, _ = await database_call(rank_variants, alternate, discovered.candidates, progressive=False)
        exact = [row for row in ranked if row.score >= 1 and row.coverage >= 1]
        if len(exact) != 1:
            logger.info('Nombre alternativo sin coincidencia exacta única | guid=%s | origen=%s | titulo=%s | exactas=%s',
                snapshot.guid, origin, alternate, len(exact), extra={'category': 'METADATA'})
            return None
        candidate = exact[0].candidate
        if (not compatible_series_title(title, candidate) or numbered_identity_conflict(title, candidate)
                or numbered_identity_conflict(alternate, candidate)):
            return None
        confirmed = await self.catalog.prepare_series(candidate.tvdb_id, expected_connection=found.connection)
        if confirmed is None or not compatible_series_title(title, candidate_from_sonarr(confirmed.item)):
            return None
        logger.info('Identidad por nombre alternativo | guid=%s | origen=%s | titulo=%s | tvdb=%s',
            snapshot.guid, origin, alternate, candidate.tvdb_id, extra={'category': 'METADATA'})
        return candidate.tvdb_id, confirmed

    # ------------------------------------------------------------
    # Laboratorio usa mismo staging/prompt/proyección y slot; no modifica torrent,
    # candidatos ni propiedad. Contrasta un catálogo temporal y puede consumir cuota.
    # Sin configuración Sonarr permite solo limpieza con candidatos vacíos;
    # transporte/autenticación fallidos no se convierten en ausencia de candidatos.
    # Errores tipados se propagan a ruta; cancelación libera slot y clientes.
    # config=None permite checker determinista sin IA ni consumo de cuota; en
    # ese modo configuración Sonarr ausente es error, no limpieza por proveedor.
    # ------------------------------------------------------------
    async def preview(self, guid, config):
        if self._lock.locked():
            raise CatalogError("busy")
        async with self._lock:
            snapshot = await database_call(normalization.prepare_normalization, self.engine, guid)
            if snapshot is None:
                raise CatalogError("missing")
            async with asyncio.timeout(960):
                try:
                    found, selected, translated, staged = await self._resolve(snapshot, config, preview=True)
                except SonarrError as error:
                    if config is None or error.code not in ("configuration", "sonarr_url_missing", "sonarr_key_missing"):
                        raise
                    found = CandidateSet((), (), None, False, b"")
                    answer = await self.ai.infer(config, snapshot.title, snapshot.description[:6000], ())
                    selected, translated, staged = None, answer.translated_title, None
                decision, review = await database_call(store.preview_decision, self.engine,
                    snapshot.title, snapshot.description, None, translated, staged=staged, guid=guid)
                return {"success": True, "result": {"tvdb_id": selected, "translated_title": translated or decision.normalized_title},
                    "preview": {"guid": guid, "ai_translated_title": decision.normalized_title,
                        "parsed_season": decision.parsed_season, "normalization_status": "blocked" if review else "ready",
                        "tvdb_status": "Listo" if selected else "No Encontrado",
                        "tvdb_resolution": {"accepted_tvdb_id": selected, "suggested_tvdb_id": selected,
                            "candidate_ids": [row.tvdb_id for row in found.candidates],
                            "rejection_reason": "Revisión necesaria" if found.overflow or review else None}}}

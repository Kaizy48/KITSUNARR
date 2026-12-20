/*
 * BLOQUE ESTADO DE LA FICHA DEL TORRENT
 */

const TORRENT_POSTER_FALLBACK = '/static/img/Kitsunarr-logo-512x512.png';
const TORRENT_IMAGE_HOSTS = new Set([
    'torrent.unionfansub.com',
    'foro.unionfansub.com',
    'galeria.unionfansub.com',
]);
let detailScreenshots = [];
let currentScreenshotIndex = 0;

/*
 * Objetivo: escribir texto remoto o local en un nodo solo si existe. Recibe el
 * id y cualquier valor, devuelve el nodo o null y solo cambia textContent; no
 * interpreta HTML ni lanza por elementos ausentes. Depende del DOM de la ficha.
 */
function setDetailText(id, value) {
    const element = document.getElementById(id);
    if (!element) return null;
    element.textContent = value === null || value === undefined || value === '' ? '—' : String(value);
    return element;
}

/*
 * Objetivo: convertir un campo JSON opcional en array sin romper la ficha.
 * Recibe texto o array y devuelve un array nuevo/reutilizable; no hace I/O ni
 * muta la entrada y absorbe JSON inválido devolviendo vacío. Depende de JSON.
 */
function parseDetailJsonArray(rawValue) {
    if (Array.isArray(rawValue)) return rawValue;
    if (!rawValue || typeof rawValue !== 'string') return [];
    try {
        const parsed = JSON.parse(rawValue);
        return Array.isArray(parsed) ? parsed : [];
    } catch (error) {
        return [];
    }
}

/*
 * Objetivo: convertir un campo JSON opcional en objeto plano seguro para leer.
 * Recibe texto u objeto y devuelve el mapping o uno vacío; no hace I/O ni muta
 * la entrada y absorbe JSON inválido/listas. Depende de JSON.
 */
function parseDetailJsonObject(rawValue) {
    if (rawValue && typeof rawValue === 'object' && !Array.isArray(rawValue)) return rawValue;
    if (!rawValue || typeof rawValue !== 'string') return {};
    try {
        const parsed = JSON.parse(rawValue);
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
    } catch (error) {
        return {};
    }
}

/*
 * Objetivo: validar una URL externa antes de asignarla a un enlace visible.
 * Recibe URL y hosts exactos, devuelve URL HTTPS canónica o null; no hace red ni
 * cambia el DOM y captura URLs malformadas. Depende de URL y Set.
 */
function getSafeExternalUrl(rawUrl, allowedHosts) {
    if (!rawUrl || typeof rawUrl !== 'string') return null;
    try {
        const parsed = new URL(rawUrl);
        if (parsed.protocol !== 'https:' || !allowedHosts.has(parsed.hostname.toLowerCase())) return null;
        if (parsed.username || parsed.password || parsed.port) return null;
        return parsed.href;
    } catch (error) {
        return null;
    }
}

/*
 * Objetivo: validar artwork permitido y construir su ruta por el proxy autenticado.
 * Recibe URL remota y devuelve endpoint local o el logo fallback; no hace fetch ni
 * muta el DOM. Acepta hosts Union exactos y dominios TheTVDB, mientras el backend
 * repite y refuerza la validación. Depende de URL, encodeURIComponent y constantes.
 */
function buildDetailImageProxyUrl(rawUrl) {
    if (!rawUrl || typeof rawUrl !== 'string') return TORRENT_POSTER_FALLBACK;
    try {
        const parsed = new URL(rawUrl);
        const hostname = parsed.hostname.toLowerCase();
        const isTvdb = hostname === 'thetvdb.com' || hostname.endsWith('.thetvdb.com');
        if (parsed.protocol !== 'https:' || (!TORRENT_IMAGE_HOSTS.has(hostname) && !isTvdb)) {
            return TORRENT_POSTER_FALLBACK;
        }
        return `/api/ui/poster?url=${encodeURIComponent(parsed.href)}`;
    } catch (error) {
        return TORRENT_POSTER_FALLBACK;
    }
}

/*
 * Objetivo: degradar una portada TVDB fallida a la del tracker y finalmente al
 * asset local. Recibe el evento error, no devuelve datos y consume como máximo un
 * fallback guardado en dataset; no hace fetch manual ni repite el logo si falla.
 * Depende del DOM Image y TORRENT_POSTER_FALLBACK.
 */
function handleDetailPosterError(event) {
    const image = event.currentTarget;
    const nextFallback = image.dataset.fallbackUrl || '';
    delete image.dataset.fallbackUrl;
    if (nextFallback) {
        image.src = nextFallback;
        return;
    }
    image.removeEventListener('error', handleDetailPosterError);
    if (image.getAttribute('src') !== TORRENT_POSTER_FALLBACK) {
        image.src = TORRENT_POSTER_FALLBACK;
    }
}

/*
 * Objetivo: interpretar fechas SQLite/API como UTC y mostrarlas en español.
 * Recibe datetime ISO y devuelve fecha legible o "—"; no hace I/O ni muta datos,
 * y entradas ausentes/inválidas quedan como desconocidas. Depende de Date/Intl.
 */
function formatDetailDate(rawValue) {
    if (!rawValue) return '—';
    let normalized = String(rawValue).trim();
    if (!normalized) return '—';
    if (!/(?:z|[+-]\d{2}:?\d{2})$/i.test(normalized)) normalized += 'Z';
    const date = new Date(normalized);
    if (Number.isNaN(date.getTime())) return '—';
    return new Intl.DateTimeFormat('es-ES', {
        dateStyle: 'medium',
        timeStyle: 'short',
    }).format(date);
}

/*
 * Objetivo: resumir cuánto tiempo ha pasado desde el último raspado. Recibe ISO
 * y devuelve etiqueta breve; no modifica estado ni hace I/O. Fechas inválidas o
 * futuras usan un texto neutro. Depende de Date y formatDetailDate.
 */
function formatScrapeFreshness(rawValue) {
    if (!rawValue) return 'Sin fecha de raspado';
    let normalized = String(rawValue).trim();
    if (!/(?:z|[+-]\d{2}:?\d{2})$/i.test(normalized)) normalized += 'Z';
    const date = new Date(normalized);
    if (Number.isNaN(date.getTime())) return 'Raspado sin fecha válida';
    const elapsedMs = Date.now() - date.getTime();
    if (elapsedMs < 0) return `Raspado: ${formatDetailDate(rawValue)}`;
    const elapsedMinutes = Math.floor(elapsedMs / 60000);
    if (elapsedMinutes < 1) return 'Raspado hace menos de un minuto';
    if (elapsedMinutes < 60) return `Raspado hace ${elapsedMinutes} min`;
    const elapsedHours = Math.floor(elapsedMinutes / 60);
    if (elapsedHours < 24) return `Raspado hace ${elapsedHours} h`;
    const elapsedDays = Math.floor(elapsedHours / 24);
    return `Raspado hace ${elapsedDays} d`;
}

/*
 * Objetivo: mostrar contadores enteros conservando null como dato no observado.
 * Recibe cualquier valor y devuelve número localizado o "—"; no tiene efectos y
 * valores no finitos quedan desconocidos. Depende de Number/Intl.
 */
function formatDetailInteger(rawValue) {
    if (rawValue === null || rawValue === undefined || rawValue === '') return '—';
    const value = Number(rawValue);
    if (!Number.isFinite(value)) return '—';
    return Math.trunc(value).toLocaleString('es-ES');
}

/*
 * Usa canónico acreditado/temporada de la proyección compartida; sin identidad
 * conserva fallback IA listo o tracker limpio. Solo presentación, sin red/SQL ni
 * modificación de título manual, snapshot o metainfo; depende de getCleanTorrentTitle.
 */
function getBestDetailTitle(torrent) {
    if (torrent.metadata_source === 'sonarr' && torrent.tvdb_status === 'Listo'
            && torrent.tvdb_id && torrent.canonical_title) return getCleanTorrentTitle(torrent);
    const hasReadyAiTitle = ['Listo', 'Manual'].includes(torrent.ai_status) && torrent.ai_translated_title;
    return (hasReadyAiTitle && torrent.ai_translated_title)
        || getCleanTorrentTitle(torrent)
        || 'Sin título disponible';
}

/*
 * Objetivo: reunir nombres, estreno y estado públicos de la serie TVDB vinculada.
 * Recibe la ficha y devuelve un resumen sin markup; no muta datos ni DOM y evita
 * repetir el nombre original si coincide con el español. Depende solo de strings.
 */
function formatDetailTvdbSummary(torrent) {
    const parts = [];
    const spanishName = String(torrent.tvdb_series_name_es || '').trim();
    const originalName = String(torrent.tvdb_series_name_original || '').trim();
    if (spanishName) parts.push(spanishName);
    if (originalName && originalName.toLocaleLowerCase('es-ES') !== spanishName.toLocaleLowerCase('es-ES')) {
        parts.push(originalName);
    }
    if (torrent.tvdb_first_aired) parts.push(`Estreno: ${torrent.tvdb_first_aired}`);
    if (torrent.tvdb_series_status) parts.push(String(torrent.tvdb_series_status));
    return parts.join(' · ');
}

/*
 * Objetivo: convertir la temporada nullable en la notación usada por Sonarr.
 * Recibe número/null, el rango cubierto opcional [inicio, fin] y si es audio externo;
 * * devuelve Sxx, SxxEaa-Ebb, S00Exx, Especiales o Desconocida, con «informativa»
 * para el audio externo (Torznab no lo publica). Sin efectos.
 * Depende de normalizeSeasonNumber y padStart. La usa: renderTorrentDetail.
 */
function formatDetailSeason(rawSeason, covered, audioOnly) {
    const season = normalizeSeasonNumber(rawSeason);
    if (season < 0) return 'Desconocida';
    const pad = value => String(value).padStart(2, '0');
    const range = Array.isArray(covered) && covered.length === 2 && Number.isInteger(covered[0])
        && Number.isInteger(covered[1]) && covered[0] <= covered[1]
        ? (covered[0] === covered[1] ? `E${pad(covered[0])}` : `E${pad(covered[0])}-E${pad(covered[1])}`) : '';
    let label = season === 0 ? (range ? `S00${range} · Especial` : 'S00 · Especial sin episodio') : `S${pad(season)}${range}`;
    if (audioOnly) label += ' · informativa';
    return label;
}

/*
 * Objetivo: describir el freeleech respetando el triestado no observado/inactivo.
 * Recibe la ficha y devuelve texto; no toca el DOM ni hace I/O. Depende del
 * contrato tracker_freeleech/is_freeleech/freeleech_until y formatDetailDate.
 */
function formatDetailFreeleech(torrent) {
    if (torrent.tracker_freeleech === null || torrent.tracker_freeleech === undefined) {
        return 'No observado';
    }
    if (!torrent.is_freeleech) return 'Inactivo';
    return torrent.freeleech_until
        ? `Activo hasta ${formatDetailDate(torrent.freeleech_until)}`
        : 'Activo';
}

/*
 * BLOQUE CARGA Y RENDER PRINCIPAL
 */

/*
 * Objetivo: solicitar el DTO seguro de la ficha y pintar todos sus paneles.
 * No recibe parámetros ni devuelve valor útil; hace fetch autenticado, actualiza
 * window.currentTorrent y puede iniciar polling qB. Errores HTTP/JSON/red se
 * muestran como toast sin dejar promesas sin capturar. En vista previa pide la ficha a
 * las últimas subidas y, si ya está en la biblioteca, abre la guardada. Depende del
 * endpoint de detalle, renderTorrentDetail y showToast.
 */
async function loadTorrentDetail() {
    const guidInput = document.getElementById('current_torrent_guid');
    if (!guidInput) return;

    try {
        const preview = guidInput.dataset.preview === 'true';
        const response = await fetch(`/api/ui/${preview ? 'recent' : 'cache'}/torrent/${encodeURIComponent(guidInput.value)}`);
        const data = await response.json();
        if (preview && data.success && data.in_library) {
            window.location.replace(`/cache/torrent/${encodeURIComponent(guidInput.value)}`);
            return;
        }
        if (!response.ok || !data.success || !data.torrent) {
            showToast(data.error || 'No se pudo encontrar el torrent.', false);
            return;
        }

        window.currentTorrent = data.torrent;
        renderTorrentDetail(data.torrent);
        if (preview) document.getElementById('btn_keep_torrent').disabled = false;
    } catch (error) {
        showToast('Error de red al cargar la ficha.', false);
    }
}

/*
 * Objetivo: coordinar el render completo a partir de un único DTO. Recibe la
 * ficha, no devuelve datos y modifica solo el DOM/estado de galería/telemetría;
 * cada JSON inválido se degrada por su renderer. Depende de todos los helpers de
 * render, updateTelemetryUI y buildTorrentPosterUrl, que selecciona póster de
 * temporada/serie local sin reutilizar la URL TVDB remota.
 * Muestra identidad/normalización con fuente manual o automática; automático
 * no implica IA. Usa estados neutrales mediante KitsunarrUI cuando está cargado.
 * Nombre canónico y título exacto del RSS vienen del DTO. El snapshot queda
 * en su apartado y se usa textContent también para nombres remotos.
 */
function renderTorrentDetail(torrent) {
    const bestTitle = getBestDetailTitle(torrent);
    const poster = document.getElementById('detail_poster');
    if (poster) {
        const primaryPosterUrl = buildTorrentPosterUrl(torrent);
        poster.removeEventListener('error', handleDetailPosterError);
        delete poster.dataset.fallbackUrl;
        if (primaryPosterUrl !== TORRENT_POSTER_FALLBACK) {
            poster.addEventListener('error', handleDetailPosterError);
        }
        poster.src = primaryPosterUrl;
        poster.alt = `Portada de ${bestTitle}`;
    }

    setDetailText('detail_ai_title', bestTitle);
    setDetailText('detail_tracker_title', torrent.tracker_title || torrent.original_title);
    setDetailText('detail_original_title', torrent.canonical_title || 'Sin identidad confirmada');
    // El audio externo nunca se publica: el título queda como referencia, no como publicado.
    setDetailText('detail_enriched_label', torrent.audio_only === true ? 'Título Torznab (no se publica: audio externo)'
        : seasonSpansLabel(torrent.season_spans) ? 'Título Torznab (Sonarr no admite varias temporadas)' : 'Título publicado en Torznab');
    setDetailText('detail_enriched_title', torrent.torznab_title);
    setDetailText('detail_guid', torrent.guid);
    setDetailText('detail_source_guid', `Origen: ${torrent.source_guid || 'no registrado'}`);
    setDetailText('detail_indexer', torrent.indexer === 'unionfansub' ? 'Union Fansub' : torrent.indexer || 'Indexer desconocido');
    setDetailText('detail_fansub', torrent.fansub_name || 'Fansub desconocido');
    setDetailText('detail_freshness', formatScrapeFreshness(torrent.last_scraped_at));
    setDetailText('detail_size', torrent.size_bytes ? formatBytes(torrent.size_bytes) : 'No observado');
    setDetailText('detail_parsed_season', seasonSpansLabel(torrent.season_spans) || formatDetailSeason(torrent.parsed_season, torrent.covered_episodes, torrent.audio_only === true));
    setDetailText('detail_seeders', formatDetailInteger(torrent.tracker_seeders));
    setDetailText('detail_leechers', formatDetailInteger(torrent.tracker_leechers));
    setDetailText('detail_freeleech', formatDetailFreeleech(torrent));
    setDetailText('detail_ai_status', window.KitsunarrUI ? `${window.KitsunarrUI.state(torrent.normalization_status)} · ${window.KitsunarrUI.source(torrent.normalization_source)}` : (torrent.ai_status || 'Pendiente'));
    setDetailText('detail_tvdb_status', window.KitsunarrUI ? `${window.KitsunarrUI.state(torrent.identification_status)} · ${window.KitsunarrUI.source(torrent.identity_source)}${torrent.tvdb_id ? ' · TVDB ' + torrent.tvdb_id : ''}` : (torrent.tvdb_status || 'Sin vincular'));
    setDetailText('detail_tvdb_name', formatDetailTvdbSummary(torrent));

    const batchBadge = document.getElementById('detail_batch_badge');
    if (batchBadge) batchBadge.classList.toggle('hidden', !torrent.is_batch);
    const spansBadge = document.getElementById('detail_spans_badge');
    if (spansBadge) spansBadge.classList.toggle('hidden', !seasonSpansLabel(torrent.season_spans));
    const audioBadge = document.getElementById('detail_audio_badge');
    if (audioBadge) audioBadge.classList.toggle('hidden', torrent.audio_only !== true);

    const backText = document.getElementById('btn_detail_back_text');
    if (backText) backText.textContent = torrent.in_library === false ? 'Volver a Últimas subidas'
        : torrent.tvdb_id ? 'Volver a Serie' : 'Volver a Caché';

    const descriptionOverride = document.getElementById('detail_description_override');
    if (descriptionOverride) descriptionOverride.classList.toggle('hidden', !torrent.has_description_override);
    setDetailText('detail_description', torrent.description || 'El uploader no incluyó una descripción para este torrent.');

    renderDetailForumLink(torrent.forum_url);
    renderDetailTags(torrent.tags, torrent.has_tags_override);
    renderTrackerMetadata(torrent);
    renderTechnicalMetadata(torrent.tracker_metadata_json);
    renderDetailScreenshots(torrent.screenshots_json);
    renderDetailFileList(torrent.file_entries_json, torrent.raw_filenames, torrent.rename_mapping);
    if (torrent.in_library !== false) updateTelemetryUI(torrent);
}

/*
 * Objetivo: activar la ficha original solo para la URL HTTPS esperada del foro.
 * Recibe URL opcional, no devuelve datos y cambia href/visibilidad del enlace;
 * una URL ajena o inválida lo oculta. Depende de getSafeExternalUrl y DOM.
 */
function renderDetailForumLink(rawUrl) {
    const link = document.getElementById('detail_forum_link');
    if (!link) return;
    const safeUrl = getSafeExternalUrl(rawUrl, new Set(['foro.unionfansub.com']));
    if (!safeUrl) {
        link.removeAttribute('href');
        link.classList.add('hidden');
        return;
    }
    link.href = safeUrl;
    link.classList.remove('hidden');
}

/*
 * Objetivo: renderizar etiquetas con estilos locales sin ejecutar texto tracker.
 * Recibe JSON/array y flag de override, no devuelve datos y reemplaza el
 * contenedor; JSON inválido muestra un estado vacío. Depende de getTagData,
 * escapeHtml y DOM; el icono procede del catálogo local y el tag se escapa.
 */
function renderDetailTags(tagsJson, hasOverride = false) {
    const container = document.getElementById('detail_tags_container');
    if (!container) return;
    container.replaceChildren();
    const tags = parseDetailJsonArray(tagsJson).map(String).filter(Boolean);

    if (hasOverride) {
        const overrideBadge = document.createElement('span');
        overrideBadge.className = 'torrent-detail-tag torrent-detail-tag-override';
        overrideBadge.textContent = 'Etiquetas editadas';
        container.appendChild(overrideBadge);
    }

    for (const tag of tags) {
        const badge = document.createElement('span');
        const tagData = getTagData(tag);
        badge.className = `torrent-detail-tag ${tagData.style}`;
        badge.innerHTML = `<span aria-hidden="true">${tagData.icon}</span><span>${escapeHtml(tag)}</span>`;
        container.appendChild(badge);
    }

    if (!container.childElementCount) {
        const empty = document.createElement('span');
        empty.className = 'torrent-detail-tags-empty';
        empty.textContent = 'Sin etiquetas técnicas observadas';
        container.appendChild(empty);
    }
}

/*
 * Objetivo: pintar metadata estadística y fechas sin confundir ausencia con cero.
 * Recibe la ficha, no devuelve datos y actualiza los dd correspondientes; JSON
 * corrupto degrada a guiones. Depende de parseDetailJsonObject, formatters y DOM.
 */
function renderTrackerMetadata(torrent) {
    const metadata = parseDetailJsonObject(torrent.tracker_metadata_json);
    setDetailText('detail_meta_category', metadata.category);
    setDetailText('detail_meta_uploader', metadata.uploader);
    setDetailText('detail_meta_grabs', formatDetailInteger(metadata.grabs));
    setDetailText('detail_meta_views', formatDetailInteger(metadata.views));
    setDetailText('detail_meta_hits', formatDetailInteger(metadata.hits));
    setDetailText('detail_meta_file_count', formatDetailInteger(metadata.file_count));
    setDetailText('detail_meta_last_seed', metadata.last_seed);
    setDetailText('detail_meta_torrent_filename', metadata.torrent_filename);
    setDetailText('detail_published_at', formatDetailDate(torrent.published_at));
    setDetailText('detail_first_seen_at', formatDetailDate(torrent.first_seen_at));
    setDetailText('detail_last_scraped_at', formatDetailDate(torrent.last_scraped_at));
    setDetailText('detail_scrape_revision', torrent.scrape_revision || '—');
}

/*
 * Objetivo: representar los campos técnicos observados como pares semánticos.
 * Recibe tracker_metadata JSON, no devuelve datos y reconstruye el dl/visibilidad;
 * ignora claves desconocidas y JSON inválido. Depende de parseDetailJsonObject y DOM.
 */
function renderTechnicalMetadata(metadataJson) {
    const section = document.getElementById('detail_technical_section');
    const grid = document.getElementById('detail_technical_grid');
    if (!section || !grid) return;
    grid.replaceChildren();

    const metadata = parseDetailJsonObject(metadataJson);
    const technical = metadata.technical && typeof metadata.technical === 'object'
        ? metadata.technical
        : {};
    const labels = {
        video: ['Vídeo', 'fa-film'],
        audio: ['Audio', 'fa-volume-high'],
        subtitles: ['Subtítulos', 'fa-closed-captioning'],
        container: ['Contenedor', 'fa-box-archive'],
        features: ['Características', 'fa-sparkles'],
    };

    for (const [key, labelData] of Object.entries(labels)) {
        const value = technical[key];
        if (value === null || value === undefined || value === '') continue;
        const wrapper = document.createElement('div');
        const term = document.createElement('dt');
        const icon = document.createElement('i');
        const description = document.createElement('dd');
        icon.className = `fa-solid ${labelData[1]}`;
        icon.setAttribute('aria-hidden', 'true');
        term.appendChild(icon);
        term.appendChild(document.createTextNode(labelData[0]));
        description.textContent = String(value);
        wrapper.append(term, description);
        grid.appendChild(wrapper);
    }

    section.classList.toggle('hidden', !grid.childElementCount);
}

/*
 * BLOQUE GALERÍA DE CAPTURAS
 */

/*
 * Objetivo: normalizar capturas persistidas y crear miniaturas proxificadas.
 * Recibe screenshots_json, no devuelve datos y reconstruye galería/estado local;
 * limita a 24, ignora entradas/URLs ajenas y oculta JSON inválido o vacío.
 * Depende de parseDetailJsonArray, buildDetailImageProxyUrl y DOM.
 */
function renderDetailScreenshots(screenshotsJson) {
    const section = document.getElementById('detail_screenshots_section');
    const grid = document.getElementById('detail_screenshots_grid');
    if (!section || !grid) return;
    grid.replaceChildren();
    detailScreenshots = [];

    const candidates = parseDetailJsonArray(screenshotsJson).slice(0, 24);
    for (const candidate of candidates) {
        if (!candidate || typeof candidate !== 'object') continue;
        const proxiedUrl = buildDetailImageProxyUrl(candidate.thumbnail_url);
        if (proxiedUrl === TORRENT_POSTER_FALLBACK) continue;
        const item = {
            imageUrl: proxiedUrl,
            galleryUrl: getSafeExternalUrl(candidate.gallery_url, new Set(['galeria.unionfansub.com'])),
            alt: String(candidate.alt || `Captura ${detailScreenshots.length + 1}`).slice(0, 300),
        };
        const index = detailScreenshots.push(item) - 1;
        const button = document.createElement('button');
        const image = document.createElement('img');
        const caption = document.createElement('span');
        button.type = 'button';
        button.className = 'torrent-detail-screenshot';
        button.dataset.screenshotIndex = String(index);
        button.setAttribute('aria-label', `Ampliar ${item.alt}`);
        image.src = item.imageUrl;
        image.alt = item.alt;
        image.loading = 'lazy';
        image.decoding = 'async';
        image.addEventListener('error', handleScreenshotThumbnailError, { once: true });
        caption.textContent = item.alt;
        button.append(image, caption);
        grid.appendChild(button);
    }

    updateScreenshotCount();
    section.classList.toggle('hidden', !grid.childElementCount);
}

/*
 * Objetivo: retirar una miniatura fallida sin mostrar el logo como captura.
 * Recibe evento error, no devuelve datos y elimina/reindexa su entrada y botón;
 * no hace red adicional. Depende del DOM, detailScreenshots y contador.
 */
function handleScreenshotThumbnailError(event) {
    const button = event.currentTarget.closest('[data-screenshot-index]');
    const failedIndex = button ? Number(button.dataset.screenshotIndex) : -1;
    if (Number.isInteger(failedIndex) && failedIndex >= 0 && failedIndex < detailScreenshots.length) {
        detailScreenshots.splice(failedIndex, 1);
    }
    if (button) button.remove();

    const grid = document.getElementById('detail_screenshots_grid');
    if (grid) {
        const remainingButtons = grid.querySelectorAll('[data-screenshot-index]');
        for (let index = 0; index < remainingButtons.length; index += 1) {
            remainingButtons[index].dataset.screenshotIndex = String(index);
        }
    }
    if (!detailScreenshots.length) closeScreenshotDialog();
    else currentScreenshotIndex = Math.min(currentScreenshotIndex, detailScreenshots.length - 1);
    updateScreenshotCount();
    const section = document.getElementById('detail_screenshots_section');
    if (section && grid) section.classList.toggle('hidden', !grid.childElementCount);
}

/*
 * Objetivo: sincronizar el contador con miniaturas realmente visibles. No recibe
 * entradas ni devuelve datos; lee la cuadrícula y actualiza una etiqueta. No lanza
 * por nodos ausentes y depende únicamente del DOM.
 */
function updateScreenshotCount() {
    const grid = document.getElementById('detail_screenshots_grid');
    const count = grid ? grid.childElementCount : 0;
    setDetailText('detail_screenshots_count', `${count} ${count === 1 ? 'captura' : 'capturas'}`);
}

/*
 * Objetivo: abrir el visor en la captura indicada por un botón delegado. Recibe
 * evento click, no devuelve datos y puede abrir dialog; ignora clicks fuera de
 * miniaturas. Depende de dataset y openScreenshotDialog.
 */
function handleScreenshotGridClick(event) {
    const button = event.target.closest('[data-screenshot-index]');
    if (!button) return;
    openScreenshotDialog(Number(button.dataset.screenshotIndex));
}

/*
 * Objetivo: abrir el lightbox accesible en una posición válida. Recibe índice,
 * no devuelve datos y cambia foco/estado del dialog; índices inválidos se ignoran.
 * Depende de showScreenshotAt y HTMLDialogElement con fallback open.
 */
function openScreenshotDialog(index) {
    if (!Number.isInteger(index) || !detailScreenshots[index]) return;
    const dialog = document.getElementById('torrent_screenshot_dialog');
    if (!dialog) return;
    showScreenshotAt(index);
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    const closeButton = document.getElementById('torrent_screenshot_close');
    if (closeButton) closeButton.focus();
}

/*
 * Objetivo: cerrar el visor de capturas. No recibe parámetros ni devuelve datos;
 * cambia el estado del dialog y tolera navegadores sin close(). Depende del DOM.
 */
function closeScreenshotDialog() {
    const dialog = document.getElementById('torrent_screenshot_dialog');
    if (!dialog) return;
    if (typeof dialog.close === 'function' && dialog.open) dialog.close();
    else dialog.removeAttribute('open');
}

/*
 * Objetivo: pintar una captura y sus metadatos en el lightbox. Recibe índice y no
 * devuelve datos; actualiza imagen, caption, contador y enlace seguro. Envuelve el
 * índice y no lanza con colección vacía. Depende de detailScreenshots y DOM.
 */
function showScreenshotAt(index) {
    if (!detailScreenshots.length) return;
    currentScreenshotIndex = (index + detailScreenshots.length) % detailScreenshots.length;
    const item = detailScreenshots[currentScreenshotIndex];
    const image = document.getElementById('torrent_screenshot_image');
    const galleryLink = document.getElementById('torrent_screenshot_gallery_link');
    if (image) {
        image.src = item.imageUrl;
        image.alt = item.alt;
    }
    setDetailText('torrent_screenshot_caption', item.alt);
    setDetailText('torrent_screenshot_position', `${currentScreenshotIndex + 1} / ${detailScreenshots.length}`);
    if (galleryLink) {
        if (item.galleryUrl) {
            galleryLink.href = item.galleryUrl;
            galleryLink.classList.remove('hidden');
        } else {
            galleryLink.removeAttribute('href');
            galleryLink.classList.add('hidden');
        }
    }
}

/*
 * Objetivo: avanzar una captura en el visor. No recibe entradas ni devuelve datos;
 * delega el cambio visual en showScreenshotAt. Depende del índice global.
 */
function showNextScreenshot() {
    showScreenshotAt(currentScreenshotIndex + 1);
}

/*
 * Objetivo: retroceder una captura en el visor. No recibe entradas ni devuelve
 * datos; delega el cambio visual en showScreenshotAt. Depende del índice global.
 */
function showPreviousScreenshot() {
    showScreenshotAt(currentScreenshotIndex - 1);
}

/*
 * Objetivo: cerrar al pulsar sobre el backdrop nativo y no sobre el contenido.
 * Recibe evento click, no devuelve datos y puede cerrar dialog. Depende de
 * closeScreenshotDialog y comparación target/currentTarget.
 */
function handleScreenshotDialogBackdrop(event) {
    if (event.target === event.currentTarget) closeScreenshotDialog();
}

/*
 * Objetivo: permitir flechas izquierda/derecha dentro del visor. Recibe evento de
 * teclado, no devuelve datos y cambia captura solo si el dialog está abierto.
 * Escape lo gestiona el dialog nativo. Depende de showNext/PreviousScreenshot.
 */
function handleScreenshotDialogKeyboard(event) {
    const dialog = document.getElementById('torrent_screenshot_dialog');
    if (!dialog || !dialog.open) return;
    if (event.key === 'ArrowRight') showNextScreenshot();
    else if (event.key === 'ArrowLeft') showPreviousScreenshot();
}

/*
 * BLOQUE ARCHIVOS DEL TORRENT
 */

/*
 * Objetivo: obtener entradas tipadas con tamaño y usar nombres legacy como
 * fallback. Recibe ambos JSON y devuelve lista de {path,size_bytes}; no altera
 * datos ni DOM y omite entradas vacías/corruptas. Depende de parsers JSON.
 */
function getDetailFileEntries(fileEntriesJson, rawFilenamesJson) {
    const typedEntries = parseDetailJsonArray(fileEntriesJson);
    const normalizedEntries = [];
    for (const item of typedEntries) {
        if (!item || typeof item !== 'object' || !item.path) continue;
        const rawSize = item.size_bytes;
        const numericSize = rawSize === null || rawSize === undefined || rawSize === ''
            ? null
            : Number(rawSize);
        normalizedEntries.push({
            path: String(item.path),
            size_bytes: Number.isFinite(numericSize) && numericSize >= 0 ? numericSize : null,
        });
    }
    if (normalizedEntries.length) return normalizedEntries;
    const legacyNames = parseDetailJsonArray(rawFilenamesJson);
    const legacyEntries = [];
    for (const name of legacyNames) {
        if (name === null || name === undefined || !String(name).trim()) continue;
        legacyEntries.push({ path: String(name), size_bytes: null });
    }
    return legacyEntries;
}

/*
 * Objetivo: elegir un icono local según la extensión de una ruta. Recibe nombre y
 * devuelve clases FontAwesome; no modifica estado ni interpreta HTML. No lanza con
 * entradas extrañas y depende solo de String.
 */
function getDetailFileIcon(filename) {
    const normalized = String(filename || '').toLowerCase();
    if (/\.(mkv|mp4|avi|mov|webm)$/.test(normalized)) return 'fa-file-video torrent-file-icon-video';
    if (/\.(srt|ass|ssa|sub)$/.test(normalized)) return 'fa-closed-captioning torrent-file-icon-subtitle';
    if (/\.(nfo|txt|md)$/.test(normalized)) return 'fa-file-lines torrent-file-icon-text';
    if (/\.(jpg|jpeg|png|webp)$/.test(normalized)) return 'fa-file-image torrent-file-icon-image';
    return 'fa-file torrent-file-icon-generic';
}

/*
 * Objetivo: renderizar archivos, tamaños IEC y renombrados preparados para Sonarr.
 * Recibe tres JSON, no devuelve datos y reconstruye lista/count; datos hostiles se
 * escriben como texto escapado y JSON corrupto cae en estado vacío. Depende de
 * getDetailFileEntries, escapeHtml, formatBytes y DOM.
 */
function renderDetailFileList(fileEntriesJson, rawFilenamesJson, mappingJson) {
    const list = document.getElementById('detail_file_list');
    if (!list) return;
    list.replaceChildren();
    const files = getDetailFileEntries(fileEntriesJson, rawFilenamesJson);
    const mapping = parseDetailJsonObject(mappingJson);
    const fragment = document.createDocumentFragment();
    setDetailText('detail_file_count', `${files.length} ${files.length === 1 ? 'archivo' : 'archivos'}`);

    if (!files.length) {
        const empty = document.createElement('li');
        empty.className = 'torrent-detail-empty';
        empty.textContent = 'No hay información de archivos disponible.';
        list.appendChild(empty);
        return;
    }

    for (let index = 0; index < files.length; index += 1) {
        const entry = files[index];
        const filename = String(entry.path || '');
        const renamedName = mapping[filename] === null || mapping[filename] === undefined
            ? ''
            : String(mapping[filename]);
        const row = document.createElement('li');
        const sequence = document.createElement('span');
        const icon = document.createElement('i');
        const content = document.createElement('div');
        const originalLine = document.createElement('div');
        const filenameElement = document.createElement('span');
        const sizeElement = document.createElement('span');

        row.className = 'torrent-detail-file-row';
        sequence.className = 'torrent-detail-file-sequence';
        sequence.textContent = String(index + 1).padStart(2, '0');
        icon.className = `fa-solid ${getDetailFileIcon(filename)}`;
        icon.setAttribute('aria-hidden', 'true');
        content.className = 'torrent-detail-file-content';
        originalLine.className = 'torrent-detail-file-original';
        filenameElement.className = 'torrent-detail-file-path';
        const safeFilename = escapeHtml(filename);
        filenameElement.innerHTML = safeFilename;
        sizeElement.className = 'torrent-detail-file-size';
        sizeElement.textContent = entry.size_bytes === null ? 'Tamaño no observado' : formatBytes(entry.size_bytes);
        originalLine.append(filenameElement, sizeElement);
        content.appendChild(originalLine);

        if (renamedName) {
            const renameLine = document.createElement('div');
            const renameIcon = document.createElement('i');
            const renameText = document.createElement('span');
            renameLine.className = 'torrent-detail-file-renamed';
            renameIcon.className = 'fa-solid fa-arrow-turn-up fa-rotate-90';
            renameIcon.setAttribute('aria-hidden', 'true');
            const safeRenamedName = escapeHtml(renamedName);
            renameText.innerHTML = safeRenamedName;
            renameLine.append(renameIcon, renameText);
            content.appendChild(renameLine);
        }

        row.append(sequence, icon, content);
        fragment.appendChild(row);
    }
    list.appendChild(fragment);
}

/*
 * BLOQUE ACCIONES DEL TORRENT
 */

/*
 * Objetivo: iniciar la descarga manual del metainfo original. No recibe parámetros
 * ni devuelve datos; crea un enlace temporal al proxy usando la ficha actual y
 * muestra feedback. Si aún no hay ficha, no actúa. Depende de window.currentTorrent
 * y showToast; el backend autentica y calcula hash.
 */
function downloadTorrentFile() {
    const torrent = window.currentTorrent;
    if (!torrent) return;
    const anchor = document.createElement('a');
    anchor.href = `/api/download/${encodeURIComponent(torrent.guid)}_base`;
    anchor.download = '';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    showToast('Descarga iniciada…');
}

/*
 * Objetivo: enviar el torrent al cliente configurado de forma idempotente. No
 * recibe parámetros ni devuelve valor útil; bloquea el botón, llama al endpoint,
 * actualiza hash y recarga detalle. Errores HTTP/JSON/red se notifican y el botón
 * siempre se restaura. Depende de fetch, loadTorrentDetail y showToast.
 */
async function sendTorrentToClient() {
    const torrent = window.currentTorrent;
    if (!torrent) return;
    const button = document.getElementById('btn_send_to_client');
    const originalMarkup = button ? button.innerHTML : '';
    if (button) {
        button.disabled = true;
        button.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i><span>Enviando…</span>';
    }

    showToast('Enviando el .torrent original al cliente…');
    try {
        const response = await fetch(`/api/ui/torrent/${encodeURIComponent(torrent.guid)}/send_to_client`, {
            method: 'POST',
        });
        const data = await response.json();
        if (!response.ok || !data.success) {
            showToast(data.error || 'No se pudo enviar el torrent al cliente.', false);
            return;
        }
        torrent.info_hash = data.info_hash;
        showToast(data.already_in_client
            ? 'El torrent ya estaba en el cliente. Telemetría actualizada.'
            : 'Torrent enviado al cliente correctamente.');
        await loadTorrentDetail();
    } catch (error) {
        showToast('Error de red enviando el torrent al cliente.', false);
    } finally {
        if (button) {
            button.disabled = false;
            button.innerHTML = originalMarkup;
        }
    }
}

/*
 * Objetivo: solicitar un nuevo análisis IA tras confirmación. No recibe parámetros
 * ni devuelve valor útil; hace POST, espera el resultado y programa una recarga.
 * Muestra conteos terminados, no promete trabajo en cola. Errores de confirmación,
 * HTTP o red no modifican la ficha y se notifican. Depende de appConfirm, fetch,
 * loadTorrentDetail y showToast.
 */
async function forceAiProcessing() {
    const guidInput = document.getElementById('current_torrent_guid');
    if (!guidInput) return;
    const accepted = await appConfirm(
        '¿Quieres forzar a la IA para que vuelva a analizar este torrent ahora mismo?',
        'Confirmar reanálisis IA',
    );
    if (!accepted) return;

    showToast('Enviando a la IA…');
    try {
        const response = await fetch('/api/ui/ai/force_specific', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ guids: [guidInput.value] }),
        });
        const data = await response.json();
        if (response.ok && data.success) {
            showToast(`Análisis terminado: ${data.processed ?? 0} procesadas, ${data.skipped ?? 0} omitidas.`);
            window.setTimeout(loadTorrentDetail, 3000);
        } else {
            showToast(data.error || 'No se pudo iniciar el análisis IA.', false);
        }
    } catch (error) {
        showToast('Error de red.', false);
    }
}

/*
 * Objetivo: borrar la ficha local únicamente tras confirmación. No recibe
 * parámetros ni devuelve valor útil; hace DELETE y navega a caché si termina bien.
 * Errores HTTP/red se notifican sin navegar. Depende de appConfirm/fetch/showToast.
 */
async function deleteCurrentTorrent() {
    const guidInput = document.getElementById('current_torrent_guid');
    if (!guidInput) return;
    const accepted = await appConfirm(
        '¿Borrar permanentemente este torrent de la base de datos?\nEsta acción no se puede deshacer.',
        'Confirmar eliminación',
    );
    if (!accepted) return;

    try {
        const response = await fetch(`/api/ui/cache/${encodeURIComponent(guidInput.value)}`, { method: 'DELETE' });
        const data = await response.json();
        if (response.ok && data.success) {
            showToast('Torrent eliminado.');
            window.location.href = '/cache';
        } else {
            showToast(data.error || 'No se pudo eliminar el torrent.', false);
        }
    } catch (error) {
        showToast('Error de red.', false);
    }
}

/*
 * Objetivo: guardar en la biblioteca la ficha de la vista previa y abrirla allí. No
 * descarga nada. Recibe el evento del botón; un error lo reactiva y se muestra como toast.
 * Depende de la API de últimas subidas.
 */
async function keepPreviewTorrent(event) {
    const button = event.currentTarget;
    const guid = encodeURIComponent(document.getElementById('current_torrent_guid').value);
    button.disabled = true;
    try {
        const response = await fetch(`/api/ui/recent/torrent/${guid}/save`, { method: 'POST' });
        const data = await response.json();
        if (response.ok && data.success) {
            window.location.replace(`/cache/torrent/${guid}`);
            return;
        }
        showToast(data.error || 'No se pudo guardar la ficha.', false);
    } catch (error) {
        showToast('Error de red.', false);
    }
    button.disabled = false;
}

/*
 * Objetivo: abrir el editor manual de la ficha actual. No recibe parámetros ni
 * devuelve datos; cambia location si existe torrent cargado. Depende de la ruta
 * estable /cache/edit y window.currentTorrent.
 */
function openEditModalFromDetail() {
    if (window.currentTorrent) {
        window.location.href = `/cache/edit/${encodeURIComponent(window.currentTorrent.guid)}`;
    }
}

/*
 * Objetivo: volver a la vista previa o a caché cuando no existe historial útil.
 * No recibe parámetros ni devuelve datos; navega mediante History/location.
 * Depende de window.history.
 */
function goBackSmart() {
    if (window.history.length > 1) {
        window.history.back();
        return;
    }
    window.location.href = document.getElementById('current_torrent_guid')?.dataset.preview === 'true' ? '/recent' : '/cache';
}

/*
 * BLOQUE TELEMETRÍA QBITTORRENT
 */

/*
 * Objetivo: normalizar ratio qBittorrent. Recibe valor y devuelve dos decimales;
 * no tiene efectos y valores negativos/no finitos se muestran como 0.00.
 * Depende de Number.
 */
function formatRatio(value) {
    if (value === null || value === undefined || value === '') return '—';
    const ratio = Number(value);
    if (!Number.isFinite(ratio) || ratio < 0) return '0.00';
    return ratio.toFixed(2);
}

/*
 * Objetivo: traducir estados WebAPI de qBittorrent a etiquetas españolas. Recibe
 * estado y existencia, devuelve texto y no tiene efectos. Estados nuevos se
 * conservan para diagnóstico. Depende solo del mapping local.
 */
function renderQbStatusLabel(status, existsInClient = true) {
    if (!existsInClient || status === 'not_found') return 'No encontrado';
    const labels = {
        downloading: 'Descargando',
        stalledDL: 'Sin actividad',
        stalledUP: 'Compartiendo',
        uploading: 'Compartiendo',
        pausedDL: 'Pausado',
        stoppedDL: 'Pausado',
        pausedUP: 'Pausado',
        stoppedUP: 'Pausado',
        queuedDL: 'En cola',
        queuedUP: 'En cola',
        checkingDL: 'Comprobando',
        checkingUP: 'Comprobando',
        checkingResumeData: 'Comprobando',
        forcedDL: 'Descarga forzada',
        forcedUP: 'Subida forzada',
        moving: 'Moviendo',
        error: 'Error',
        missingFiles: 'Archivos no encontrados',
        unknown: 'Desconocido',
    };
    return labels[status] || status || 'Desconocido';
}

/*
 * Objetivo: pintar telemetría viva sin sobrescribir swarm del tracker. Recibe la
 * ficha y no devuelve datos; alterna panel/empty, progreso, pares qB y polling.
 * Valores inválidos se acotan y un hash ausente detiene timers. Depende de
 * formatBytes/formatTime/formatRatio/renderQbStatusLabel/start/stop polling.
 */
function updateTelemetryUI(torrent) {
    const container = document.getElementById('telemetry_container');
    const missing = document.getElementById('telemetry_missing');
    const statusBadge = document.getElementById('info_qb_status_badge');
    if (!container || !missing) return;

    if (!torrent.info_hash) {
        container.classList.add('hidden');
        missing.classList.remove('hidden');
        if (statusBadge) {
            statusBadge.textContent = 'No sincronizado';
            statusBadge.dataset.state = 'missing';
        }
        stopTelemetryPolling();
        return;
    }

    container.classList.remove('hidden');
    missing.classList.add('hidden');
    const progressRatio = Math.max(0, Math.min(1, Number(torrent.progress || 0)));
    const progressPercent = progressRatio * 100;
    const statusLabel = renderQbStatusLabel(torrent.client_status, torrent.exists_in_client);
    const progressBar = document.getElementById('info_qb_progress_bar');
    const progressTrack = document.getElementById('info_qb_progress_track');
    if (progressBar) progressBar.style.width = `${progressPercent.toFixed(1)}%`;
    if (progressTrack) progressTrack.setAttribute('aria-valuenow', progressPercent.toFixed(1));
    setDetailText('info_qb_progress_text', `${progressPercent.toLocaleString('es-ES', { maximumFractionDigits: 1 })} %`);
    setDetailText('info_qb_status', statusLabel);
    setDetailText('info_qb_dlspeed', `${formatBytes(torrent.download_speed || 0)}/s`);
    setDetailText('info_qb_upspeed', `${formatBytes(torrent.upload_speed || 0)}/s`);
    setDetailText('info_qb_ratio', formatRatio(torrent.ratio));
    setDetailText('info_qb_eta', torrent.eta && torrent.eta > 8000000 ? '∞' : formatTime(torrent.eta || 0));
    setDetailText('info_qb_peers', `${formatDetailInteger(torrent.peers_seeds || 0)} / ${formatDetailInteger(torrent.peers_leechs || 0)}`);
    setDetailText('info_qb_hash', torrent.info_hash);
    renderTrackerFailure(torrent.tracker_failure);
    if (statusBadge) {
        statusBadge.textContent = statusLabel;
        statusBadge.dataset.state = torrent.exists_in_client ? 'active' : 'missing';
    }
    startTelemetryPolling(torrent.guid);
}

/*
 * Objetivo: avisar de que el torrent está en marcha sin ningún tracker que funcione.
 * Recibe null/undefined sin fallo, o el mensaje del tracker (puede ser vacío), que se
 * muestra como texto y sin interpretarlo. Solo cambia el DOM; la usa updateTelemetryUI.
 */
function renderTrackerFailure(message) {
    const notice = document.getElementById('info_qb_tracker_failure');
    if (!notice) return;
    const failed = typeof message === 'string';
    const text = !failed ? '' : message
        ? `Ningún tracker funciona ahora mismo. Mensaje del tracker: «${message}»`
        : 'Ningún tracker funciona ahora mismo. El tracker no dio más detalles.';
    if (notice.textContent !== text) notice.textContent = text;
    notice.hidden = !failed;
}

/*
 * Objetivo: programar una única consulta de telemetría para el GUID visible.
 * Recibe GUID, no devuelve datos y crea/cambia un timeout global; evita polling
 * solapado y reinicia si cambia la ficha. Depende de fetchCurrentTelemetryData y
 * los timers de window.
 */
function startTelemetryPolling(guid) {
    if (window.telemetryRequestInFlight && window.currentTelemetryGuid === guid) return;
    if (window.currentTelemetryTimer && window.currentTelemetryGuid === guid) return;
    stopTelemetryPolling();
    window.currentTelemetryGuid = guid;
    window.currentTelemetryTimer = window.setTimeout(fetchCurrentTelemetryData, 5000);
}

/*
 * Objetivo: detener y limpiar el poller qB actual. No recibe entradas ni devuelve
 * datos; cancela timer y borra su GUID. Es idempotente y depende de window timers.
 */
function stopTelemetryPolling() {
    if (window.currentTelemetryTimer) window.clearTimeout(window.currentTelemetryTimer);
    window.currentTelemetryTimer = null;
    window.currentTelemetryGuid = null;
}

/*
 * Objetivo: ejecutar una consulta y programar la siguiente solo cuando termina.
 * No recibe entradas y devuelve Promise<void>; marca la petición en vuelo para
 * impedir solapamientos, conserva cambios de GUID y agenda cinco segundos después.
 * Errores quedan gestionados por fetchTelemetryData y el finally restaura estado.
 */
async function fetchCurrentTelemetryData() {
    const guid = window.currentTelemetryGuid;
    window.currentTelemetryTimer = null;
    if (!guid || window.telemetryRequestInFlight) return;
    window.telemetryRequestInFlight = true;
    try {
        await fetchTelemetryData(guid);
    } finally {
        window.telemetryRequestInFlight = false;
        if (window.currentTelemetryGuid === guid && window.currentTorrent?.info_hash) {
            window.currentTelemetryTimer = window.setTimeout(fetchCurrentTelemetryData, 5000);
        }
    }
}

/*
 * Objetivo: reflejar un fallo temporal qB en los dos indicadores sin borrar la
 * última observación útil. Recibe detalle opcional, no devuelve datos y cambia
 * texto/data-state del panel; el siguiente polling puede restaurar el estado.
 * Depende de setDetailText y del badge de telemetría.
 */
function showTelemetryUnavailable(message) {
    setDetailText('info_qb_status', message || 'Telemetría no disponible');
    const statusBadge = document.getElementById('info_qb_status_badge');
    if (statusBadge) {
        statusBadge.textContent = 'Telemetría no disponible';
        statusBadge.dataset.state = 'error';
    }
}

/*
 * Objetivo: consultar telemetría viva y fusionarla en la ficha actual. Recibe GUID
 * y devuelve Promise<void>; hace fetch y actualiza solo campos qB. Errores HTTP,
 * protocolo o red conservan últimos datos y rotulan el panel. Depende del endpoint
 * de telemetría y updateTelemetryUI.
 */
async function fetchTelemetryData(guid) {
    try {
        const response = await fetch(`/api/ui/torrent/${encodeURIComponent(guid)}/telemetry`);
        const data = await response.json();
        if (!response.ok || !data.success || !data.telemetry) {
            showTelemetryUnavailable(data.error || 'Sin telemetría');
            return;
        }
        window.currentTorrent = {
            ...(window.currentTorrent || {}),
            ...data.telemetry,
            exists_in_client: data.exists_in_client,
        };
        updateTelemetryUI(window.currentTorrent);
    } catch (error) {
        showTelemetryUnavailable('Error de conexión');
    }
}

/*
 * BLOQUE INICIALIZACIÓN Y EVENTOS
 */

/*
 * Objetivo: enlazar todos los controles de la ficha sin handlers inline. No recibe
 * entradas ni devuelve datos; registra listeners idempotentes al cargar esta vista.
 * Los elementos opcionales se ignoran. Depende de las funciones de acción/galería.
 */
function bindTorrentDetailActions() {
    const actions = [
        ['btn_detail_back', goBackSmart],
        ['btn_edit_torrent', openEditModalFromDetail],
        ['btn_keep_torrent', keepPreviewTorrent],
        ['btn_force_ai_detail', forceAiProcessing],
        ['btn_delete_torrent', deleteCurrentTorrent],
        ['btn_send_to_client', sendTorrentToClient],
        ['btn_download_torrent', downloadTorrentFile],
        ['torrent_screenshot_close', closeScreenshotDialog],
        ['torrent_screenshot_previous', showPreviousScreenshot],
        ['torrent_screenshot_next', showNextScreenshot],
    ];
    for (const [id, handler] of actions) {
        const element = document.getElementById(id);
        if (element) element.addEventListener('click', handler);
    }

    const screenshotGrid = document.getElementById('detail_screenshots_grid');
    if (screenshotGrid) screenshotGrid.addEventListener('click', handleScreenshotGridClick);
    const dialog = document.getElementById('torrent_screenshot_dialog');
    if (dialog) dialog.addEventListener('click', handleScreenshotDialogBackdrop);
    document.addEventListener('keydown', handleScreenshotDialogKeyboard);
}

/*
 * Objetivo: inicializar la página solo cuando existe el GUID oculto. No recibe
 * entradas ni devuelve valor útil; enlaza eventos e inicia la carga. Errores async
 * quedan gestionados por loadTorrentDetail. Depende del DOM y bind/load.
 */
function initializeTorrentDetailPage() {
    if (!document.getElementById('current_torrent_guid')) return;
    bindTorrentDetailActions();
    loadTorrentDetail();
}

document.addEventListener('DOMContentLoaded', initializeTorrentDetailPage);
window.addEventListener('beforeunload', stopTelemetryPolling);

"""Volcado estructurado de los datos del tracker observados en una campaña de barrido.

Genera `datos-tracker.jsonl` (una ficha por línea) y `datos-tracker-resumen.json` a partir de la SQLite
portable `kitsunarr.db` de la campaña. Sirve para estudiar cómo nombra el tracker releases y archivos,
descripciones, relaciones del foro y la decisión final del worker, sin credenciales ni URLs autenticadas.
"""
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing

from entorno import guardar

VIDEO = re.compile(r'\.(mkv|mp4|avi|m4v|ts|webm|ogm|wmv|mov)$', re.I)


# ------------------------------------------------------------
# Decodifica JSON opcional de una columna; devuelve el valor de respaldo si falta o es inválido.
# La usa: volcar.
# ------------------------------------------------------------
def _json(value, default):
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


# ------------------------------------------------------------
# Escribe el volcado de la campaña `out`. Lee solo la copia portable (`out/kitsunarr.db`) en modo lectura;
# incluye snapshot del tracker, archivos (vídeo/extra), foro, candidatos, vínculo y temporada proyectados
# y el título que vería Sonarr. Reemplaza los ficheros de forma atómica. Devuelve el resumen.
# Depende de informe.proyecciones y publication.sonarr_parser_title (importados al llamar).
# Usa: _json.
# ------------------------------------------------------------
def volcar(out):
    from informe import proyecciones
    db_path = out / 'kitsunarr.db'
    catalog = proyecciones(db_path)
    rows = []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        series = {r['id']: dict(r) for r in db.execute('select * from series')}
        evidence = {}
        for r in db.execute('select * from torrent_forum_evidence'):
            evidence.setdefault(r['torrent_guid'], []).append(
                {k: r[k] for k in ('anchor_guid', 'series_id', 'season_number', 'inferred_identity', 'reason')})
        pools = {r['torrent_guid']: dict(candidatos=_json(r['candidates'], []), rechazados=_json(r['rejected'], []))
                 for r in db.execute('select * from torrent_candidate_pool')}
        for r in db.execute('select * from torrentcache order by guid'):
            files = _json(r['file_entries_json'], [])
            names = [f if isinstance(f, str) else (f.get('path') or f.get('name')) for f in files]
            names = [n for n in names if n]
            meta = _json(r['tracker_metadata_json'], {})
            view = catalog.get(r['guid'], {})
            linked = series.get(r['series_id']) or {}
            rows.append(dict(
                guid=r['guid'], titulo_tracker=r['tracker_title'], fansub=r['fansub_name'],
                titulo_original=r['original_title'], titulo_enriquecido=r['enriched_title'],
                descripcion=r['description'], foro_url=r['forum_url'], publicado=r['published_at'],
                bytes=r['size_bytes'], metadata=meta, archivos=names,
                videos=[n for n in names if VIDEO.search(n)], extras=[n for n in names if not VIDEO.search(n)],
                tags=_json(r['tags'], []), estado_identidad=r['identification_status'], fuente_identidad=r['identity_source'],
                tvdb=view.get('tvdb'), serie=linked.get('title'), temporada=view.get('temporada'),
                fuente_temporada=view.get('fuente'), normalizacion=r['normalization_status'],
                foro_evidencias=evidence.get(r['guid'], []), candidatos=pools.get(r['guid'])))
    path = out / 'datos-tracker.jsonl.tmp'
    with path.open('w', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    path.replace(out / 'datos-tracker.jsonl')
    extensions = Counter(n.rsplit('.', 1)[-1].lower() for row in rows for n in row['archivos'] if '.' in n)
    summary = dict(fichas=len(rows), con_archivos=sum(bool(r['archivos']) for r in rows),
                   videos=sum(len(r['videos']) for r in rows), extras=sum(len(r['extras']) for r in rows),
                   extensiones=dict(extensions.most_common(30)),
                   fansubs=dict(Counter(r['fansub'] for r in rows).most_common(50)))
    guardar(out / 'datos-tracker-resumen.json', summary)
    return summary

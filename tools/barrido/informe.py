"""Informe reproducible a partir del inventario, trazas, decisiones y catálogo de la ejecución."""
import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone

from entorno import CATALOG_TABLES, copiar_tablas, guardar
from reproducir import ajustar_esquema


# Evalúa la decisión real de Sonarr para la S01 solicitada, independientemente del TVDB declarado en el XML.
def clasificar(release, series_id):
    mapped = (release['mappedSeriesId'] == series_id and release['mappedSeasonNumber'] == 1
              and release['temporadasMapeadas'] == [1])
    accepted = (mapped and release['approved'] is True and release['downloadAllowed'] is True
                and release['temporarilyRejected'] is False and release['rejected'] is False and not release['rejections'])
    return mapped, accepted


# Lee eventos de un intento concreto; devuelve GUIDs distintos y contadores de las páginas y respuestas.
# Admite una última línea aún en escritura al crear un corte provisional.
def evidencia(path):
    guids = {k:set() for k in ('raspada','fallida','cache','persistida','publicada')}
    counts = Counter()
    if path.is_file():
        with path.open(encoding='utf-8') as source:
            for line in source:
                if not line.endswith('\n'):
                    continue
                event,value = json.loads(line)
                if event in guids:
                    guids[event].add(value)
                else:
                    counts[event] += 1
                    if event == 'pagina':
                        counts['filas_listado'] += value[0]
                        counts['descartes_prefiltro'] += value[2]
                    elif event == 'nombre_alternativo':
                        counts['nombre_alternativo_' + value[1]] += 1
                    elif event == 'respuesta':
                        counts['errores_http'] += int(value[0]>=400)
                        counts['respuestas_parciales'] += int(value[1])
    return guids,counts


# Cuenta fichas distintas identificadas por nombre alternativo (título original del
# foro o nombre de los vídeos) leyendo los logs de la campaña. El worker trabaja fuera
# de la petición Torznab, así que estas líneas no entran en las trazas por intento.
# Lee privado/procesos.log y privado/kits/kitsunarr.log*; devuelve Counter por origen.
# Sin escritura. La usa generar.
def identidades_alternativas(private):
    import re
    pattern = re.compile(r'Identidad por nombre alternativo \| guid=(UNF-\d+) \| origen=(\w+)')
    found = set()
    for path in [private/'procesos.log', *sorted((private/'kits').glob('kitsunarr.log*'))]:
        if path.is_file():
            with path.open(encoding='utf-8', errors='replace') as source:
                found.update(match.groups() for match in map(pattern.search, source) if match)
    return Counter(origin for _, origin in found)


# Obtiene el mismo TVDB y temporada visibles en la WebUI, incluidos vínculos derivados del foro.
def proyecciones(db):
    from sqlmodel import Session, select
    from core.database.connection import create_sqlite_engine
    from core.database.models import TorrentCache
    from services.metadata.presentation import torrent_projection
    engine = create_sqlite_engine(db)
    try:
        with Session(engine) as session:
            result = {}
            for row in session.exec(select(TorrentCache)):
                view = torrent_projection(row, session)
                result[row.guid] = dict(tvdb=int(view['tvdb_id']) if view['tvdb_id'] else None,
                                        temporada=view['parsed_season'], titulo=row.tracker_title,
                                        estado=row.identification_status, fuente=view['season_source'])
            return result
    finally:
        engine.dispose()


# Cuenta las equivalencias del foro por motivo en la SQLite portable (p. ej. foro_secuela_por_bloques,
# que aporta el árbol de relaciones). Devuelve {'evidencias_foro': {motivo: n}}; una base
# sin la tabla devuelve {}. Solo lectura. La usa: generar.
def evidencias_foro(db):
    import sqlite3
    with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as con:
        try:
            rows = con.execute('select reason, count(*) from torrent_forum_evidence group by reason').fetchall()
        except sqlite3.OperationalError:
            return {}
    return {'evidencias_foro': dict(rows)}


# Consolida solo decisiones terminadas, mantiene exclusiones/pendientes y genera una SQLite portable.
# El caller serializa escrituras con el lock de la campaña. Los ficheros se reemplazan atómicamente.
# Usa: copiar_tablas, proyecciones, reproducir.ajustar_esquema. La usan: directo.ejecutar y ejecutar.py.
def generar(out):
    inventory = json.loads((out/'inventario.json').read_text())
    stage = out/'privado'/'copia-en-proceso.db'
    stage.unlink(missing_ok=True)
    copiar_tablas(out/'privado'/'kits'/'kitsunarr.db', stage, CATALOG_TABLES)
    stage.replace(out/'kitsunarr.db')
    # Una campaña raspada con código anterior a un cambio de esquema se informa con el código actual:
    # la copia portable (no la captura privada) recibe las columnas nullable nuevas.
    ajustar_esquema(out/'kitsunarr.db')
    catalog = proyecciones(out/'kitsunarr.db')
    # El foro también raspa fichas. El catálogo empezó vacío; cada fila es un GUID
    # obtenido en esta ejecución. Un detalle obtenido que después falló al guardarse
    # sigue formando parte del denominador, incluso si se interrumpió ese intento.
    scraped = set(catalog)
    for trace in (out/'trazas').glob('*.jsonl'):
        with trace.open(encoding='utf-8') as stream:
            for line in stream:
                if line.startswith('["raspada",') and line.endswith('\n'):
                    scraped.add(json.loads(line)[1])
    reports = []
    reasons = Counter()
    details = {}
    for series in inventory['series']:
        sid = series['id']
        path = out/'decisiones'/f'{sid}.json'
        result = json.loads(path.read_text()) if path.exists() else None
        report = dict(serie=series['title'],tvdb_id=series['tvdbId'],sonarr=sid,aliases=len(series['aliases']),
                      estado='pendiente' if series['s01'] else 'sin S01')
        reports.append(report)
        if not result:
            continue
        guids, counts = evidencia(out/'trazas'/f"{result['intento']}.jsonl")
        releases = result['releases']
        observed = set.union(guids['raspada'],guids['cache'],guids['persistida'],guids['publicada'],
                             {r['guid'] for r in releases if r['guid']}) & catalog.keys()
        linked = {g for g in observed if catalog[g]['tvdb'] is not None}
        target = {g for g in linked if catalog[g]['tvdb']==series['tvdbId']}
        mapped = approved = 0
        local_reasons = Counter()
        for release in releases:
            yes,grab = clasificar(release,sid)
            mapped += yes
            approved += grab
            local_reasons.update(set(release['rejections']))
        reasons.update(local_reasons)
        if result['estado'] != 'ok':
            status = result['estado']
        elif approved:
            status = 'apta'
        elif mapped:
            status = 'S01 reconocida y rechazada'
        elif releases:
            status = 'sin correspondencia S01'
        elif not counts['peticion']:
            status = 'Sonarr no consultó el indexador'
        elif counts['error_indexador'] or counts['errores_http'] or counts['respuestas_parciales']:
            status = 'vacía con incidencias'
        else:
            status = 'sin releases'
        report.update(estado=status,segundos=result['segundos'],consultas=counts['peticion'],paginas=counts['pagina'],
                      descartes_prefiltro=counts['descartes_prefiltro'],raspadas=len(guids['raspada']),
                      observadas=len(observed),vinculadas=len(target),tvdb_temporada=sum(catalog[g]['temporada']>=0 for g in target),
                      tvdb_s01=sum(catalog[g]['temporada']==1 for g in target),otro_tvdb=len(linked-target),
                      sin_tvdb=len(observed-linked),xml=len(guids['publicada']),releases=len(releases),s01=mapped,
                      aptas=approved,fallos_http=counts['errores_http'],respuestas_parciales=counts['respuestas_parciales'])
        details[sid] = dict(fichas={g:catalog[g] for g in sorted(observed)},raspadas=sorted(guids['raspada']),
                            publicadas=sorted(guids['publicada']),fallidas=sorted(guids['fallida']),rechazos=dict(local_reasons))
    statuses = Counter(r['estado'] for r in reports)
    eligible = len(reports)
    closed = len(details)
    checked = [r for r in reports if r['estado'] in ('apta','S01 reconocida y rechazada','sin correspondencia S01','sin releases')]
    summary = dict(total=len(reports),elegibles=eligible,finalizadas=closed,evaluables=len(checked),
                   series_con_apta=statuses['apta'],series_con_releases=sum(bool(r.get('releases')) for r in reports),
                   fichas=len(catalog),fichas_raspadas=len(scraped),fichas_con_tvdb=sum(bool(r['tvdb']) for r in catalog.values()),
                   fichas_con_tvdb_y_temporada=sum(bool(r['tvdb']) and r['temporada']>=0 for r in catalog.values()),
                   estados=dict(statuses),rechazos=dict(reasons),fecha=datetime.now(timezone.utc).isoformat(),
                   huella_db=hashlib.sha256((out/'kitsunarr.db').read_bytes()).hexdigest())
    for name, numerator, denominator in (
        ('acierto',summary['fichas_con_tvdb'],summary['fichas_raspadas']),
        ('identificacion_temporada',summary['fichas_con_tvdb_y_temporada'],summary['fichas_con_tvdb']),
    ):
        summary[name] = dict(numerador=numerator, denominador=denominator,
                             porcentaje=round(100*numerator/denominator, 2) if denominator else None)
    summary.update(evidencias_foro(out/'kitsunarr.db'))
    totals = Counter()
    for trace in (out/'trazas').glob('*.jsonl'):
        totals.update(evidencia(trace)[1])
    alternates = identidades_alternativas(out/'privado')
    summary.update(paginas_listado=totals['pagina'], reservas_amplias=totals['reserva_amplia'],
                   identidad_por_titulo_foro=max(totals['nombre_alternativo_foro'], alternates['foro']),
                   identidad_por_archivos=max(totals['nombre_alternativo_archivos'], alternates['archivos']))
    summary['codigo_sha256'] = inventory.get('codigo_sha256')
    summary['version_sonarr'] = inventory.get('sonarr')
    summary['version_kitsunarr'] = inventory.get('kitsunarr')
    summary['worker_drenado'] = (out/'worker-drenado.json').is_file()
    guardar(out/'metricas.json',summary)
    guardar(out/'fichas-por-serie.json',details)
    csv_path=out/'series.csv.tmp'
    with csv_path.open('w',encoding='utf-8',newline='') as f:
        cols=list(dict.fromkeys(k for r in reports for k in r))
        writer=csv.DictWriter(f,fieldnames=cols)
        writer.writeheader()
        writer.writerows(reports)
    csv_path.replace(out/'series.csv')
    text=['# Búsquedas reales de S01','',
          f"**{closed}/{eligible} series finalizadas** de {len(reports)} en el inventario. Sonarr aprobó un grab en {statuses['apta']} de las {len(checked)} búsquedas evaluables.",
          '',f"Catálogo de {len(catalog)} fichas únicas, {summary['fichas_con_tvdb']} con TVDB y {summary['fichas_con_tvdb_y_temporada']} con TVDB y temporada.",
          '', 'La columna TVDB cuenta fichas vinculadas al ID solicitado. TVDB+T incluye cualquier temporada de esa serie. S01 Sonarr cuenta releases con episodios mapeados a S01. Aptas exige además aprobación, permiso de descarga y ausencia de rechazos. Los datos de catálogo corresponden al último corte, los de Sonarr a la búsqueda original.',
          '', '## Motivos de rechazo','']
    for key,label in [('acierto','Fichas con TVDB / fichas raspadas'),('identificacion_temporada','Fichas con TVDB y temporada / fichas con TVDB')]:
        ratio=summary[key]
        value='sin denominador' if ratio['porcentaje'] is None else f"{ratio['porcentaje']:.2f} %"
        text.insert(2, f"**{label}** · {ratio['numerador']}/{ratio['denominador']} · {value}\n")
    text.insert(2,'Worker drenado.' if summary['worker_drenado'] else 'Corte provisional. Worker pendiente de drenaje.\n')
    forum = summary.get('evidencias_foro', {})
    text[text.index('## Motivos de rechazo'):text.index('## Motivos de rechazo')] = [
        '## Búsqueda y foro (0.6.1)', '',
        f"- Páginas de listado: {summary['paginas_listado']}; consultas que recurrieron al modo amplio: {summary['reservas_amplias']}.",
        f"- Identidad por «Título original» del foro: {summary['identidad_por_titulo_foro']}; por nombre de los vídeos: {summary['identidad_por_archivos']}.",
        f"- Temporada por el árbol de relaciones (foro_secuela_por_bloques): {forum.get('foro_secuela_por_bloques', 0)}.",
        f"- Equivalencias del foro por motivo: {', '.join(f'{k}={v}' for k, v in sorted(forum.items())) or 'ninguna'}.", '']
    text.extend(f'- {message} ({n} releases)' for message,n in reasons.most_common(12))
    if not reasons:
        text.append('Todavía no hay rechazos registrados.')
    text.extend(['','## Series','','| Serie | TVDB | Resultado | Raspadas | TVDB | TVDB+T | Sin TVDB | Releases | S01 Sonarr | Aptas |','|---|---:|---|---:|---:|---:|---:|---:|---:|---:|'])
    for r in reports:
        cols=('serie','tvdb_id','estado','raspadas','vinculadas','tvdb_temporada','sin_tvdb','releases','s01','aptas')
        values=[r.get(k,'—') for k in cols]
        text.append('| '+' | '.join(str(v).replace('|','/') for v in values)+' |')
    text.extend(['','[CSV por serie](series.csv) · [Fichas y rechazos](fichas-por-serie.json) · [SQLite del catálogo](kitsunarr.db) · [Inventario](inventario.json)',''])
    md=out/'informe.md.tmp'
    md.write_text('\n'.join(text),encoding='utf-8')
    md.replace(out/'informe.md')
    return summary

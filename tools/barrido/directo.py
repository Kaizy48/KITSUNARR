"""Barrido serie a serie sin clon de Sonarr: KITSUNARR aislado en 127.0.0.1:4080 y Sonarr real solo en lectura.

Se usa cuando no se pueden abrir los puertos privados del barrido completo. Cada serie se consulta
por Torznab (`tvsearch` con TVDB y S01 cuando existe), igual que una búsqueda de temporada de Sonarr.
Los títulos publicados se contrastan con `GET /api/v3/parse` del Sonarr real; nunca se hace grab,
búsqueda interactiva, alta ni cambio de configuración en Sonarr.
"""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

import httpx
from cryptography.fernet import Fernet

import entorno
from entorno import ROOT, guardar

PORT = 4080
KIT_URL = f'http://127.0.0.1:{PORT}'
TORZNAB_NS = '{http://torznab.com/schemas/2015/feed}'
sys.path.insert(0, str(ROOT))


# ------------------------------------------------------------
# Descifra un secreto Fernet de la base de origen con la clave maestra del usuario.
# Entradas: texto (cifrado o plano) y ruta de secrets.xml. Salida: texto plano.
# Sin efectos; un fallo de descifrado se propaga para no seguir con credenciales vacías.
# La usa: preparar.
# ------------------------------------------------------------
def descifrar(value, source_secrets):
    if value and value.startswith('gAAAA'):
        master = ET.parse(source_secrets).findtext('EncryptionKey')
        return Fernet(master.encode()).decrypt(value.encode()).decode()
    return value


# ------------------------------------------------------------
# Prepara una sola vez el KITSUNARR aislado de la campaña: base vacía con el esquema de producción,
# Sonarr real (URL y clave de la base de origen) y la cookie Union Fansub recifrada con la clave
# propia de la campaña. Entradas: carpeta de salida, base y secrets de origen. Salida: carpeta privada.
# Efectos: fija KITSUNARR_DATA_DIR/SECRETS_DIR/BARRIDO_DIR antes de importar la app y crea `privado/`.
# La variable KITSUNARR_BARRIDO_SONARR_KEY sustituye una clave de Sonarr guardada que ya no sea válida.
# Un fallo borra solo la carpeta privada recién creada. Depende de entorno.guardar y del engine de la app.
# Usa: descifrar. La usa: ejecutar.
# ------------------------------------------------------------
def preparar(out, kits_db, source_secrets):
    import shutil
    private = out / 'privado'
    os.environ.update(KITSUNARR_DATA_DIR=str(private / 'kits'), KITSUNARR_SECRETS_DIR=str(private / 'claves'),
                      KITSUNARR_BARRIDO_DIR=str(out))
    if (private / 'preparado.json').is_file():
        return private
    private.mkdir(exist_ok=False)
    try:
        with closing(sqlite3.connect(kits_db.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute("select name,cookie_string from indexerconfig where identifier='unionfansub' and is_enabled=1").fetchone()
            sonarr = db.execute('select sonarr_url,sonarr_key from systemconfig limit 1').fetchone()
        if not row or not row[1] or not sonarr or not all(sonarr):
            raise RuntimeError('Faltan Union Fansub o Sonarr en la base de origen.')
        cookie = descifrar(row[1], source_secrets)
        sonarr_key = os.environ.get('KITSUNARR_BARRIDO_SONARR_KEY') or descifrar(sonarr[1], source_secrets)
        from core.database.engine import create_db_and_tables
        from core.app.encrypt import encrypt_secret
        create_db_and_tables()
        kits_key = secrets.token_hex(24)
        with closing(sqlite3.connect(private / 'kits' / 'kitsunarr.db')) as db:
            db.execute("insert into systemconfig(id,api_key,internal_url,sonarr_url,sonarr_key,artwork_mode) "
                       "values (1,?,?,?,?,'requests')", (kits_key, KIT_URL, sonarr[0], encrypt_secret(sonarr_key)))
            db.execute("insert into indexerconfig(identifier,name,is_enabled,auth_type,cookie_string,status) "
                       "values ('unionfansub',?,1,'cookie',?,'ok')", (row[0], encrypt_secret(cookie)))
            db.commit()
        guardar(private / 'preparado.json', {'formato': 1, 'modo': 'directo', 'sonarr_url': sonarr[0]})
        guardar(private / 'sonarr.json', {'url': sonarr[0], 'key': sonarr_key})
    except BaseException:
        shutil.rmtree(private)
        raise
    return private


# ------------------------------------------------------------
# Inventario fijo de la biblioteca real (solo GET) con la huella del código, como el barrido completo.
# Entradas: cliente Sonarr. Salida: dict serializable. Sin efectos remotos.
# La usa: ejecutar.
# ------------------------------------------------------------
def inventariar(api):
    import hashlib
    series = api.get('series').raise_for_status().json()
    items = []
    for s in sorted(series, key=lambda s: s['id']):
        aliases = sorted({a['title'] for a in s.get('alternateTitles', []) if a.get('title')})
        items.append(dict(id=s['id'], tvdbId=s['tvdbId'], title=s['title'], aliases=aliases,
                          s01=any(t['seasonNumber'] == 1 for t in s['seasons']), tipo=s['seriesType']))
    fingerprint = hashlib.sha256()
    files = [ROOT / 'main.py', ROOT / 'requirements.lock.txt']
    for folder in ('core', 'services', 'api'):
        files.extend(sorted((ROOT / folder).rglob('*.py')))
    for path in files:
        fingerprint.update(str(path.relative_to(ROOT)).encode() + b'\0' + path.read_bytes() + b'\0')
    return dict(series=items, sonarr=api.get('system/status').raise_for_status().json()['version'],
                kitsunarr=(ROOT / 'VERSION').read_text().strip(), codigo_sha256=fingerprint.hexdigest(), modo='directo')


# ------------------------------------------------------------
# Contrasta un título publicado con el parser real de Sonarr (`GET /api/v3/parse`) y lo convierte
# al formato de decisión que entiende informe.clasificar. `approved` significa aquí "Sonarr lo mapea a
# la serie y solo a S01"; no hay perfiles ni grab. Entradas: cliente, item Torznab. Salida: dict.
# La usa: buscar.
# ------------------------------------------------------------
def parsear(api, item, series_id):
    data = api.get('parse', params={'title': item['title']}).raise_for_status().json()
    parsed = data.get('parsedEpisodeInfo') or {}
    series = data.get('series') or {}
    seasons = sorted({e['seasonNumber'] for e in data.get('episodes') or []})
    mapped = series.get('id') == series_id and seasons == [1]
    return dict(title=item['title'], guid=item['guid'], tvdbId=item['tvdbid'], mappedSeriesId=series.get('id'),
                mappedSeasonNumber=parsed.get('seasonNumber'), fullSeason=parsed.get('fullSeason'),
                seasonNumber=parsed.get('seasonNumber'), absoluteEpisodeNumbers=parsed.get('absoluteEpisodeNumbers'),
                episodeNumbers=parsed.get('episodeNumbers'), temporadasMapeadas=seasons,
                approved=mapped, temporarilyRejected=False, rejected=not mapped, downloadAllowed=mapped,
                rejections=[] if mapped else (['Unable to parse'] if not parsed else ['No mapea solo a S01 de la serie']))


# ------------------------------------------------------------
# Extrae título, GUID local y TVDB declarado de cada item del XML Torznab. Sin red ni efectos.
# La usa: buscar.
# ------------------------------------------------------------
def items_torznab(content):
    import re
    root = ET.fromstring(content)
    if root.tag != 'rss':
        raise RuntimeError('Respuesta Torznab incompatible.')
    result = []
    for item in root.iter('item'):
        attrs = {a.get('name'): a.get('value') for a in item.iter(TORZNAB_NS + 'attr')}
        text = ' '.join(filter(None, [item.findtext('guid'), item.findtext('link')]))
        match = re.search(r'UNF-\d+', text)
        result.append(dict(title=item.findtext('title') or '', guid=match.group() if match else None,
                           tvdbid=attrs.get('tvdbid')))
    return result


# ------------------------------------------------------------
# Espera a que el KITSUNARR aislado no tenga búsquedas, foro, identidad ni normalización pendientes,
# con un límite (None = sin límite). Devuelve True si quedó libre. Solo lee el diagnóstico de sonda.py.
# La usan: buscar, ejecutar.
# ------------------------------------------------------------
def esperar_libre(kits, limit, stop=lambda: False):
    end = time.monotonic() + limit if limit is not None else float('inf')
    idle = 0
    while time.monotonic() < end and not stop():
        busy = kits.get('/__diagnostico/ocupada', timeout=30).raise_for_status().json()
        idle = 0 if busy else idle + 1
        if idle >= 2:
            return True
        time.sleep(3)
    return False


# ------------------------------------------------------------
# Lanza la búsqueda de una serie y guarda su decisión. Una petición Torznab por TVDB (+S01), sin timeout
# de lectura propio salvo el límite por serie; después espera el drenaje hasta ese mismo límite y parsea
# en Sonarr los títulos publicados. Una serie que agota el límite queda marcada como cortada (con páginas
# y fichas vistas); si la corta una pausa pedida por el usuario queda como interrumpida. limit<=0: sin límite.
# Efectos: escribe privado/activa (contexto de trazas de sonda.py) y decisiones/<id>.json.
# Usa: actividad, esperar_libre, items_torznab, parsear. La usa: ejecutar.
# ------------------------------------------------------------
def buscar(s, api, kits, kits_key, out, limit, stop):
    limit = limit if limit and limit > 0 else None
    attempt = uuid.uuid4().hex
    active = out / 'privado' / 'activa'
    active.write_text(attempt)
    started = time.monotonic()
    record = dict(intento=attempt, inicio=datetime.now().astimezone().isoformat(), releases=[], estado='ok', modo='directo')
    params = {'t': 'tvsearch', 'tvdbid': s['tvdbId'], 'apikey': kits_key}
    if s['s01']:
        params['season'] = 1
    else:
        record['estado'] = 'sin S01 · solo worker'
    try:
        try:
            # limit=None: sin límite de lectura (barrido completo); el pacing del tracker sigue igual.
            response = kits.get('api', params=params, timeout=httpx.Timeout(connect=10, read=limit, write=15, pool=10))
            response.raise_for_status()
            items = items_torznab(response.content)
        except httpx.ReadTimeout:
            items = []
            record['estado'] = 'cortada por tiempo'
        libre = esperar_libre(kits, None if limit is None else max(30, limit - (time.monotonic() - started)), stop)
        if not libre and record['estado'] == 'ok':
            record['estado'] = 'interrumpida (pausa)' if stop() else 'cortada por tiempo (drenaje)'
        record['serie'], record['tvdb'] = s['title'], s['tvdbId']
        record.update(actividad(out, attempt))
        record['releases'] = [parsear(api, item, s['id']) for item in items]
        record['segundos'] = round(time.monotonic() - started, 2)
        guardar(out / 'decisiones' / f"{s['id']}.json", record)
    finally:
        active.write_text('')


# ------------------------------------------------------------
# Resume la traza de sonda.py de un intento: páginas de listado, filas, fichas raspadas, desde caché y
# publicadas. Lectura local de trazas/<intento>.jsonl; ausencia devuelve ceros.
# La usan: buscar, registrar_cortadas.
# ------------------------------------------------------------
def actividad(out, attempt):
    summary = dict(paginas=0, filas=0, raspadas=0, cache=0, publicadas=0)
    path = out / 'trazas' / f'{attempt}.jsonl'
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            event, value = json.loads(line)
            if event == 'pagina':
                summary['paginas'] += 1
                summary['filas'] += value[0]
            elif event == 'raspada':
                summary['raspadas'] += 1
            elif event == 'cache':
                summary['cache'] += 1
            elif event == 'publicada':
                summary['publicadas'] += 1
    return summary


# ------------------------------------------------------------
# Escribe cortadas.json/csv con las series cortadas o interrumpidas (motivo, duración, páginas y
# fichas vistas) y añade la sección al informe.md ya generado. Devuelve la lista.
# Usa: actividad. La usa: ejecutar.
# ------------------------------------------------------------
def registrar_cortadas(out):
    import csv
    inventory = {s['id']: s for s in json.loads((out / 'inventario.json').read_text())['series']}
    rows = []
    for path in sorted((out / 'decisiones').glob('*.json')):
        record = json.loads(path.read_text())
        if not record.get('estado', '').startswith(('cortada', 'interrumpida')):
            continue
        series = inventory.get(int(path.stem), {})
        if 'paginas' not in record:
            record.update(actividad(out, record['intento']))
        rows.append(dict(id=int(path.stem), serie=record.get('serie') or series.get('title'),
            tvdb=record.get('tvdb') or series.get('tvdbId'), motivo=record['estado'], segundos=record.get('segundos'),
            paginas=record['paginas'], filas=record['filas'], raspadas=record['raspadas'], cache=record['cache'],
            publicadas=record['publicadas'], releases=len(record.get('releases', []))))
    guardar(out / 'cortadas.json', rows)
    with (out / 'cortadas.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=['id', 'serie', 'tvdb', 'motivo', 'segundos', 'paginas', 'filas',
                                                    'raspadas', 'cache', 'publicadas', 'releases'])
        writer.writeheader()
        writer.writerows(rows)
    report = out / 'informe.md'
    if report.exists():
        lines = ['', '## Consultas cortadas o interrumpidas', '']
        if rows:
            lines += ['| Serie | TVDB | Motivo | Segundos | Páginas | Filas | Raspadas | Caché | Publicadas |',
                      '|---|---:|---|---:|---:|---:|---:|---:|---:|']
            lines += [f"| {r['serie']} | {r['tvdb']} | {r['motivo']} | {r['segundos']} | {r['paginas']} | {r['filas']} | "
                      f"{r['raspadas']} | {r['cache']} | {r['publicadas']} |" for r in rows]
            lines += ['', 'Para repetirlas: borrar su `decisiones/<id>.json` y relanzar con `--reanudar`.']
        else:
            lines.append('Ninguna.')
        report.write_text(report.read_text(encoding='utf-8').rstrip('\n') + '\n' + '\n'.join(lines) + '\n', encoding='utf-8')
    return rows


# ------------------------------------------------------------
# Lanza KITSUNARR aislado (sonda.py) en 127.0.0.1:4080 y recorre la biblioteca pendiente en orden de
# ID, con pausa entre series y reanudación por decisiones guardadas. Ctrl+C pide pausa; la segunda señal
# interrumpe. Al terminar o pausar genera informe y volcado de datos. Depende de entorno/informe/sonda.
# Usa: buscar, entorno_servicio, esperar_libre, inventariar, preparar, registrar_cortadas. La usa: main.
# ------------------------------------------------------------
def ejecutar(out, args):
    if args.sonarr_key:
        os.environ['KITSUNARR_BARRIDO_SONARR_KEY'] = args.sonarr_key
    # Caché en bruto del tracker compartida entre campañas; sonda.py la instala en el KITSUNARR aislado.
    os.environ.update(KITSUNARR_BARRIDO_BRUTO=str(args.bruto_dir.resolve()), KITSUNARR_BARRIDO_BRUTO_MODO=args.bruto)
    private = preparar(out, args.kits_db, args.secreto)
    from informe import generar
    for folder in ('decisiones', 'trazas'):
        (out / folder).mkdir(exist_ok=True)
    (private / 'activa').write_text('')
    with closing(sqlite3.connect(private / 'kits' / 'kitsunarr.db')) as db:
        kits_key = db.execute('select api_key from systemconfig').fetchone()[0]
    sonarr = json.loads((private / 'sonarr.json').read_text())
    stop = False

    # Primera señal: pausa ordenada entre series; segunda: interrupción inmediata reanudable.
    # Manejador de SIGINT/SIGTERM que registra ejecutar; marca la pausa ordenada.
    def detener(signum, frame):
        nonlocal stop
        if stop:
            raise KeyboardInterrupt
        stop = True
        print('Pausa solicitada. Termina la serie en curso.', flush=True)
    signal.signal(signal.SIGINT, detener)
    signal.signal(signal.SIGTERM, detener)
    timeout = httpx.Timeout(connect=10, read=120, write=15, pool=10)
    with ExitStack() as stack:
        log = stack.enter_context((private / 'procesos.log').open('ab'))
        kits = stack.enter_context(httpx.Client(base_url=KIT_URL, timeout=timeout, trust_env=False))
        api = stack.enter_context(httpx.Client(base_url=sonarr['url'].rstrip('/') + '/api/v3/',
                                               headers={'X-Api-Key': sonarr['key']}, timeout=timeout, trust_env=False))
        entorno_servicio(stack, log, kits, kits_key)
        inv = inventariar(api)
        manifest = out / 'inventario.json'
        if manifest.exists():
            previous = json.loads(manifest.read_text())
            if previous['series'] != inv['series'] or previous['sonarr'] != inv['sonarr']:
                raise RuntimeError('La biblioteca de Sonarr cambió. Crea una campaña nueva para comparar.')
            if previous['codigo_sha256'] != inv['codigo_sha256'] and not args.permitir_codigo:
                raise RuntimeError('El código cambió desde el inicio de la campaña. Usa --permitir-codigo o una campaña nueva.')
            inv = previous
        guardar(manifest, inv)
        pending = [s for s in inv['series'] if not (out / 'decisiones' / f"{s['id']}.json").exists()]
        if args.max_series:
            pending = pending[:args.max_series]
        try:
            for n, s in enumerate(pending, 1):
                if stop:
                    break
                if n > 1:
                    for _ in range(args.pausa):
                        if stop:
                            break
                        time.sleep(1)
                print(f"[{n}/{len(pending)}] {s['title']}", flush=True)
                buscar(s, api, kits, kits_key, out, args.limite, lambda: stop)
            if not stop:
                print('Esperando drenaje final…', flush=True)
                if esperar_libre(kits, 1800):
                    guardar(out / 'worker-drenado.json', {'fecha': datetime.now().astimezone().isoformat()})
        finally:
            stats = generar(out)
            cut = registrar_cortadas(out)
            from volcado import volcar
            volcar(out)
            print(f'Consultas cortadas o interrumpidas: {len(cut)} (cortadas.csv)', flush=True)
            print(f"Informe: {out / 'informe.md'} ({stats['finalizadas']}/{stats['total']} series). "
                  f"Acierto {stats['acierto']['porcentaje']} % · temporada {stats['identificacion_temporada']['porcentaje']} %",
                  flush=True)


# ------------------------------------------------------------
# Arranca uvicorn con sonda:observar en el puerto 4080 y espera caps. Reutiliza entorno de barrido.
# La usa: ejecutar.
# ------------------------------------------------------------
def entorno_servicio(stack, log, kits, kits_key):
    from ejecutar import servicio
    servicio(stack, [sys.executable, '-m', 'uvicorn', 'sonda:observar', '--host', '127.0.0.1', '--port', str(PORT),
                     '--no-access-log'], log, kits, 'api', {'t': 'caps', 'apikey': kits_key})


# ------------------------------------------------------------
# Punto de entrada: crea o reanuda una campaña fechada en data/ con lock exclusivo.
# Usa: ejecutar.
# ------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reanudar', type=Path, metavar='CARPETA')
    parser.add_argument('--data', type=Path, default=ROOT / 'data')
    parser.add_argument('--kits-db', type=Path)
    parser.add_argument('--secreto', type=Path, default=ROOT / 'secrets' / 'secrets.xml')
    parser.add_argument('--limite', type=int, default=1200,
                        help='Segundos máximos por serie (búsqueda + drenaje); 0 = sin límite')
    parser.add_argument('--sonarr-key', default=None, help='Clave API de Sonarr (o KITSUNARR_BARRIDO_SONARR_KEY)')
    parser.add_argument('--bruto', choices=('reutilizar', 'grabar', 'no'), default='reutilizar',
                        help='Caché en bruto del tracker: reutilizar (por defecto), grabar (refrescar) o no')
    parser.add_argument('--bruto-dir', type=Path, default=ROOT / 'data' / 'tracker-bruto')
    parser.add_argument('--pausa', type=int, default=20, help='Segundos entre series')
    parser.add_argument('--max-series', type=int, default=0)
    parser.add_argument('--permitir-codigo', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    args.data = args.data.resolve()
    args.kits_db = args.kits_db or args.data / 'kitsunarr.db'
    with (args.data / '.barrido-sonarr.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, 'Ya hay un barrido activo.\n')
        if args.reanudar:
            out = args.reanudar.resolve()
        else:
            prefix = datetime.now().astimezone().strftime('barrido-directo-%Y%m%d-%H%M%S-')
            out = Path(tempfile.mkdtemp(prefix=prefix, dir=args.data))
        print(f'Directorio: {out}', flush=True)
        try:
            ejecutar(out, args)
        except httpx.HTTPError as exc:
            code = getattr(getattr(exc, 'response', None), 'status_code', None)
            parser.exit(1, f'Error de comunicación ({type(exc).__name__}, HTTP {code}). Puedes reanudar.\n')


if __name__ == '__main__':
    main()

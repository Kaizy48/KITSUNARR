"""Barrido local de toda la biblioteca de Sonarr, con un catálogo KITSUNARR aislado."""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

import httpx
from entorno import KIT_PORT, KIT_URL, ROOT, SONARR_URL, guardar, preparar
from informe import evidencia, generar

sys.path.insert(0,str(ROOT))


# Reduce el ReleaseResource a campos diagnósticos; conserva mapeo efectivo y motivos y descarta URLs autenticadas.
def decision(r):
    fields = ('title','approved','temporarilyRejected','rejected','downloadAllowed','tvdbId',
              'mappedSeriesId','mappedSeasonNumber','fullSeason','seasonNumber','absoluteEpisodeNumbers','rejections')
    row = {key:r.get(key) for key in fields}
    row['rejections'] = r.get('rejections') or []
    row['temporadasMapeadas'] = sorted({e['seasonNumber'] for e in r.get('mappedEpisodeInfo') or []})
    match = re.search(r'UNF-\d+', str(r.get('guid'))+' '+str(r.get('downloadUrl')))
    row['guid'] = match.group() if match else None
    return row


# Guarda un inventario fijo de todas las series, incluso sin S01 o con muchos aliases, y la huella del código.
def inventariar(api):
    series = api.get('series').raise_for_status().json()
    items = []
    for s in sorted(series,key=lambda s:s['id']):
        aliases = sorted({a['title'] for a in s.get('alternateTitles',[]) if a.get('title')})
        items.append(dict(id=s['id'], tvdbId=s['tvdbId'], title=s['title'], aliases=aliases,
                          s01=any(t['seasonNumber']==1 for t in s['seasons']), tipo=s['seriesType']))
    fingerprint = hashlib.sha256()
    files=[ROOT/'main.py',ROOT/'requirements.lock.txt']
    for folder in ('core','services','api'):
        files.extend(sorted((ROOT/folder).rglob('*.py')))
    for path in files:
        fingerprint.update(str(path.relative_to(ROOT)).encode()+b'\0'+path.read_bytes()+b'\0')
    return dict(series=items, sonarr=api.get('system/status').raise_for_status().json()['version'],
                kitsunarr=(ROOT/'VERSION').read_text().strip(), codigo_sha256=fingerprint.hexdigest())


# Da de baja solo el hijo propio, esperando su cierre normal antes de forzarlo por fallo al apagar.
def terminar(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# Lanza un servicio privado y verifica su endpoint con la clave generada; un fallo impide iniciar consultas.
def servicio(stack, args, log, client, endpoint, params=None):
    env=dict(os.environ,PYTHONPATH=str(ROOT)+os.pathsep+str(Path(__file__).resolve().parent))
    proc=subprocess.Popen(args,cwd=ROOT,env=env,stdout=log,stderr=log,start_new_session=True)
    stack.callback(terminar,proc)
    for _ in range(120):
        if proc.poll() is not None:
            break
        try:
            if client.get(endpoint,params=params,timeout=2).status_code==200:
                return
        except httpx.TransportError:
            pass
        time.sleep(.5)
    raise RuntimeError('El servicio aislado no pudo arrancar. Consulta privado/procesos.log y verifica los puertos.')


# Conserva la pausa nativa del indexador y verifica que el servicio siga ejecutándose antes de otra búsqueda.
def esperar_indexador(private):
    path = private/'sonarr'/'sonarr.db'
    while True:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            delay=db.execute("select coalesce((julianday(max(DisabledTill))-julianday('now'))*86400,0) from IndexerStatus").fetchone()[0]
        if delay <= 0:
            return
        time.sleep(min(delay+1,30))


# Solicita la búsqueda interactiva normal sin timeout de lectura. Si Sonarr no llama al indexador
# o falta S01 hace una consulta Torznab por ID para poder evaluar el worker de todas las series.
def buscar(s, api, kits, kits_key, out):
    attempt=uuid.uuid4().hex
    active=out/'privado'/'activa'
    active.write_text(attempt)
    started=time.monotonic()
    record=dict(intento=attempt,inicio=datetime.now().astimezone().isoformat(),releases=[],estado='ok')
    try:
        if s['s01']:
            response=api.get('release',params={'seriesId':s['id'],'seasonNumber':1})
            record['http_sonarr'] = response.status_code
            if response.status_code in (400, 404, 422, 500):
                # Una serie puede estar incompleta o tener un episodio ilegible. Mantener
                # el fallo y continuar el diagnóstico del worker por ID si faltó tráfico.
                record['estado'] = f'Sonarr HTTP {response.status_code}'
            else:
                response.raise_for_status()
                record['releases']=[decision(r) for r in response.json()]
        else:
            record['estado']='sin S01 · solo worker'
        _,counts=evidencia(out/'trazas'/f'{attempt}.jsonl')
        if not counts['peticion']:
            if s['s01'] and record['estado']=='ok':
                record['estado']='sin consulta de Sonarr · solo worker'
            response=kits.get('api',params={'t':'tvsearch','tvdbid':s['tvdbId'],'apikey':kits_key})
            response.raise_for_status()
            if ET.fromstring(response.content).tag != 'rss':
                raise RuntimeError('Respuesta Torznab incompatible.')
        record['segundos']=round(time.monotonic()-started,2)
        guardar(out/'decisiones'/f"{s['id']}.json",record)
    finally:
        active.write_text('')


# Ejecuta o reanuda un catálogo aislado. El primer Ctrl+C impide iniciar otra serie y drena el worker.
# Persiste cada decisión antes de avanzar; las incidencias de transporte dejan pendiente el intento para reanudar.
def ejecutar(out, args):
    private=preparar(out,args.sonarr_db,args.kits_db,args.secreto)
    for folder in ('decisiones','trazas'):
        (out/folder).mkdir(exist_ok=True)
    (private/'activa').write_text('')
    with closing(sqlite3.connect(private/'kits'/'kitsunarr.db')) as db:
        kits_key=db.execute('select api_key from systemconfig').fetchone()[0]
    sonarr_key=ET.parse(private/'sonarr'/'config.xml').findtext('ApiKey')
    stop=False
    # La primera señal espera el resultado pendiente; la segunda interrumpe y permite reanudar esa serie.
    def detener(signum,frame):
        nonlocal stop
        if stop:
            raise KeyboardInterrupt
        stop=True
        print('Pausa solicitada. Esperando a que termine la serie y se vacíe el worker.',flush=True)
    signal.signal(signal.SIGINT,detener)
    signal.signal(signal.SIGTERM,detener)
    timeout=httpx.Timeout(connect=10,read=None,write=15,pool=10)
    with ExitStack() as stack:
        log=stack.enter_context((private/'procesos.log').open('ab'))
        kits=stack.enter_context(httpx.Client(base_url=KIT_URL,timeout=timeout,trust_env=False))
        api=stack.enter_context(httpx.Client(base_url=SONARR_URL+'/api/v3/',headers={'X-Api-Key':sonarr_key},timeout=timeout,trust_env=False))
        servicio(stack,[sys.executable,'-m','uvicorn','sonda:observar','--host','127.0.0.1','--port',str(KIT_PORT),
                        '--no-access-log'],log,kits,'api',{'t':'caps','apikey':kits_key})
        servicio(stack,[str(args.sonarr_bin),'-nobrowser','-data='+str(private/'sonarr')],log,api,'system/status')
        inv=inventariar(api)
        manifest=out/'inventario.json'
        if manifest.exists() and json.loads(manifest.read_text())!=inv:
            raise RuntimeError('El inventario o la versión cambió. Crea una ejecución nueva para comparar.')
        guardar(manifest,inv)
        if args.preparar:
            state = kits.get('/__diagnostico/ocupada',timeout=15).raise_for_status().json()
            if not isinstance(state,bool):
                raise RuntimeError('El worker no expone un estado de drenaje válido.')
            print('Instancias e inventario verificados. Series:',len(inv['series']))
            return
        pending=[s for s in inv['series'] if not (out/'decisiones'/f"{s['id']}.json").exists()]
        if pending:
            (out/'worker-drenado.json').unlink(missing_ok=True)
        try:
            for n,s in enumerate(pending,1):
                if n>1 or len(pending)<len(inv['series']):
                    for _ in range(20):
                        if stop:
                            break
                        time.sleep(1)
                if stop:
                    break
                esperar_indexador(private)
                if stop:
                    break
                print(f"[{len(inv['series'])-len(pending)+n}/{len(inv['series'])}] {s['title']}",flush=True)
                buscar(s,api,kits,kits_key,out)
            print('Esperando búsquedas pendientes, foro, identificación y reintentos…',flush=True)
            idle=0
            while idle<2:
                busy=kits.get('/__diagnostico/ocupada',timeout=30).raise_for_status().json()
                idle=0 if busy else idle+1
                if idle<2:
                    time.sleep(2)
            guardar(out/'worker-drenado.json',{'fecha':datetime.now().astimezone().isoformat()})
        finally:
            stats=generar(out)
            print(f"Informe: {out/'informe.md'} ({stats['finalizadas']}/{stats['total']} series).",flush=True)


# Crea un directorio de fecha local con sufijo único dentro de data, o comprueba el de reanudación.
# Un lock entre campañas protege los puertos locales compartidos. Los errores de red nunca imprimen las URLs.
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reanudar',type=Path,metavar='CARPETA')
    parser.add_argument('--preparar',action='store_true',help='Comprobar inventario y terminar antes del barrido')
    parser.add_argument('--data',type=Path,default=Path(os.getenv('KITSUNARR_DATA_DIR',ROOT/'data')))
    parser.add_argument('--kits-db',type=Path,help='Base con el indexador configurado (por defecto data/kitsunarr.db)')
    parser.add_argument('--secreto',type=Path,default=Path(os.getenv('KITSUNARR_SECRETS_DIR',ROOT/'secrets'))/'secrets.xml')
    parser.add_argument('--sonarr-db',type=Path,default=Path('/var/lib/sonarr/sonarr.db'))
    parser.add_argument('--sonarr-bin',type=Path,default=Path('/usr/lib/sonarr/bin/Sonarr'))
    args=parser.parse_args()
    os.umask(0o077)
    args.data=args.data.resolve()
    args.kits_db=args.kits_db or args.data/'kitsunarr.db'
    args.data.mkdir(parents=True,exist_ok=True)
    with (args.data/'.barrido-sonarr.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1,'Ya hay un barrido activo.\n')
        if args.reanudar:
            out=args.reanudar.resolve()
            if not (out/'privado'/'preparado.json').is_file():
                parser.error('La carpeta no contiene una campaña reanudable.')
        else:
            prefix=datetime.now().astimezone().strftime('barrido-sonarr-%Y%m%d-%H%M%S-')
            out=Path(tempfile.mkdtemp(prefix=prefix,dir=args.data))
        print(f'Directorio del diagnóstico: {out}',flush=True)
        try:
            ejecutar(out,args)
        except httpx.HTTPError as exc:
            code=getattr(getattr(exc,'response',None),'status_code',None)
            parser.exit(1,f'Error de comunicación ({type(exc).__name__}, HTTP {code}). Puedes reanudar esta carpeta.\n')


if __name__=='__main__':
    main()

"""Reproduce OFFLINE el worker determinista real sobre las fichas capturadas en una campaña.

Copia la SQLite de catálogo a un directorio temporal, reinicia la identidad automática de todas las
fichas (conservando snapshot del tracker, hipótesis de consulta y evidencias del foro) y ejecuta el
`IdentityRunner` de producción sin IA contra la biblioteca real de Sonarr (solo GET). No consulta el
tracker. Escribe un JSON GUID → {tvdb, temporada, fuente, estado, título} para comparar versiones.

Uso: venv/bin/python tools/barrido/reproducir.py CAMPAÑA/kitsunarr.db salida.json [--guids a,b]
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


# ------------------------------------------------------------
# Adapta la COPIA temporal de una captura antigua al esquema actual del código: añade las columnas
# nullable que el modelo tiene y la copia no (p. ej. capturas tomadas antes de un cambio de
# esquema). Solo trabaja sobre la copia del replay, nunca sobre una base de la aplicación, que
# sigue exigiendo instalación limpia. Una columna obligatoria ausente aborta salvo que el modelo
# declare un valor por defecto escalar: no se inventa valor.
# Usa: SQLModel.metadata (modelos registrados). La usan: preparar e informe.generar.
# ------------------------------------------------------------
def ajustar_esquema(db_path):
    from sqlmodel import SQLModel
    import core.database.models  # noqa: F401  (registra todas las tablas en metadata)
    with closing(sqlite3.connect(db_path)) as db:
        existing = {row[0] for row in db.execute("select name from sqlite_master where type='table'")}
        for table in SQLModel.metadata.sorted_tables:
            if table.name not in existing:
                continue
            present = {row[1] for row in db.execute(f'pragma table_info("{table.name}")')}
            for column in table.columns:
                if column.name in present:
                    continue
                default = getattr(column.default, 'arg', None)
                scalar = isinstance(default, (int, float, str)) and not isinstance(default, bool)
                if not column.nullable and not scalar:
                    raise SystemExit(f'La captura no tiene la columna obligatoria {table.name}.{column.name}.')
                # Una columna obligatoria con valor por defecto escalar declarado se añade con ese valor.
                suffix = f' not null default {default!r}' if not column.nullable else ''
                db.execute(f'alter table "{table.name}" add column "{column.name}" '
                           f'{column.type.compile(dialect=db_dialect())}{suffix}')
        db.commit()


# ------------------------------------------------------------
# Dialecto SQLite de SQLAlchemy para compilar tipos de columna. Sin I/O. La usa: ajustar_esquema.
# ------------------------------------------------------------
def db_dialect():
    from sqlalchemy.dialects import sqlite
    return sqlite.dialect()


# ------------------------------------------------------------
# Prepara la copia temporal: esquema de producción (create_all añade tablas que falten en la copia
# portable), configuración Sonarr cifrada con la clave temporal y reinicio de la identidad automática.
# Entradas: base origen, directorio temporal, URL/clave Sonarr, GUIDs opcionales. Salida: ruta de la copia.
# Efectos: solo en el directorio temporal; fija KITSUNARR_DATA_DIR/SECRETS_DIR antes de importar la app.
# Usa: ajustar_esquema. La usa: main.
# ------------------------------------------------------------
def preparar(source, temp, sonarr_url, sonarr_key, guids):
    data = temp / 'data'
    data.mkdir()
    # Copia consistente aunque el barrido siga escribiendo en el origen (API de backup de SQLite).
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as origin, \
            closing(sqlite3.connect(data / 'kitsunarr.db')) as target:
        origin.backup(target)
    ajustar_esquema(data / 'kitsunarr.db')
    os.environ.update(KITSUNARR_DATA_DIR=str(data), KITSUNARR_SECRETS_DIR=str(temp / 'secrets'))
    from core.database.engine import create_db_and_tables
    from core.app.encrypt import encrypt_secret
    from services.metadata.catalog import connection_token
    create_db_and_tables()
    db_path = data / 'kitsunarr.db'
    with closing(sqlite3.connect(db_path)) as db:
        db.execute('delete from systemconfig')
        db.execute("insert into systemconfig(id,api_key,internal_url,sonarr_url,sonarr_key,artwork_mode) "
                   "values (1,'0000000000000000','http://127.0.0.1:4080',?,?,'requests')",
                   (sonarr_url, encrypt_secret(sonarr_key)))
        db.commit()
    from sqlmodel import Session
    from core.database.engine import engine
    from services.metadata.catalog_store import credentials
    with Session(engine) as session:
        token = connection_token(credentials(session)).hex()
    selection = ' and guid in (%s)' % ','.join('?' * len(guids)) if guids else ''
    with closing(sqlite3.connect(db_path)) as db:
        db.execute('pragma foreign_keys=on')
        db.execute("update torrentcache set identification_status='pending', series_id=NULL, tvdb_id=NULL, "
                   "identification_attempt_count=0, identification_next_retry_at=NULL, "
                   "identity_input_revision=identity_input_revision+1 where identity_source!='manual'" + selection, guids)
        db.execute('delete from torrent_series_candidate')
        # Las evidencias del foro llevan huellas de revisión/catálogo; el runner las recalcula en local.
        db.execute('delete from torrent_forum_evidence')
        # Los maestros conservan IDs y sincronización de otra instancia Sonarr: se borran (cascada a
        # temporadas, episodios y aliases) y el runner los reconstruye desde la biblioteca real.
        db.execute("update torrentcache set series_id=NULL where identity_source!='manual'")
        db.execute('delete from series where id not in (select series_id from torrentcache where series_id is not null)')
        db.execute("update torrent_candidate_pool set rejected='[]', connection=?, input_revision=("
                   "select identity_input_revision from torrentcache t where t.guid=torrent_guid)", (token,))
        if guids:
            db.execute("update torrentcache set identification_status='blocked' where identification_status='pending' "
                       "and guid not in (%s)" % ','.join('?' * len(guids)), guids)
        db.commit()
    return db_path


# ------------------------------------------------------------
# Ejecuta lotes del runner real, con revalidate_derived antes de cada uno como worker_loop, hasta vaciar pendientes (sin IA ni foro remoto) y devuelve la
# proyección pública por GUID. Cierra el engine al terminar. Depende de SonarrCatalog/IdentityRunner.
# La usa: main.
# ------------------------------------------------------------
async def reproducir():
    from core.database.engine import engine
    from services.metadata.catalog import SonarrCatalog
    from services.metadata.identity_runner import IdentityRunner
    catalog = SonarrCatalog(engine)
    runner = IdentityRunner(catalog)
    total = 0
    from services.metadata.catalog import database_call
    from services.metadata.forum_resolution import revalidate_derived
    while True:
        # Igual que worker_loop: revalida procedencias del foro antes de cada lote.
        await database_call(revalidate_derived, engine)
        result = await runner.process(identify=True)
        total += result['processed'] + result['skipped'] + result['failed']
        print(f'  lote {result} · acumulado {total}', flush=True)
        if not any(result.values()):
            break
    from informe import proyecciones
    from core.database.engine import engine as eng
    path = Path(os.environ['KITSUNARR_DATA_DIR']) / 'kitsunarr.db'
    eng.dispose()
    return proyecciones(path)


# ------------------------------------------------------------
# CLI: prepara, reproduce y guarda el resultado (y opcionalmente la SQLite final y el log completo,
# con sus rotaciones, con --db-salida);
# el directorio temporal se borra siempre.
# Usa: preparar, reproducir.
# ------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('origen', type=Path)
    parser.add_argument('salida', type=Path)
    parser.add_argument('--sonarr-url', default='http://localhost:8989')
    parser.add_argument('--sonarr-key', default=os.environ.get('KITSUNARR_BARRIDO_SONARR_KEY'))
    parser.add_argument('--guids', default='')
    parser.add_argument('--db-salida', type=Path, help='Conserva aquí la SQLite resultante para analizarla')
    args = parser.parse_args()
    if not args.sonarr_key:
        parser.error('Falta la clave de Sonarr (--sonarr-key o KITSUNARR_BARRIDO_SONARR_KEY).')
    guids = [g for g in args.guids.split(',') if g]
    temp = Path(tempfile.mkdtemp(prefix='kits-reproducir-'))
    try:
        preparar(args.origen.resolve(), temp, args.sonarr_url, args.sonarr_key, guids)
        result = asyncio.run(reproducir())
        if args.db_salida:
            shutil.copy2(temp / 'data' / 'kitsunarr.db', args.db_salida)
            # El log rota (kitsunarr.log.N): se concatena del más antiguo al más reciente.
            logs = sorted((temp / 'data').glob('kitsunarr.log.*'), key=lambda p: -int(p.suffix[1:]))
            with args.db_salida.with_suffix('.log').open('wb') as joined:
                for part in [*logs, temp / 'data' / 'kitsunarr.log']:
                    if part.exists():
                        joined.write(part.read_bytes())
        args.salida.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding='utf-8')
        linked = [r for r in result.values() if r['tvdb']]
        print(f'Fichas {len(result)} · con TVDB {len(linked)} · con temporada {sum(r["temporada"] >= 0 for r in linked)}')
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == '__main__':
    main()

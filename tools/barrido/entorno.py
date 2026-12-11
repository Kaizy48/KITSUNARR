"""Prepara dos instancias de diagnóstico locales a partir de catálogos SQLite."""
import json
import os
import secrets
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[2]
KIT_PORT = 24081
SONARR_PORT = 24989
KIT_URL = f'http://127.0.0.1:{KIT_PORT}'
SONARR_URL = f'http://127.0.0.1:{SONARR_PORT}'
SONARR_TABLES = (
    'VersionInfo', 'Series', 'Episodes', 'EpisodeFiles', 'SceneMappings',
    'QualityProfiles', 'QualityDefinitions', 'ReleaseProfiles', 'CustomFormats',
    'DelayProfiles', 'ScheduledTasks', 'Tags', 'RootFolders', 'NamingConfig', 'Blocklist',
)
CATALOG_TABLES = (
    'series', 'season', 'episode', 'series_season_alias', 'torrentcache',
    'torrent_candidate_pool', 'torrent_series_candidate', 'torrent_forum_evidence',
)


# Escribe JSON con reemplazo atómico en el directorio del destino; los errores de disco se propagan.
def guardar(path, value):
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


# Copia esquema y tablas permitidas desde una única transacción de lectura WAL.
# Las columnas de URL local de descarga se regeneran al servir Torznab. El destino debe ser nuevo.
def copiar_tablas(source, destination, tables):
    if destination.exists() or not source.is_file():
        raise RuntimeError('Revisa las rutas de la base de origen y de la copia nueva.')
    with closing(sqlite3.connect(destination.as_uri(), uri=True)) as db:
        db.execute('attach database ? as origen', (source.resolve().as_uri() + '?mode=ro',))
        db.execute('begin')
        for kind in ('table', 'index'):
            ddl = db.execute("select sql from origen.sqlite_master where type=? and sql is not null "
                             "and name not like 'sqlite_%'", (kind,)).fetchall()
            for statement, in ddl:
                db.execute(statement)
            if kind == 'table':
                for name in tables:
                    columns = [r[1] for r in db.execute(f'pragma table_info({name})')]
                    fields = ','.join('NULL' if (name, col) == ('torrentcache', 'download_url')
                                      else f'"{col}"' for col in columns)
                    db.execute(f'insert into {name} select {fields} from origen.{name}')
        if db.execute('pragma main.integrity_check').fetchone() != ('ok',) or db.execute('pragma main.foreign_key_check').fetchone():
            raise RuntimeError('La copia SQLite no ha superado las comprobaciones de integridad.')
        db.commit()


# Lee exclusivamente el Torznab de KITSUNARR; preserva sus restricciones y configura el clon de Sonarr.
# Usa claves propias, almacenamiento de prueba y rutas privadas. Sin clientes de descarga o RSS.
def preparar_sonarr(private, source, sonarr_key, kits_key):
    folder = private / 'sonarr'
    folder.mkdir()
    media = private / 'biblioteca'
    media.mkdir()
    xml = ET.Element('Config')
    settings = dict(BindAddress='127.0.0.1', Port=str(SONARR_PORT), EnableSsl='False',
                    LaunchBrowser='False', ApiKey=sonarr_key, AuthenticationMethod='Forms',
                    AuthenticationRequired='Enabled', UpdateAutomatically='False', AnalyticsEnabled='False',
                    InstanceName='SonarrDiagnostico', LogLevel='Info', ConsoleLogLevel='Warn')
    for field, value in settings.items():
        ET.SubElement(xml, field).text = value
    ET.ElementTree(xml).write(folder / 'config.xml')
    dest = folder / 'sonarr.db'
    copiar_tablas(source, dest, SONARR_TABLES)
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as src:
        src.row_factory = sqlite3.Row
        original = src.execute("select * from Indexers where Implementation='Torznab' and upper(Name)='KITSUNARR'").fetchone()
        if original is None:
            raise RuntimeError('El Sonarr de origen necesita el indexador Torznab KITSUNARR.')
        indexer = dict(original)
    config = json.loads(indexer['Settings'])
    config.update(baseUrl=KIT_URL, apiPath='/api', apiKey=kits_key)
    indexer.update(Settings=json.dumps(config), EnableRss=0, EnableAutomaticSearch=0, EnableInteractiveSearch=1, DownloadClientId=0)
    with closing(sqlite3.connect(dest)) as db:
        db.execute('update Series set Path=? || Id', (str(media)+'/serie-',))
        db.execute('update RootFolders set Path=? || Id', (str(media)+'/raiz-',))
        db.execute("update ScheduledTasks set LastExecution='2099-01-01 00:00:00',LastStartTime='2099-01-01 00:00:00'")
        fields = ','.join(f'"{col}"' for col in indexer)
        placeholders = ','.join('?' for _ in indexer)
        db.execute(f'insert into Indexers ({fields}) values ({placeholders})', tuple(indexer.values()))
        db.commit()


# Crea la base vacía con el esquema de producción y recifra la cookie habilitada para la prueba.
# Las claves reales de Sonarr y los datos de qBittorrent, IA y administración quedan en origen.
def preparar_kitsunarr(private, source, source_secrets, sonarr_key, kits_key):
    from core.database.engine import create_db_and_tables
    from core.app.encrypt import encrypt_secret
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        row = db.execute("select name,cookie_string from indexerconfig where identifier='unionfansub' and is_enabled=1").fetchone()
    if not row or not row[1]:
        raise RuntimeError('Falta la cookie de un indexador Union Fansub habilitado en KITSUNARR.')
    cookie = row[1]
    if cookie.startswith('gAAAA'):
        master = ET.parse(source_secrets).findtext('EncryptionKey')
        cookie = Fernet(master.encode()).decrypt(cookie.encode()).decode()
    create_db_and_tables()
    with closing(sqlite3.connect(private / 'kits' / 'kitsunarr.db')) as db:
        db.execute("insert into systemconfig(id,api_key,internal_url,sonarr_url,sonarr_key,artwork_mode) "
                   "values (1,?,?,?,?,'requests')", (kits_key, KIT_URL, SONARR_URL, encrypt_secret(sonarr_key)))
        db.execute("insert into indexerconfig(identifier,name,is_enabled,auth_type,cookie_string,status) "
                   "values ('unionfansub',?,1,'cookie',?,'ok')", (row[0], encrypt_secret(cookie)))
        db.commit()


# Contrasta la copia de la biblioteca con el Sonarr configurado, usando su clave solo en cabecera.
# Un origen distinto o una biblioteca modificada durante la copia detiene la preparación.
def validar_biblioteca(private, source, source_secrets):
    from services.arr.sonarr_client import normalize_sonarr_url
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        row = db.execute('select sonarr_url,sonarr_key from systemconfig limit 1').fetchone()
    if not row or not all(row):
        raise RuntimeError('Guarda la URL y la clave de Sonarr en KITSUNARR antes del barrido.')
    url, key = row
    if key.startswith('gAAAA'):
        master = ET.parse(source_secrets).findtext('EncryptionKey')
        key = Fernet(master.encode()).decrypt(key.encode()).decode()
    with httpx.Client(timeout=30,trust_env=False,follow_redirects=False) as api:
        items = api.get(normalize_sonarr_url(url)+'/api/v3/series', headers={'X-Api-Key':key}).raise_for_status().json()
    with closing(sqlite3.connect(private/'sonarr'/'sonarr.db')) as db:
        actual = set(db.execute('select Id,TvdbId from Series'))
    if actual != {(s['id'],s['tvdbId']) for s in items}:
        raise RuntimeError('La copia SQLite de Sonarr difiere de la biblioteca consultada por API.')


# Genera los recursos privados una sola vez. Un fallo deja el catálogo anterior accesible
# y limpia únicamente el directorio privado recién creado. Los módulos de producción leen su ruta al importar.
def preparar(out, sonarr_db, kits_db, source_secrets):
    import shutil
    private = out / 'privado'
    os.environ.update(KITSUNARR_DATA_DIR=str(private/'kits'), KITSUNARR_SECRETS_DIR=str(private/'claves'),
                      KITSUNARR_BARRIDO_DIR=str(out))
    if (private/'preparado.json').is_file():
        return private
    private.mkdir(exist_ok=False)
    try:
        key = secrets.token_hex(16)
        local = secrets.token_hex(24)
        preparar_sonarr(private, sonarr_db, key, local)
        validar_biblioteca(private, kits_db, source_secrets)
        preparar_kitsunarr(private, kits_db, source_secrets, key, local)
        guardar(private/'preparado.json', {'formato':1})
    except BaseException:
        shutil.rmtree(private)
        raise
    return private

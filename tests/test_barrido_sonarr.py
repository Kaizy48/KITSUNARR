"""Contratos del diagnóstico local, sin tráfico a ningún servicio externo."""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from sqlmodel import Session, SQLModel
from core.database.connection import create_sqlite_engine
from core.database.models import Series, SystemConfig, TorrentCache

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1]/'tools'/'barrido'), *sys.path]):
    import ejecutar
    import informe


class BarridoTests(unittest.TestCase):
    # Reproduce un catálogo frío más un detalle sin persistir y GUID repetidos. Comprueba
    # ambas tasas, S00, la copia portable y que los rechazos no inflen las aprobaciones.
    def test_metricas_y_copia(self):
        with tempfile.TemporaryDirectory() as folder:
            out=Path(folder)
            for d in ('privado/kits','trazas','decisiones'):
                (out/d).mkdir(parents=True)
            case=dict(id=7,tvdbId=42,title='Ejemplo',aliases=[],s01=True)
            (out/'inventario.json').write_text(json.dumps({'series':[case]}))
            engine=create_sqlite_engine(out/'privado/kits/kitsunarr.db')
            SQLModel.metadata.create_all(engine)
            with Session(engine) as db:
                s=Series(id=1,tvdb_id=42,title='Ejemplo',origin='sonarr_library',sonarr_series_id=7,
                         in_sonarr_library=True,identity_verified_at=datetime.now())
                db.add(s)
                db.flush()
                for i in range(3):
                    db.add(TorrentCache(guid=f'UNF-{i}',original_title='Ejemplo',enriched_title='Ejemplo',
                        identification_status='ready' if i<2 else 'blocked',series_id=1 if i<2 else None,
                        normalization_status='ready',parsed_season=0 if i==0 else -1))
                db.add(SystemConfig(api_key='test-local'))
                db.commit()
            engine.dispose()
            trace=out/'trazas/a.jsonl'
            trace.write_text(''.join(json.dumps(['raspada',g])+'\n' for g in ['UNF-0','UNF-0','UNF-1','UNF-2','UNF-3']))
            accepted=dict(guid='UNF-1',mappedSeriesId=7,mappedSeasonNumber=1,temporadasMapeadas=[1],
                          approved=True,rejected=False,temporarilyRejected=False,downloadAllowed=True,rejections=[])
            result=dict(estado='ok',segundos=1,intento='a',releases=[accepted,dict(accepted,rejections=['motivo'])])
            (out/'decisiones/7.json').write_text(json.dumps(result))
            stats=informe.generar(out)
            self.assertEqual(stats['acierto'],dict(numerador=2,denominador=4,porcentaje=50.0))
            self.assertEqual(stats['identificacion_temporada'],dict(numerador=1,denominador=2,porcentaje=50.0))
            self.assertEqual(stats['series_con_apta'],1)
            self.assertFalse(stats['worker_drenado'])
            with closing(sqlite3.connect(out/'kitsunarr.db')) as db:
                self.assertEqual(db.execute('select count(*) from systemconfig').fetchone(),(0,))

    # Una serie con muchos aliases debe entrar. Valida que los campos autenticados de una
    # release se descarten y que una serie sin S01 reciba la búsqueda Torznab por ID.
    def test_inventario_y_consulta_sin_temporada(self):
        seen=[]
        # Simula las dos APIs de lectura y registra método y parámetros para comprobar el contrato.
        def responder(request):
            seen.append(request)
            if request.url.path=='/series':
                return httpx.Response(200,json=[dict(id=7,tvdbId=42,title='Ejemplo',seriesType='anime',
                    seasons=[],alternateTitles=[{'title':str(i)} for i in range(15)])])
            if request.url.path=='/system/status':
                return httpx.Response(200,json={'version':'test'})
            return httpx.Response(200,content='<rss/>')
        with tempfile.TemporaryDirectory() as folder, httpx.Client(transport=httpx.MockTransport(responder),base_url='http://test') as api:
            out=Path(folder)
            for d in ('privado','trazas','decisiones'):
                (out/d).mkdir()
            series=ejecutar.inventariar(api)['series'][0]
            self.assertEqual(len(series['aliases']),15)
            ejecutar.buscar(series,api,api,'local',out)
            self.assertEqual(seen[-1].url.params['tvdbid'],'42')
            self.assertTrue(all(r.method=='GET' for r in seen))
            self.assertEqual(json.loads((out/'decisiones/7.json').read_text())['estado'],'sin S01 · solo worker')
            release=ejecutar.decision({'downloadUrl':'http://test/UNF-1?apikey=privada'})
            self.assertEqual(release['guid'],'UNF-1')
            self.assertNotIn('privada',json.dumps(release))

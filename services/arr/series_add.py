"""Alta Sonarr explícita: opciones vivas, validación y un único POST sin retries."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from services.arr.sonarr_client import SonarrClient, SonarrError

_V3_MONITORING = ('all', 'future', 'missing', 'existing', 'firstSeason', 'lastSeason', 'none')
_V4_MONITORING = ('all', 'future', 'missing', 'existing', 'recent', 'pilot', 'firstSeason',
                  'lastSeason', 'monitorSpecials', 'unmonitorSpecials', 'none')
TagId = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]


class AddSeriesForm(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    root_folder_id: int = Field(gt=0)
    quality_profile_id: int = Field(gt=0)
    language_profile_id: int | None = Field(default=None, gt=0)
    monitor: Literal['all', 'future', 'missing', 'existing', 'recent', 'pilot', 'firstSeason',
                     'lastSeason', 'monitorSpecials', 'unmonitorSpecials', 'none'] = 'none'
    series_type: Literal['anime', 'standard', 'daily'] = 'anime'
    season_folder: StrictBool = True
    search_missing: StrictBool = False
    search_cutoff: StrictBool = False
    tags: list[TagId] = Field(default_factory=list, max_length=100)
    confirmed: Literal[True]


# ------------------------------------------------------------
# Reduce opciones remotas a ID/nombre/path para la sesión privada. Rechaza
# respuestas malformadas/duplicadas y limita mil opciones sin revelar payloads.
# Root paths solo se muestran a admin; no se aceptan rutas libres del navegador.
# ------------------------------------------------------------
def options_rows(rows, field):
    if not isinstance(rows, list) or len(rows) > 1000:
        raise SonarrError('protocol')
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0 or row['id'] in seen or not isinstance(row.get(field), str) or not 1 <= len(row[field]) <= 2048:
            raise SonarrError('protocol')
        seen.add(row['id']); result.append({'id': row['id'], field: row[field]})
    return result


class SeriesAddClient(SonarrClient):
    # ------------------------------------------------------------
    # Opciones actuales Sonarr, sin escribir. V3 requiere idioma y la lista
    # compatible de monitorización. Las etiquetas son las existentes en Sonarr.
    # ------------------------------------------------------------
    async def options(self):
        status = await self.get_status()
        v3 = status.version.startswith('3.')
        return {'roots': options_rows(await self._json('rootfolder'), 'path'),
                'profiles': options_rows(await self._json('qualityprofile'), 'name'),
                'languages': options_rows(await self._json('languageprofile'), 'name') if v3 else [],
                'tags': options_rows(await self._json('tag'), 'label'),
                'monitoring': _V3_MONITORING if v3 else _V4_MONITORING,
                'default_monitor': 'none' if v3 else 'all'}

    # ------------------------------------------------------------
    # Alta confirmada: comprueba duplicado, opciones y lookup exacto antes del
    # único POST. Revalida tags/monitor y no acepta title/path/URL
    # del navegador. Comprueba ID externo tras acuse; timeout es ambiguo y jamás
    # se reintenta aquí. Repetir comprueba biblioteca antes de escribir de nuevo.
    # ------------------------------------------------------------
    async def add(self, tvdb_id, form):
        existing = await self.get_series_by_tvdb_id(tvdb_id)
        if existing:
            return {'success': True, 'already_exists': True, 'sonarr_id': existing.series.sonarr_series_id}
        options = await self.options()
        root = next((row['path'] for row in options['roots'] if row['id'] == form.root_folder_id), None)
        if (root is None or form.quality_profile_id not in {r['id'] for r in options['profiles']}
                or options['languages'] and form.language_profile_id not in {r['id'] for r in options['languages']}
                or form.monitor not in options['monitoring']
                or not set(form.tags).issubset(tag['id'] for tag in options['tags'])):
            raise SonarrError('configuration')
        lookup = await self.lookup_series(f'tvdb:{tvdb_id}')
        exact = [row for row in lookup if row.series.tvdb_id == tvdb_id]
        if len(exact) != 1:
            raise SonarrError('not_found')
        payload = {'title': exact[0].series.title, 'tvdbId': tvdb_id,
            'rootFolderPath': root, 'qualityProfileId': form.quality_profile_id,
            'monitored': form.monitor != 'none', 'seriesType': form.series_type,
            'seasonFolder': form.season_folder,
            'addOptions': {'monitor': form.monitor, 'searchForMissingEpisodes': form.search_missing,
                           'searchForCutoffUnmetEpisodes': form.search_cutoff}}
        if form.tags:
            payload['tags'] = list(dict.fromkeys(form.tags))
        if options['languages']:
            payload['languageProfileId'] = form.language_profile_id
        result = await self._json('series', method='POST', payload=payload)
        if not isinstance(result, dict) or result.get('tvdbId') != tvdb_id or type(result.get('id')) is not int or result['id'] <= 0:
            raise SonarrError('protocol')
        verified = await self.get_series(result['id'])
        if verified.series.tvdb_id != tvdb_id:
            raise SonarrError('protocol')
        return {'success': True, 'already_exists': False, 'sonarr_id': result['id']}

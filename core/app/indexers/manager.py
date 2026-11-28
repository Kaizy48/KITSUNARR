from typing import Dict, Optional
from core.app.indexers.base import BaseIndexer
from core.app.indexers.unionfansub import UnionFansubIndexer

# ------------------------------------------------------------
# Registro central de indexadores disponibles en Kitsunarr. Permite
# localizar el scraper correcto por identificador desde UI, Torznab
# y descargas.
# ------------------------------------------------------------
class IndexerManager:
    # ------------------------------------------------------------
    # Sin argumentos: crea el diccionario de instancias y llama a
    # _register_built_in_indexers. No consulta trackers ni carga plugins
    # externos. El registro se reutiliza al resolver búsquedas, login y
    # descargas.
    # ------------------------------------------------------------
    def __init__(self):
        self._indexers: Dict[str, BaseIndexer] = {}
        self._register_built_in_indexers()

    # ------------------------------------------------------------
    # Instancia UnionFansubIndexer y la almacena por su propiedad identifier en
    # el registro propio. No hace login ni llamadas HTTP; no devuelve valor.
    # get_indexer reutiliza la misma instancia.
    # ------------------------------------------------------------
    def _register_built_in_indexers(self):
        uf_indexer = UnionFansubIndexer()
        self._indexers[uf_indexer.identifier] = uf_indexer

    # ------------------------------------------------------------
    # Recibe clave estable y devuelve la instancia ya registrada o None si no
    # está implementada. Solo lee el diccionario propio, sin login, HTTP ni
    # creación de plugins; búsquedas, test y descargas reutilizan esa instancia.
    # ------------------------------------------------------------
    def get_indexer(self, identifier: str) -> Optional[BaseIndexer]:
        return self._indexers.get(identifier)

indexer_manager = IndexerManager()

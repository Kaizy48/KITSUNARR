from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional


class IndexerSearchError(RuntimeError):
    """Fallo de búsqueda sin cuerpo remoto ni credenciales."""


class IndexerResultError(IndexerSearchError):
    """El consumidor no pudo confirmar una ficha obtenida; conservar parciales."""


class SearchResults(list):
    # ------------------------------------------------------------
    # Lista compatible con callers legacy, con indicador explícito de parcial.
    # No retiene clientes/tareas ni hace I/O. Caller delimita vida por presupuesto
    # operativo; en modo progresivo aporta solo referencias GUID tras guardar.
    # ------------------------------------------------------------
    def __init__(self, rows=(), *, partial=False):
        super().__init__(rows)
        self.partial = bool(partial)

# ------------------------------------------------------------
# Contrato común que todos los indexadores de Kitsunarr deben cumplir
# para que búsquedas, login, portadas y descargas funcionen de forma
# uniforme desde la aplicación.
# ------------------------------------------------------------
class BaseIndexer(ABC):
    # ------------------------------------------------------------
    # Contrato abstracto sin entradas: cada implementación devuelve su clave
    # estable de registro como str. No hay implementación base ni I/O;
    # IndexerManager y los endpoints dependen de esa clave.
    # ------------------------------------------------------------
    @property
    @abstractmethod
    def identifier(self) -> str:
        pass

    # ------------------------------------------------------------
    # Contrato abstracto sin entradas: cada implementación devuelve un nombre de
    # presentación como str. No hay implementación base ni I/O; el nombre no
    # sustituye a identifier en rutas o configuración.
    # ------------------------------------------------------------
    @property
    @abstractmethod
    def name(self) -> str:
        pass

    # ------------------------------------------------------------
    # Contrato abstracto async: recibe usuario/contraseña y la implementación
    # devuelve cookie de sesión o None si no autentica. La clase base no realiza
    # HTTP ni guarda credenciales; el adaptador implementa destinos, cierre de
    # cliente y errores seguros.
    # ------------------------------------------------------------
    @abstractmethod
    async def login(self, username: str, password: str) -> Optional[str]:
        pass

    # ------------------------------------------------------------
    # Contrato async que recibe la cookie y devuelve si permite acceder al
    # tracker. El implementador controla el cliente HTTP, cierre y diagnóstico;
    # el método base no ejecuta peticiones ni modifica credenciales.
    # ------------------------------------------------------------
    @abstractmethod
    async def test_connection(self, cookie_string: str) -> bool:
        pass

    # ------------------------------------------------------------
    # Contrato abstracto async: recibe consulta/cookie y la implementación
    # devuelve una lista de payloads para ingestión/Torznab. No hay búsqueda base
    # ni decisiones de identidad; el adaptador administra HTTP, recursos y
    # parcialidad/errores.
    # ------------------------------------------------------------
    @abstractmethod
    async def search(self, query: str, cookie_string: str) -> List[Dict[str, Any]]:
        pass

    # ------------------------------------------------------------
    # Contrato abstracto async: recibe URL de ficha y cookie y la implementación
    # devuelve URL de portada o None. La base no hace red ni descarga binarios;
    # el adaptador valida origen y estructura, mientras el resolvedor de arte
    # gestiona presentación/caché.
    # ------------------------------------------------------------
    @abstractmethod
    async def get_poster(self, url: str, cookie_string: str) -> Optional[str]:
        pass

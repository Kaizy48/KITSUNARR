# Verificación del guardado progresivo de fichas

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Funcionamiento

Las búsquedas nativas procesan cada página hasta su entrega: listado, prefiltro,
caché/details, callback de persistencia y aviso al worker. Torznab y WebUI
confirman una transacción por ficha. Un fallo posterior conserva los commits y
los resultados disponibles como parciales; fallo total no aparenta éxito vacío.

La exclusión por GUID/DB cubre lectura de caché, HTTP y callback. Son32locks y
64callers máximos por proceso/event loop, sin tareas propias ni historial por ID.
Los GUIDs ya entregados por un alias se omiten en los siguientes. Consultas
distintas conservan sus respectivas hipótesis aun compartiendo el raspado.

El worker empieza con cualquier número de pendientes, sin esperar50. La respuesta
relee las identidades para observar las que terminaron durante la búsqueda. No
garantiza identificación en la primera respuesta ni añade una espera para lograrla.

## Pruebas automatizadas

`tests/test_progressive_ingestion.py` usa SQLite/FKs temporal, parser real sobre
fixture anonimizada y HTTP simulado. Verifica:

- Torznab y WebUI confirman/avisan antes de abrir la página siguiente.
- Fallo de esa página conserva el primer resultado y marca parcial.
- Dos aliases solo obtienen una vez details de una ficha fría.
- Búsquedas concurrentes comparten details y guardan ambas recomendaciones.
- Fallos HTTP o de persistencia no se marcan entregados; se pueden reintentar.
- Cancelar al dueño libera la exclusión; saturación64 y limpieza se comprueban.
- Cache hit conserva fecha y ready; relectura no resucita borrados.
- Worker real con Sonarr simulado identifica durante el raspado y el XML final
  incluye el TVDB recién confirmado.

Las pruebas existentes cubren además cancelación durante SQL con drenaje,
recomendación nueva→pending, preservación ready/manual, frescura y backoff.

Suite global575/575 correcta; nueve casos nuevos. SQLite/secretos temporales,
sockets bloqueados y ResourceWarning como error. AST válido en126 archivos
Python y `git diff --check` limpio. README intacto, sin cambios de esquema.

## Contraste con Sonarr real

Sonarr4.0.20.3014, biblioteca de8series, TVDB355966. SQLite/secretos temporales
propios; exclusivamente GET reales de biblioteca/ficha/episodios. Tracker
simulado con dos páginas y details de fixture; sin acceder al tracker privado.

La segunda página esperó a que el worker confirmara la primera ficha con
metadatos/episodios reales. HTTP200, TVDB355966 en el XML. Segundo request
reutilizó caché: un único details entre ambas búsquedas. Integridad SQLite `ok`,
cero errores FK y hash de la DB original intacto. Sin altas, grabs, IA ni qB.

El descubrimiento de candidatos se controló en el arnés tomando un candidato
de la biblioteca real, para acotar esta prueba al guardado/worker/confirmación.
No acredita aún la futura sustitución global del lookup por biblioteca.

## Límites de esta fase

La continuidad después de responder se añadió con
[búsqueda supervisada](verification-supervised-search.md); los recortes de aliases,
páginas y resultados se retiraron en [recorrido completo](verification-complete-search.md).
No cambia todavía
el origen de candidatos, el comparador, el máximo de selecciones o el nombre
publicado. Esos cambios requieren las siguientes fases del flujo.

## Referencias

- [asyncio.Lock 3.12](https://docs.python.org/3.12/library/asyncio-sync.html#asyncio.Lock).
- [Sesiones SQLAlchemy2](https://docs.sqlalchemy.org/en/20/orm/session_basics.html).
- [Flujo de búsqueda](../../search/torznab.md) y [worker](../../Sonarr/identification.md).

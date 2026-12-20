"""Construcción explícita de engines SQLite sin abrir archivos al importar."""

from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import Engine, URL
from sqlmodel import create_engine


# ------------------------------------------------------------
# Activa FKs en cada conexión física recibida de SQLAlchemy; devuelve None.
# Cierra el cursor incluso ante error y restaura autocommit si el driver lo
# ofrece. Solo modifica esa conexión SQLite; no abre archivos ni hace red.
# ------------------------------------------------------------
def _enable_foreign_keys(dbapi_connection, connection_record) -> None:
    has_autocommit = hasattr(dbapi_connection, "autocommit")
    previous = dbapi_connection.autocommit if has_autocommit else None
    if has_autocommit:
        dbapi_connection.autocommit = True
    try:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()
    finally:
        if has_autocommit:
            dbapi_connection.autocommit = previous


# ------------------------------------------------------------
# Recibe ruta SQLite y política de claves foráneas; devuelve engine lazy con
# timeout 20s y check_same_thread=False. No crea carpetas ni esquema. Cuando
# enforce_foreign_keys es True registra _enable_foreign_keys en cada conexión; el
# caller cierra sesiones y dispone el engine. Los errores SQLAlchemy se propagan.
# ------------------------------------------------------------
def create_sqlite_engine(database: str | Path, *, enforce_foreign_keys: bool = True) -> Engine:
    result = create_engine(
        URL.create("sqlite", database=str(database)),
        echo=False,
        connect_args={"check_same_thread": False, "timeout": 20.0},
    )
    if enforce_foreign_keys:
        event.listen(result, "connect", _enable_foreign_keys)
    return result

import os
from dotenv import load_dotenv
from sqlmodel import SQLModel

from core.database import models
from core.database.connection import create_sqlite_engine

load_dotenv()

DATA_DIR = os.getenv("KITSUNARR_DATA_DIR", "data")
os.makedirs(DATA_DIR, exist_ok=True)

sqlite_file_name = os.path.join(DATA_DIR, "kitsunarr.db")

# Integridad relacional obligatoria en cada conexión del runtime.
engine = create_sqlite_engine(sqlite_file_name)

# ------------------------------------------------------------
# Crea tablas ausentes del esquema registrado por models y activa WAL sobre
# el engine runtime; no altera columnas existentes ni migra bases históricas.
# Sin parámetros/retorno ni red. Cierra conexión de PRAGMA al salir y propaga
# errores SQL al lifecycle; la creación completa requiere instalación limpia.
# ------------------------------------------------------------
def create_db_and_tables():
    SQLModel.metadata.create_all(engine)
    with engine.connect() as con:
        con.exec_driver_sql("PRAGMA journal_mode=WAL;")

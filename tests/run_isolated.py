"""Ejecuta unittest con datos temporales y conexiones de red bloqueadas."""

import logging
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings


# ------------------------------------------------------------
# Configura aislamiento ANTES de importar la aplicación y descubrir tests.
# Sin argumentos ejecuta tests/; admite nombres unittest para baterías dirigidas.
# Bloquea sockets salientes y trata ResourceWarning como error. Finally cierra
# engine/logs antes de retirar directorios, y restaura variables del proceso.
# Devuelve 0 si la suite pasa y 1 si falla; no toca datos/secretos reales ni consulta servicios externos.
# ------------------------------------------------------------
def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / 'tests'))
    previous = {name: os.environ.get(name) for name in ('KITSUNARR_DATA_DIR', 'KITSUNARR_SECRETS_DIR')}
    with tempfile.TemporaryDirectory(prefix='kitsunarr-tests-') as folder:
        os.environ['KITSUNARR_DATA_DIR'] = str(Path(folder) / 'data')
        os.environ['KITSUNARR_SECRETS_DIR'] = str(Path(folder) / 'secrets')
        try:
            with warnings.catch_warnings(), patch.object(socket.socket, 'connect',
                    side_effect=OSError('Las pruebas aisladas no permiten conexiones de red.')):
                warnings.simplefilter('error', ResourceWarning)
                loader = unittest.defaultTestLoader
                suite = (loader.loadTestsFromNames(sys.argv[1:]) if len(sys.argv) > 1
                         else loader.discover(str(root / 'tests')))
                result = unittest.TextTestRunner(verbosity=1).run(suite)
                return 0 if result.wasSuccessful() else 1
        finally:
            module = sys.modules.get('core.database.engine')
            if module is not None:
                module.engine.dispose()
            logging.shutdown()
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


if __name__ == '__main__':
    raise SystemExit(main())

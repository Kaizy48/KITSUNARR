"""Caché reconstruible: memoria acotada y disco opcional, nunca metadatos."""

import asyncio
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from services.artwork.images import Image, MAX_BYTES, valid_image
from services.metadata.catalog import database_call

MEMORY_BYTES = 32 * 1024 * 1024
DISK_BYTES = 256 * 1024 * 1024


class ArtworkCache:
    # ------------------------------------------------------------
    # Constructor sin I/O: raíz DATA del caller, reloj monotónico inyectable,
    # LRU 64/32MiB, fallos 256 y 16 locks fijos. No crea tasks ni HTTP globales.
    # ------------------------------------------------------------
    def __init__(self, data_dir, *, clock=time.monotonic):
        self.data_dir = Path(data_dir)
        self.clock = clock
        self.memory = OrderedDict()
        self.failures = OrderedDict()
        self.bytes_used = 0
        self.locks = [asyncio.Lock() for _ in range(16)]
        self.slots = asyncio.Semaphore(4)
        self.disk_lock = asyncio.Lock()
        self.generation = 0

    # ------------------------------------------------------------
    # Vacía solo RAM/backoff al guardar política o apagar. No borra imágenes de
    # disco ni cancela HTTP ajeno; generación evita repoblar RAM por I/O anterior.
    # ------------------------------------------------------------
    def clear(self):
        self.generation += 1
        self.memory.clear()
        self.failures.clear()
        self.bytes_used = 0

    # ------------------------------------------------------------
    # Confina componentes físicos antes de mkdir, rechazando symlinks. No crea
    # nada para lectura ausente; errores OSError/ValueError se manejan en caller.
    # La raíz DATA configurada es confiable, ningún path proviene de HTTP.
    # ------------------------------------------------------------
    def folder(self, create=False):
        current = self.data_dir.resolve()
        for name in ('media', 'img', 'artwork-v1'):
            current = current / name
            if current.is_symlink():
                raise ValueError('Ruta de artwork no segura')
            if not current.exists():
                if not create:
                    return None
                current.mkdir()
            if not current.is_dir():
                raise ValueError('Ruta de artwork no válida')
        return current

    # ------------------------------------------------------------
    # Lee archivo propio por SHA, acota antes de leer, verifica checksum/MIME y
    # TTL 24h. No sigue symlinks; corrupción/ausencia devuelve None y permite
    # nueva petición. No devuelve rutas ni escribe metadatos de catálogo.
    # ------------------------------------------------------------
    def read_disk(self, key):
        try:
            folder = self.folder()
            if folder is None or not re.fullmatch('[a-f0-9]{64}', key):
                return None
            descriptor = os.open(folder / (key + '.art'), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES + 512 or not 0 <= time.time() - info.st_mtime < 86400:
                    return None
                header = json.loads(stream.readline(512))
                raw = stream.read(MAX_BYTES + 1)
            image = Image(raw, header['mime'])
            return image if valid_image(image) and hashlib.sha256(raw).hexdigest() == header['digest'] else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    # ------------------------------------------------------------
    # Escribe un asset validado con temporal+replace en raíz propia; checksum
    # detecta corrupción. Límite 256MiB/1024 assets, expulsa solo archivos .art de
    # nombre SHA propios, nunca TVDB/otras carpetas. Fallo disco no impide servir.
    # Caller serializa esta operación y drena el thread al cancelar.
    # ------------------------------------------------------------
    def write_disk(self, key, image):
        temporary = None
        try:
            if not re.fullmatch('[a-f0-9]{64}', key) or not valid_image(image):
                return
            folder = self.folder(create=True)
            entries = []
            with os.scandir(folder) as scan:
                for count, entry in enumerate(scan):
                    if count >= 2048:
                        return
                    if re.fullmatch(r'[a-f0-9]{64}\.art', entry.name) and entry.is_file(follow_symlinks=False):
                        info = entry.stat(follow_symlinks=False)
                        entries.append((info.st_mtime, info.st_size, entry.name))
            payload = json.dumps({'mime': image.media_type, 'digest': hashlib.sha256(image.content).hexdigest()}).encode() + b'\n' + image.content
            total = sum(item[1] for item in entries)
            remaining = len(entries)
            for _, size, name in sorted(entries):
                if total + len(payload) <= DISK_BYTES and remaining < 1024:
                    break
                (folder / name).unlink()
                total -= size
                remaining -= 1
            descriptor, temporary = tempfile.mkstemp(prefix='.pending-', dir=folder)
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, folder / (key + '.art'))
            temporary = None
        except (OSError, ValueError):
            pass
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    # ------------------------------------------------------------
    # Obtiene Image por clave opaca SHA y loader async. requests no guarda
    # positivos; cache RAM 5 min; download añade disco 24h. Fallos 60s/256 entradas
    # evitan ráfagas a orígenes caídos. Locks fijos coalescen hits de caché; cuatro
    # I/O remotos simultáneos. No tasks huérfanas, errores/cancelación del loader
    # se propagan. Política validada y deadline corresponden al resolvedor.
    # Hits calientes no esperan un lock compartido con otra imagen en descarga;
    # lectura síncrona segura en el loop, comprobación repetida tras adquirirlo.
    # ------------------------------------------------------------
    async def get(self, key, mode, loader):
        cached = self.memory.get(key) if mode != 'requests' else None
        if cached and cached[0] > self.clock():
            self.memory.move_to_end(key)
            return cached[1]
        async with self.locks[int(key[:2], 16) % len(self.locks)]:
            now = self.clock()
            generation = self.generation
            for stale_key, (until, image) in list(self.memory.items()):
                if until <= now:
                    self.bytes_used -= len(image.content)
                    del self.memory[stale_key]
            for stale_key, until in list(self.failures.items()):
                if until <= now:
                    del self.failures[stale_key]
            if mode != 'requests' and key in self.memory:
                self.memory.move_to_end(key)
                return self.memory[key][1]
            if key in self.failures:
                return None
            image = await database_call(self.read_disk, key) if mode == 'download' else None
            if image is None:
                async with self.slots:
                    image = await loader()
                if image is not None and not valid_image(image):
                    image = None
                if image is not None and mode == 'download' and generation == self.generation:
                    async with self.disk_lock:
                        if generation == self.generation:
                            await database_call(self.write_disk, key, image)
            if generation != self.generation:
                return image
            if image is None:
                self.failures[key] = now + 60
                while len(self.failures) > 256:
                    self.failures.popitem(last=False)
            elif mode != 'requests':
                while self.memory and (len(self.memory) >= 64 or self.bytes_used + len(image.content) > MEMORY_BYTES):
                    _, (_, removed) = self.memory.popitem(last=False)
                    self.bytes_used -= len(removed.content)
                self.memory[key] = (self.clock() + 300, image)
                self.bytes_used += len(image.content)
            return image

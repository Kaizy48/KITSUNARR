import re
import time
import urllib.parse
import asyncio
from core.app.indexers.pacing import paced_get, wait_turn
from core.app.indexers.deduplication import ficha_guard
import os
import unicodedata
from dataclasses import replace
from datetime import datetime, timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from email.utils import format_datetime
from typing import List, Dict, Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import bencodepy
from bs4 import BeautifulSoup
from sqlmodel import Session

from core.database.engine import engine
from core.app.indexers.base import IndexerSearchError, IndexerResultError, SearchResults
from core.database.models import TorrentCache
from core.app.logger import logger
from core.app.indexers.base import BaseIndexer
from core.app.indexers.availability import (
    TrackerQueryRejected,
    TrackerUnavailable,
    availability,
    has_site_chrome,
)
from core.app.indexers.snapshots import (
    InvalidTrackerSnapshot,
    TrackerFileEntry,
    TrackerScreenshot,
    TrackerSnapshot,
)


SCRAPE_REVISION = 1
TRACKER_METADATA_VERSION = 1
DETAILS_BASE_URL = "https://torrent.unionfansub.com/"
ALLOWED_TRACKER_HOSTS = frozenset({
    "torrent.unionfansub.com",
    "foro.unionfansub.com",
    "galeria.unionfansub.com",
})
DEFAULT_TRACKER_TIMEZONE = "Europe/Madrid"
DOWNLOAD_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_DOWNLOAD_REDIRECTS = 3


class TorrentDownloadError(RuntimeError):
    """Indica un fallo seguro y diagnosticable al obtener metainfo del tracker."""

# ------------------------------------------------------------
# Indexador nativo de Kitsunarr para Union Fansub. Gestiona login,
# busqueda paginada, scraping profundo de fichas, portadas, metadatos
# tecnicos y descarga de archivos .torrent.
# ------------------------------------------------------------
class UnionFansubIndexer(BaseIndexer):
    GUID_PREFIX = "UNF"
    # Categorías de anime del tracker (Animación, Anime, Anime/ISO, Anime/RAW). Se piden
    # en la URL y, como el buscador no siempre las respeta, se vuelven a comprobar en
    # cada fila del listado antes de raspar.
    ANIME_CATEGORIES = ("13", "1", "2", "3")
    SCRAPE_REVISION = SCRAPE_REVISION
    TORZNAB_DEADLINE_SECONDS = 90.0
    TORZNAB_DEADLINE_SAFETY_MARGIN_SECONDS = 2.0
    supports_progressive_results = True

    # ------------------------------------------------------------
    # Propiedad sin entradas ni I/O. Devuelve el identificador estable
    # unionfansub que IndexerManager, IndexerConfig y los endpoints usan para
    # resolver este scraper; no devuelve el nombre de presentación.
    # ------------------------------------------------------------
    @property
    def identifier(self) -> str:
        return "unionfansub"

    # ------------------------------------------------------------
    # Propiedad sin entradas ni I/O. Devuelve Union Fansub como nombre de
    # presentación del indexador; identifier sigue siendo la clave estable del
    # registro y la configuración.
    # ------------------------------------------------------------
    @property
    def name(self) -> str:
        return "Union Fansub"

    # ------------------------------------------------------------
    # Sin argumentos adicionales: devuelve un diccionario nuevo de cabeceras base
    # para páginas del tracker. No autentica ni envía HTTP; los callers
    # incorporan la cookie en el cliente que administra cada operación.
    # ------------------------------------------------------------
    def _get_base_headers(self) -> dict:
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0 (Kitsunarr; +https://github.com/Kaizy48/KITSUNARR)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Priority": "u=0, i",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "cross-site",
            "Sec-GPC": "1",
            "TE": "trailers",
            "Upgrade-Insecure-Requests": "1"
        }

    # ------------------------------------------------------------
    # Resuelve la zona IANA usada para interpretar fechas del tracker.
    # Lee TZ del entorno y usa Europe/Madrid como fallback coherente con
    # Union Fansub; no modifica estado ni hace red. Devuelve UTC solo si
    # tampoco existe la zona fallback y registra el nombre inválido sin
    # incluir credenciales; depende de zoneinfo y de la base tz del host.
    # ------------------------------------------------------------
    def _get_tracker_timezone(self) -> tzinfo:
        configured_name = (os.getenv("TZ") or DEFAULT_TRACKER_TIMEZONE).strip()
        configured_name = configured_name or DEFAULT_TRACKER_TIMEZONE
        try:
            return ZoneInfo(configured_name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning(
                f"[INDEXER] [{self.name}] Zona horaria '{configured_name}' no disponible; "
                f"se usará {DEFAULT_TRACKER_TIMEZONE}."
            )
        try:
            return ZoneInfo(DEFAULT_TRACKER_TIMEZONE)
        except ZoneInfoNotFoundError:
            return timezone.utc

    # ------------------------------------------------------------
    # Convierte una fecha del tracker a datetime UTC con zona horaria.
    # Acepta formatos absolutos y relativos Hoy/Ayer, interpreta TZ con
    # una ZoneInfo IANA que conserva el DST histórico y devuelve None —sin
    # inventar now— si no es válida. No propaga errores de parseo, pero registra
    # un warning saneado como efecto; depende de _get_tracker_timezone.
    # ------------------------------------------------------------
    def _parse_spanish_datetime_utc(self, date_str: str) -> Optional[datetime]:
        meses = {
            "ene": "01", "jan": "01", "enero": "01", "january": "01",
            "feb": "02", "febrero": "02", "february": "02",
            "mar": "03", "marzo": "03", "march": "03",
            "abr": "04", "apr": "04", "abril": "04", "april": "04",
            "may": "05", "mayo": "05",
            "jun": "06", "junio": "06", "june": "06",
            "jul": "07", "julio": "07", "july": "07",
            "ago": "08", "aug": "08", "agosto": "08", "august": "08",
            "sep": "09", "sept": "09", "septiembre": "09", "september": "09",
            "oct": "10", "octubre": "10", "october": "10",
            "nov": "11", "noviembre": "11", "november": "11",
            "dic": "12", "dec": "12", "diciembre": "12", "december": "12",
        }
        raw = (date_str or "").strip()
        if not raw:
            return None
        tracker_timezone = self._get_tracker_timezone()
        now_local = datetime.now(tracker_timezone)
        try:
            rel_match = re.search(r"(?i)\b(hoy|ayer)\b[, ]+(\d{1,2}):(\d{2})", raw)
            if rel_match:
                rel_word = rel_match.group(1).lower()
                hh = int(rel_match.group(2))
                mm = int(rel_match.group(3))
                base_day = now_local.date()
                if rel_word == "ayer":
                    base_day = (now_local - timedelta(days=1)).date()
                dt = datetime(base_day.year, base_day.month, base_day.day, hh, mm, tzinfo=tracker_timezone)
                return dt.astimezone(timezone.utc)

            clean_str = raw.replace(",", " ")
            parts = [p for p in clean_str.split() if p]
            month_key = parts[1].lower().strip(".") if len(parts) >= 4 else ""
            month_key = month_key.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u")
            if len(parts) >= 4 and month_key in meses:
                day = parts[0].zfill(2)
                month = meses[month_key]
                year = parts[2]
                time_str = parts[3]
                dt = datetime.strptime(f"{year}-{month}-{day} {time_str}", "%Y-%m-%d %H:%M")
                dt = dt.replace(tzinfo=tracker_timezone)
                return dt.astimezone(timezone.utc)
        except Exception:
            logger.warning(f"[INDEXER] [{self.name}] Fecha no parseable desde tracker: '{raw}'.")
        return None

    # ------------------------------------------------------------
    # Mantiene el puente RFC822 legacy: recibe el texto de fecha remoto y
    # devuelve un string RFC822 UTC o None si no puede observarse. No hace
    # red ni muta estado, pero _parse_spanish_datetime_utc puede registrar
    # un warning de parseo. Los errores de parseo se normalizan a None y un
    # error inesperado de format_datetime se propaga. Depende de ese parser
    # tipado y de email.utils.format_datetime; nunca inventa la hora actual.
    # ------------------------------------------------------------
    def _parse_spanish_date_to_rfc(self, date_str: str) -> Optional[str]:
        parsed = self._parse_spanish_datetime_utc(date_str)
        if parsed is None:
            return None
        return format_datetime(parsed, usegmt=True)

    # ------------------------------------------------------------
    # Formatea value para consumidores legacy y devuelve RFC822 UTC o None;
    # un datetime naive se interpreta como UTC por compatibilidad SQLite.
    # No muta el valor ni hace I/O o logging. TypeError/ValueError/OverflowError
    # de una entrada datetime incompatible o del formateo se propagan. Depende
    # de datetime.astimezone/replace, timezone.utc y format_datetime; el DTO
    # principal conserva por separado el datetime tipado.
    # ------------------------------------------------------------
    def _format_datetime_to_rfc(self, value: Optional[datetime]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        return format_datetime(normalized, usegmt=True)

    # ------------------------------------------------------------
    # Normaliza el texto de una etiqueta y devuelve una clave canónica aunque
    # contenga acentos, mojibake o U+FFFD. No muta la entrada ni hace I/O o
    # logging. Una entrada no textual incompatible puede propagar AttributeError
    # o TypeError; no se silencian errores de regex/Unicode. Depende de re,
    # unicodedata y los aliases locales, y alimenta _iter_label_value_rows y
    # la extracción técnica de _parse_ficha_snapshot.
    # ------------------------------------------------------------
    def _normalize_label_text(self, text: str) -> str:
        raw = text or ""
        raw = raw.replace("\u00c3\u00b1", "n").replace("\u00c3\u00ad", "i")
        raw = raw.replace("\u00c3\u00b3", "o").replace("\u00c3\u00a1", "a")
        raw = raw.replace("\u00c3\u00a9", "e").replace("\u00c3\u00ba", "u")
        raw = re.sub(r"\ufffd+", "", raw)
        normalized = unicodedata.normalize("NFKD", raw)
        normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
        normalized = normalized.lower()
        normalized = re.sub(r"\s+", " ", normalized)
        normalized = normalized.strip()

        suffix = ":" if normalized.endswith(":") else ""
        skeleton = normalized.rstrip(":").strip()
        replacement_aliases = {
            "descripcin": "descripcion",
            "ltima semilla": "ultima semilla",
            "tamao": "tamano",
            "aadido": "anadido",
        }
        return replacement_aliases.get(skeleton, skeleton) + suffix
    # ------------------------------------------------------------
    # Recibe texto de fansub y devuelve etiqueta normalizada entre corchetes:
    # Union Fansub como fallback o Union Fansub más grupo observado. Limpia
    # espacios sin HTTP ni mutación; regex controla la etiqueta usada por los
    # builders de títulos.
    # ------------------------------------------------------------
    def _format_fansub_label(self, raw_text: str) -> str:
        clean = (raw_text or "").strip().strip("[]")
        clean = re.sub(r"\s+", " ", clean)
        if not clean:
            return "[Union Fansub]"
        if re.search(r"union\s*fansub", clean, re.IGNORECASE):
            return f"[{clean}]" if not clean.startswith("[") else clean
        return f"[Union Fansub | {clean}]"

    # ------------------------------------------------------------
    # Recibe etiqueta de fansub y título tracker; devuelve nombre original
    # compuesto, sin duplicar corchetes de la etiqueta. Si faltan ambos conserva
    # un texto de ausencia. Es puro, no acredita identidad ni temporada y lo usan
    # listado/raspado de detalles.
    # ------------------------------------------------------------
    def _build_original_title(self, fansub_label: str, title: str) -> str:
        label = (fansub_label or "").strip()
        if not label:
            return title or "Sin titulo"
        if label.startswith("[") and label.endswith("]"):
            return f"{label} {title}".strip()
        return f"[{label}] {title}".strip()

    # ------------------------------------------------------------
    # Recibe celda BeautifulSoup opcional y título; devuelve fansub observado por
    # span, etiqueta del texto o fallback Union Fansub. No hace HTTP ni guarda
    # datos; usa _format_fansub_label y regex para preparar nombres antes de
    # details.
    # ------------------------------------------------------------
    def _extract_fansub_from_list_row(self, cell, title: str) -> str:
        if cell:
            tag = cell.find("span", class_=re.compile(r"fansub", re.IGNORECASE))
            if tag:
                text = tag.get_text(" ", strip=True)
                if text:
                    return self._format_fansub_label(text)

            cell_text = cell.get_text(" ", strip=True)
            match = re.search(r"\[([^\]]*?(fansub|subs?)[^\]]*)\]", cell_text, re.IGNORECASE)
            if match:
                return self._format_fansub_label(match.group(1))

        if title:
            match = re.search(r"\[([^\]]*?(fansub|subs?)[^\]]*)\]", title, re.IGNORECASE)
            if match:
                return self._format_fansub_label(match.group(1))

        return "Union Fansub"

    # ------------------------------------------------------------
    # Recibe HTML de details y devuelve etiqueta fansub o None. Busca
    # selectores/celda y etiquetas de cabecera con BeautifulSoup/lxml, delegando
    # normalización en _format_fansub_label. No hace red/SQL ni sustituye una
    # ausencia por un grupo inventado; errores inesperados del parser se
    # propagan.
    # ------------------------------------------------------------
    def _extract_fansub_from_details(self, html_content: str) -> Optional[str]:
        soup = BeautifulSoup(html_content, "lxml")

        h2_fansub = soup.select_one("h2.fansub")
        if h2_fansub:
            text = h2_fansub.get_text(" ", strip=True)
            if text:
                return self._format_fansub_label(text)

        tag = soup.find(["span", "div", "b"], class_=re.compile(r"fansub", re.IGNORECASE))
        if tag:
            text = tag.get_text(" ", strip=True)
            if text:
                return self._format_fansub_label(text)

        label_td = soup.find("td", string=re.compile(r"fansub|fansubber|subt[ií]tulos|subs", re.IGNORECASE))
        if label_td:
            value_td = label_td.find_next_sibling("td")
            if value_td:
                text = value_td.get_text(" ", strip=True)
                if text:
                    return self._format_fansub_label(text)

        title_candidates = []
        for selector in ["h1", "h2", ".titulo", ".name", "td#title", "div#title"]:
            el = soup.select_one(selector)
            if el:
                title_candidates.append(el.get_text(" ", strip=True))

        if soup.title and soup.title.string:
            title_candidates.append(soup.title.string)

        for text in title_candidates:
            match = re.search(r"\[([^\]]+)\]", text or "")
            if match:
                return self._format_fansub_label(match.group(1))

        return None

    # ------------------------------------------------------------
    # Recibe HTML de details y devuelve el texto no vacío del primer h1 o None.
    # Solo parsea con BeautifulSoup/lxml, sin HTTP, SQL ni identificación Sonarr.
    # El constructor de snapshot decide si la ausencia invalida la ficha.
    # ------------------------------------------------------------
    def _extract_title_from_details(self, html_content: str) -> Optional[str]:
        soup = BeautifulSoup(html_content, "lxml")
        h1_title = soup.select_one("h1")
        if h1_title:
            title = h1_title.get_text(" ", strip=True)
            if title:
                return title
        return None
    # ------------------------------------------------------------
    # Sanea una URL remota obtenida del HTML antes de guardarla o
    # solicitarla. Recibe base, hosts y parámetros permitidos,
    # devuelve HTTPS sin credenciales/fragmento o None; no hace I/O y
    # protege a screenshots, foro y portada frente a destinos ajenos.
    # ------------------------------------------------------------
    def _sanitize_remote_url(
        self,
        raw_url: Optional[str],
        *,
        base_url: str = DETAILS_BASE_URL,
        allowed_hosts: frozenset[str] = ALLOWED_TRACKER_HOSTS,
        allowed_query_keys: frozenset[str] = frozenset(),
    ) -> Optional[str]:
        if not raw_url or len(raw_url) > 2048:
            return None

        try:
            absolute = urllib.parse.urljoin(base_url, raw_url.strip())
            parsed = urllib.parse.urlparse(absolute)
            hostname = (parsed.hostname or "").lower()
            if parsed.scheme.lower() != "https" or hostname not in allowed_hosts:
                return None
            if parsed.username or parsed.password or parsed.port not in (None, 443):
                return None
            if not parsed.path or len(parsed.path) > 1024:
                return None

            sanitized_query = []
            for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
                if key not in allowed_query_keys or len(value) > 200:
                    continue
                sanitized_query.append((key, value))

            return urllib.parse.urlunparse((
                "https",
                hostname,
                parsed.path,
                "",
                urllib.parse.urlencode(sanitized_query),
                "",
            ))
        except (ValueError, UnicodeError):
            return None

    # ------------------------------------------------------------
    # Recorre un BeautifulSoup recibido, selecciona filas de al menos dos
    # celdas y devuelve pares (etiqueta normalizada, nodo de valor). No
    # modifica el DOM ni hace I/O o logging. Errores de una entrada que no
    # implemente la API BeautifulSoup se propagan; el HTML irregular solo se
    # omite. Depende de find_all/get_text y de _normalize_label_text, y su
    # salida permite a _parse_ficha_snapshot distinguir presencia de ausencia.
    # ------------------------------------------------------------
    def _iter_label_value_rows(self, soup: BeautifulSoup) -> list[tuple[str, Any]]:
        rows = []
        for row in soup.find_all("tr"):
            cols = row.find_all(["th", "td"], recursive=False)
            if len(cols) < 2:
                continue
            label = self._normalize_label_text(cols[0].get_text(" ", strip=True))
            if label:
                rows.append((label, cols[1]))
        return rows

    # ------------------------------------------------------------
    # Detecta en el BeautifulSoup recibido formularios/marcadores de login y
    # devuelve bool para distinguir autenticación de un HTTP 200 engañoso.
    # No muta el DOM ni hace red, DB o logging. Errores de nodos incompatibles
    # con select_one/find_all/get/get_text se propagan. Depende de los selectores
    # BS4 y la usan _is_authenticated_tracker_page, _validate_details_page,
    # _parse_filelist_response y get_poster.
    # ------------------------------------------------------------
    def _looks_like_login_page(self, soup: BeautifulSoup) -> bool:
        if soup.select_one('input[type="password"], input[name="quick_password"]'):
            return True
        for form in soup.find_all("form", action=True):
            action = str(form.get("action") or "").lower()
            if "member.php" in action and "login" in form.get_text(" ", strip=True).lower():
                return True
        return False

    # ------------------------------------------------------------
    # Comprueba el HTML recibido y devuelve bool si combina chrome autenticado
    # con resultados o marcador vacío, rechazando login HTTP 200. Construye un
    # DOM local pero no hace red, DB, mutaciones externas ni logging. Markup
    # vacío/desconocido devuelve False; Sin resultados exige además logout para
    # distinguir el contrato vacío autenticado de una página genérica/login.
    # Errores inesperados de BeautifulSoup,
    # lxml o selectores se propagan. Depende de BeautifulSoup, re y
    # _looks_like_login_page; la usan test_connection y _search_internal.
    # ------------------------------------------------------------
    def _is_authenticated_tracker_page(self, html_content: str) -> bool:
        soup = BeautifulSoup(html_content or "", "lxml")
        if self._looks_like_login_page(soup):
            return False
        has_browse_link = soup.find("a", href=re.compile(r"(?:^|/)browse\.php", re.IGNORECASE)) is not None
        has_results_contract = soup.find("table", class_="tlist") is not None
        has_empty_marker = "no se ha encontrado nada" in soup.get_text(" ", strip=True).lower()
        has_logout = soup.find('a', href=re.compile(r'(?:logout|action=logout)', re.I)) is not None
        has_empty_marker = has_empty_marker or (has_logout and bool(
            re.search(r'\bsin resultados\b', soup.get_text(' ', strip=True), re.I)))
        return has_browse_link and (has_results_contract or has_empty_marker)

    # ------------------------------------------------------------
    # Extrae del soup recibido el primer GUID numérico verificable de enlaces
    # download/filelist/peerlist y devuelve str o None. No confía en sesión,
    # muta el DOM ni hace I/O o logging. URLs sin query/ID se omiten; errores
    # inesperados de nodos BS4 o de urllib.parse se propagan. Depende de re,
    # find_all, urlparse y parse_qs; _validate_details_page compara su salida
    # con la identidad solicitada.
    # ------------------------------------------------------------
    def _extract_source_guid_from_details(self, soup: BeautifulSoup) -> Optional[str]:
        link_patterns = (
            (r"download\.php", "torrent"),
            (r"filelist\.php", "id"),
            (r"peerlist\.php", "id"),
        )
        for href_pattern, query_key in link_patterns:
            for link in soup.find_all("a", href=re.compile(href_pattern, re.IGNORECASE)):
                parsed = urllib.parse.urlparse(str(link.get("href") or ""))
                values = urllib.parse.parse_qs(parsed.query).get(query_key, [])
                if values and str(values[0]).isdigit():
                    return str(values[0])
        return None

    # ------------------------------------------------------------
    # Valida una ficha details a partir de soup y GUID esperado opcional,
    # y devuelve (GUID observado, título, table.ficha). No muta el DOM ni
    # hace red, DB o logging. Lanza InvalidTrackerSnapshot ante login HTTP
    # 200, estructura mínima ausente, GUID esperado inválido o identidad
    # discordante; errores inesperados del DOM se propagan. Depende de
    # _looks_like_login_page, _extract_source_guid_from_details y selectores BS4.
    # ------------------------------------------------------------
    def _validate_details_page(
        self,
        soup: BeautifulSoup,
        expected_source_guid: Optional[str],
    ) -> tuple[str, str, Any]:
        if self._looks_like_login_page(soup):
            raise InvalidTrackerSnapshot("El tracker devolvió una página de login en lugar de la ficha.")

        title_tag = soup.select_one("h1")
        ficha_table = soup.find("table", class_="ficha")
        observed_guid = self._extract_source_guid_from_details(soup)
        tracker_title = title_tag.get_text(" ", strip=True) if title_tag else ""

        if not tracker_title or ficha_table is None or observed_guid is None:
            raise InvalidTrackerSnapshot("La respuesta no contiene la estructura mínima de details.php.")
        if expected_source_guid is not None:
            expected = str(expected_source_guid).strip()
            if not expected.isdigit() or expected != observed_guid:
                raise InvalidTrackerSnapshot(
                    f"La identidad de la ficha no coincide con el torrent solicitado ({expected or 'vacío'})."
                )
        return observed_guid, tracker_title, ficha_table

    # ------------------------------------------------------------
    # Convierte un tamaño humano del tracker a bytes binarios mediante
    # Decimal. Recibe texto con B/KB/MB/GB/TB o variantes IEC, no hace
    # I/O y devuelve None si no hay una medida válida; cero solo se
    # devuelve cuando fue observado explícitamente como cero. Un separador
    # único es decimal («1,50 GB»); con los dos, el último es el decimal y el
    # otro agrupa miles («1.005,77 MB»); repetido, agrupa miles. Depende de re y
    # Decimal; la usan _parse_size_field y _parse_file_rows.
    # ------------------------------------------------------------
    def _parse_size_to_bytes(self, size_str: str) -> Optional[int]:
        match = re.search(
            r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:,\d{3})+\.\d+"
            r"|\d{1,3}(?:\.\d{3}){2,}|\d{1,3}(?:,\d{3}){2,}|\d+(?:[\.,]\d+)?)\s*(B|BYTES?|KIB|MIB|GIB|TIB|KB|MB|GB|TB)\b",
            (size_str or "").upper(),
            re.IGNORECASE,
        )
        if not match:
            return None

        factors = {
            "B": 1,
            "BYTE": 1,
            "BYTES": 1,
            "KB": 1024,
            "KIB": 1024,
            "MB": 1024 ** 2,
            "MIB": 1024 ** 2,
            "GB": 1024 ** 3,
            "GIB": 1024 ** 3,
            "TB": 1024 ** 4,
            "TIB": 1024 ** 4,
        }
        try:
            number = match.group(1)
            decimal_at = max(number.rfind("."), number.rfind(","))
            if decimal_at >= 0:
                separator = number[decimal_at]
                whole = re.sub(r"[.,]", "", number[:decimal_at])
                fraction = number[decimal_at + 1:]
                number = whole + fraction if number.count(separator) > 1 else f"{whole}.{fraction}"
            amount = Decimal(number)
            if amount < 0:
                return None
            return int(amount * factors[match.group(2).upper()])
        except (InvalidOperation, KeyError, ValueError):
            return None

    # ------------------------------------------------------------
    # Recibe el texto de tamaño y devuelve (bytes, origen), priorizando el
    # contador exacto y usando el humano solo como fallback; ausencia produce
    # (None, None), nunca un centinela. No muta entradas ni hace I/O/logging.
    # TypeError de texto incompatible o ValueError de una conversión exacta
    # extrema se propagan; el fallback normaliza sus propios errores a None.
    # Depende de re, int y _parse_size_to_bytes.
    # ------------------------------------------------------------
    def _parse_size_field(self, value: str) -> tuple[Optional[int], Optional[str]]:
        exact = re.search(r"\(([\d\.,\s]+)\s*bytes?\)", value or "", re.IGNORECASE)
        if exact:
            digits = re.sub(r"[^\d]", "", exact.group(1))
            if digits:
                return int(digits), "details_exact_bytes"

        human_size = self._parse_size_to_bytes(value)
        if human_size is not None:
            return human_size, "details_human_binary"
        return None, None

    # ------------------------------------------------------------
    # Convierte el texto recibido a un entero decimal o devuelve None cuando
    # no contiene dígitos, preservando la diferencia entre ausencia y cero.
    # No muta la entrada ni hace I/O o logging. TypeError de una entrada no
    # textual y ValueError de int —por ejemplo un número fuera del límite de
    # dígitos de Python— se propagan. Depende de re.sub/re.search e int y lo
    # usan los parsers de estadísticas, peers y file_count.
    # ------------------------------------------------------------
    def _parse_tracker_int(self, value: str) -> Optional[int]:
        match = re.search(r"\d[\d\.,\s]*", value or "")
        if not match:
            return None
        clean = re.sub(r"[^\d]", "", match.group(0))
        return int(clean) if clean else None

    # ------------------------------------------------------------
    # Extrae de la celda HTML recibida capturas ordenadas/deduplicadas y
    # devuelve (tupla de TrackerScreenshot, lista de warnings). No descarga
    # imágenes, muta el DOM ni hace logging; una URL inválida o más de 24
    # elementos queda indicada en warnings para que el caller preserve la
    # colección anterior. InvalidTrackerSnapshot del DTO y errores de un nodo
    # HTML incompatible se propagan. Depende de _sanitize_remote_url,
    # selectores BS4 y TrackerScreenshot.
    # ------------------------------------------------------------
    def _parse_screenshots(self, value_cell: Any) -> tuple[tuple[TrackerScreenshot, ...], list[str]]:
        screenshots = []
        warnings = []
        seen = set()
        images = value_cell.find_all("img", limit=25)
        if len(images) > 24:
            warnings.append("La ficha supera 24 capturas y la colección quedó incompleta.")
        for image in images[:24]:
            raw_thumbnail_url = image.get("src")
            thumbnail_url = self._sanitize_remote_url(
                raw_thumbnail_url,
                allowed_hosts=frozenset({"galeria.unionfansub.com"}),
            )
            parent_link = image.find_parent("a", href=True)
            raw_gallery_url = parent_link.get("href") if parent_link else None
            gallery_url = self._sanitize_remote_url(
                raw_gallery_url,
                allowed_hosts=frozenset({"galeria.unionfansub.com"}),
                allowed_query_keys=frozenset({"id"}),
            )
            if thumbnail_url is None:
                warnings.append("Se ignoró una captura con URL no permitida.")
                continue
            if raw_gallery_url and gallery_url is None:
                warnings.append("Se ignoró el enlace de galería no permitido de una captura.")
            key = (thumbnail_url, gallery_url)
            if key in seen:
                continue
            seen.add(key)
            alt = (image.get("alt") or "").strip()[:300] or None
            screenshots.append(TrackerScreenshot(thumbnail_url, gallery_url, alt))
        return tuple(screenshots), warnings

    # ------------------------------------------------------------
    # Lee filas <tr> y devuelve (tupla de TrackerFileEntry o None, indicador de
    # truncado), conservando ruta, orden y tamaño nullable. No muta el DOM ni
    # hace red, DB o logging; deduplica en memoria y detecta la entrada 5001. El
    # foro escribe los nombres con espacios duros: se guardan como espacios normales.
    # Errores de nodos incompatibles y de construcción del DTO se propagan.
    # Depende de _parse_size_to_bytes y TrackerFileEntry; la usan
    # _parse_file_entries_container (tracker) y _parse_forum_file_lists (hilo),
    # para que ambas fuentes den la misma ruta y tamaño.
    # ------------------------------------------------------------
    def _parse_file_rows(
        self,
        rows: Any,
    ) -> tuple[Optional[tuple[TrackerFileEntry, ...]], bool]:
        entries = []
        seen_paths = set()
        for row in rows:
            cols = row.find_all("td", recursive=False)
            if len(cols) < 2 or "colhead" in cols[0].get("class", []):
                continue
            path = cols[0].get_text(" ", strip=True).replace("\xa0", " ")
            if not path or path in seen_paths:
                continue
            seen_paths.add(path)
            size_bytes = self._parse_size_to_bytes(cols[1].get_text(" ", strip=True))
            entries.append(TrackerFileEntry(path=path[:4096], size_bytes=size_bytes))
            if len(entries) > 5000:
                return tuple(entries[:5000]), True
        return (tuple(entries) if entries else None), False

    # ------------------------------------------------------------
    # Lee el contenedor HTML recibido y devuelve el resultado de
    # _parse_file_rows sobre todas sus filas. No muta el DOM ni hace I/O; los
    # errores de esa función se propagan. La usan _parse_filelist_response y
    # _parse_ficha_snapshot, que deciden si la colección se marca observada.
    # ------------------------------------------------------------
    def _parse_file_entries_container(
        self,
        container: Any,
    ) -> tuple[Optional[tuple[TrackerFileEntry, ...]], bool]:
        return self._parse_file_rows(container.find_all("tr"))

    # ------------------------------------------------------------
    # Extrae del primer post de un hilo los archivos de cada torrent. Recibe la
    # página ya validada y su URL; devuelve {id: [{path, size_bytes}]} listo para
    # JSON, vacío si no hay tabla `filelist`. Con un torrent toda la tabla es
    # suya; con varios, cada cabecera <th> abre el grupo del torrent cuyo enlace
    # tiene ese mismo texto. Un texto compartido por dos torrents, repetido o sin
    # enlace no se asigna, y más de 5000 archivos en el hilo descartan todo. No
    # hace I/O ni muta el DOM. Depende de reference_id y _parse_file_rows; la usa
    # get_poster y la consume _forum_file_entries.
    # ------------------------------------------------------------
    def _parse_forum_file_lists(self, soup: Any, url: str) -> dict[str, list[dict[str, Any]]]:
        from core.app.indexers.forum import reference_id
        post = soup.select_one(".post_body")
        table = post.select_one("table#filelist") if post is not None else None
        if table is None:
            return {}
        owners: dict[str, set[int]] = {}
        torrent_ids = set()
        for link in post.select("a[href]"):
            torrent_id = reference_id(link.get("href"), base=url, host="torrent.unionfansub.com",
                                      path="/details.php", parameter="id")
            if torrent_id is not None:
                torrent_ids.add(torrent_id)
                owners.setdefault(" ".join(link.get_text(" ", strip=True).split()), set()).add(torrent_id)

        groups: list[tuple[Optional[str], list[Any]]] = [(None, [])]
        for row in table.find_all("tr"):
            if row.find("th") is not None and row.find("td") is None:
                groups.append((" ".join(row.get_text(" ", strip=True).split()), []))
            else:
                groups[-1][1].append(row)
        groups = [(title, rows) for title, rows in groups if rows]

        if len(torrent_ids) == 1 and len(groups) == 1:
            assigned = {next(iter(torrent_ids)): groups[0][1]}
        else:
            assigned, repeated = {}, set()
            for title, rows in groups:
                owner = owners.get(title or "", set())
                if len(owner) != 1:
                    continue
                torrent_id = next(iter(owner))
                if torrent_id in assigned:
                    repeated.add(torrent_id)
                assigned[torrent_id] = rows
            for torrent_id in repeated:
                del assigned[torrent_id]

        result, total = {}, 0
        for torrent_id, rows in assigned.items():
            entries, was_truncated = self._parse_file_rows(rows)
            total += len(entries or ())
            if was_truncated or total > 5000:
                return {}
            if entries:
                result[str(torrent_id)] = [entry.to_dict() for entry in entries]
        return result

    # ------------------------------------------------------------
    # Convierte los archivos observados en el hilo para una ficha en una tupla de
    # TrackerFileEntry. Recibe la lista guardada y el número de archivos que
    # anuncia la ficha; devuelve None si falta cualquiera de los dos, si no
    # coinciden o si el dato guardado no es válido, y entonces el caller recurre a
    # filelist.php. Función pura. La usa _complete_optional_snapshot_resources.
    # ------------------------------------------------------------
    def _forum_file_entries(
        self,
        listed: Any,
        expected_file_count: Optional[int],
    ) -> Optional[tuple[TrackerFileEntry, ...]]:
        if not isinstance(listed, list) or not listed or len(listed) != expected_file_count:
            return None
        try:
            return tuple(TrackerFileEntry(path=item["path"], size_bytes=item["size_bytes"]) for item in listed)
        except (InvalidTrackerSnapshot, KeyError, TypeError):
            return None

    # ------------------------------------------------------------
    # Valida el HTML AJAX y el contador esperado opcional, y devuelve
    # (tupla completa de TrackerFileEntry o None, warning o None) sin exigir
    # el .torrent. No hace red, logging ni muta entradas. Login HTTP 200,
    # markup desconocido, truncado o conteo distinto se expresan como warning;
    # errores de BeautifulSoup/DTO no contemplados se propagan. Depende de
    # _looks_like_login_page y _parse_file_entries_container.
    # ------------------------------------------------------------
    def _parse_filelist_response(
        self,
        html_content: str,
        expected_file_count: Optional[int] = None,
    ) -> tuple[Optional[tuple[TrackerFileEntry, ...]], Optional[str]]:
        soup = BeautifulSoup(html_content or "", "lxml")
        if self._looks_like_login_page(soup):
            return None, "El filelist devolvió una página de login."
        entries, was_truncated = self._parse_file_entries_container(soup)
        if was_truncated:
            return None, "El filelist AJAX supera 5000 archivos y quedó incompleto."
        if entries is None and expected_file_count == 0:
            return tuple(), None
        if entries is None:
            return None, "El filelist AJAX no contenía filas reconocibles."
        if expected_file_count is not None and len(entries) != expected_file_count:
            return None, (
                "El filelist AJAX quedó incompleto: "
                f"se anunciaron {expected_file_count} archivos y se obtuvieron {len(entries)}."
            )
        return entries, None

    # ------------------------------------------------------------
    # Construye y devuelve TrackerSnapshot desde HTML, GUID esperado opcional
    # y observed_at opcional (usa el reloj UTC si falta). No hace red/DB ni
    # muta el HTML, pero el parser de fecha/zona puede registrar warnings.
    # Conserva presencia, cero y vacíos, y marca partial/warnings ante datos
    # útiles incompletos. Propaga InvalidTrackerSnapshot y errores inesperados
    # de DOM/DTO. Depende de los validadores de details, filas, fechas, tamaños,
    # URLs, capturas y de TrackerSnapshot para imponer el contrato final.
    # Foro únicamente de fila Descarga Directa/enlace rotulado, nunca ayuda global.
    # ------------------------------------------------------------
    def _parse_ficha_snapshot(
        self,
        html_content: str,
        expected_source_guid: Optional[str] = None,
        observed_at: Optional[datetime] = None,
    ) -> TrackerSnapshot:
        soup = BeautifulSoup(html_content or "", "lxml")
        source_guid, tracker_title, ficha_table = self._validate_details_page(soup, expected_source_guid)
        scraped_at = observed_at or datetime.now(timezone.utc)
        if scraped_at.tzinfo is None:
            scraped_at = scraped_at.replace(tzinfo=timezone.utc)
        else:
            scraped_at = scraped_at.astimezone(timezone.utc)
        warnings = []
        observed_fields = {"source_guid", "tracker_title", "freeleech_present"}

        description = None
        forum_url = None
        screenshots = None
        size_bytes = None
        size_source = None
        published_at = None
        category = None
        torrent_filename = None
        uploader = None
        views = None
        hits = None
        grabs = None
        file_count = None
        last_seed = None

        for label, value_cell in self._iter_label_value_rows(soup):
            value = value_cell.get_text(" ", strip=True)
            if label == "descarga":
                download_link = value_cell.find("a", href=re.compile(r"download\.php", re.IGNORECASE))
                if download_link:
                    torrent_filename = download_link.get_text(" ", strip=True) or None
                    observed_fields.add("torrent_filename")
            elif label.startswith("descripcion"):
                description = value
                observed_fields.add("description")
            elif label.startswith("capturas"):
                parsed_screenshots, screenshot_warnings = self._parse_screenshots(value_cell)
                warnings.extend(screenshot_warnings)
                if not screenshot_warnings:
                    screenshots = parsed_screenshots
                    observed_fields.add("screenshots")
            elif label.startswith("categoria"):
                category = value or None
                observed_fields.add("category")
            elif label.startswith("ultima semilla"):
                last_seed = value or None
                observed_fields.add("last_seed")
            elif label.startswith("tamano"):
                size_bytes, size_source = self._parse_size_field(value)
                observed_fields.add("size_bytes")
            elif label.startswith("anadido"):
                published_at = self._parse_spanish_datetime_utc(value)
                observed_fields.add("published_at")
            elif label == "vistas":
                views = self._parse_tracker_int(value)
                observed_fields.add("views")
            elif label == "hits":
                hits = self._parse_tracker_int(value)
                observed_fields.add("hits")
            elif label.startswith("descargado"):
                grabs = self._parse_tracker_int(value)
                observed_fields.add("grabs")
            elif label.startswith("uploader"):
                uploader = value or None
                observed_fields.add("uploader")
            elif label.startswith("num arch"):
                file_count = self._parse_tracker_int(value)
                observed_fields.add("file_count")

        technical = {}
        title_metadata = []
        tags_list = []
        technical_rows_seen = 0
        technical_complete = True
        for row in ficha_table.find_all("tr"):
            cols = row.find_all("td", recursive=False)
            if len(cols) != 2:
                continue
            normalized_key = self._normalize_label_text(cols[0].get_text(" ", strip=True)).rstrip(":")
            value = cols[1].get_text(separator=", ", strip=True)
            value_lower = value.lower()

            is_technical_row = any(
                marker in normalized_key
                for marker in ("video", "audio", "subtitulo", "contenedor", "caracteristica")
            )
            if is_technical_row:
                technical_rows_seen += 1
                if not value:
                    technical_complete = False
                    continue

            if "video" in normalized_key:
                technical["video"] = value
                title_metadata.append(f"[{value}]")
                if "4k" in value_lower or "2160" in value_lower: tags_list.append("4K")
                elif "1440" in value_lower or "2k" in value_lower: tags_list.append("1440p")
                elif "1080" in value_lower: tags_list.append("1080p")
                elif "720" in value_lower: tags_list.append("720p")
                elif "480" in value_lower: tags_list.append("480p")

                if "hevc" in value_lower or "x265" in value_lower or "h.265" in value_lower: tags_list.append("HEVC")
                elif "h.264" in value_lower or "x264" in value_lower or "avc" in value_lower: tags_list.append("H.264")
                elif "divx" in value_lower: tags_list.append("DivX")
                elif "mpeg2" in value_lower: tags_list.append("MPEG2")
                elif "wmv" in value_lower: tags_list.append("WMV")

                if "blu-ray4k" in value_lower or "bd4k" in value_lower: tags_list.append("Blu-ray4K")
                elif "blu-ray" in value_lower or "bd" in value_lower: tags_list.append("Blu-ray")
                elif "hd-dvd" in value_lower: tags_list.append("HD-DVD")
                elif "web" in value_lower: tags_list.append("Web")
                elif "hdtv" in value_lower: tags_list.append("HDTV")
                elif "dvd" in value_lower: tags_list.append("DVD")
                elif "dvb" in value_lower: tags_list.append("DVB")
                elif "laserdisc" in value_lower: tags_list.append("Laserdisc")
                elif "vhs" in value_lower: tags_list.append("VHS")
                elif "tv" in value_lower.split() or "tv," in value_lower: tags_list.append("TV")
            elif "audio" in normalized_key:
                technical["audio"] = value
                title_metadata.append(f"[Audio: {value}]")
                audio_tags = []
                audio_codecs = {"aac", "ac3", "flac", "mp3", "ogg", "alac", "wav", "dts"}
                for part in [item.strip() for item in value.split(",") if item.strip()]:
                    clean_part = part.replace("(", "").replace(")", "").strip()
                    if clean_part.lower() in audio_codecs and audio_tags:
                        audio_tags[-1] = f"{audio_tags[-1]} {clean_part.upper()}"
                    else:
                        audio_tags.append(clean_part.upper() if clean_part.lower() in audio_codecs else clean_part)
                tags_list.extend(f"Audio: {tag}" for tag in audio_tags)
            elif "subtitulo" in normalized_key:
                technical["subtitles"] = value
                normalized_value = value.replace("Castellano", "Espanol (Castellano)").replace("Latino", "Espanol (Latino)")
                title_metadata.append(f"[Subs: {normalized_value}]")
                tags_list.extend(f"Subs: {part.strip()}" for part in normalized_value.split(",") if part.strip())
            elif "contenedor" in normalized_key:
                technical["container"] = value
                title_metadata.append(f"[{value}]")
                if "mkv" in value_lower: tags_list.append("MKV")
                elif "mp4" in value_lower: tags_list.append("MP4")
                elif "avi" in value_lower: tags_list.append("AVI")
                elif "flv" in value_lower: tags_list.append("FLV")
                elif "ogm" in value_lower: tags_list.append("OGM")
                if "softsubs" in value_lower: tags_list.append("Softsubs")
                if "hardsubs" in value_lower: tags_list.append("Hardsubs")
                if "remux" in value_lower: tags_list.append("Remux")
            elif "caracteristica" in normalized_key:
                technical["features"] = value
                if "ordered chapters" in value_lower: tags_list.append("Ordered Chapters")
                if "softsubs" in value_lower: tags_list.append("Softsubs")
                if "hardsubs" in value_lower: tags_list.append("Hardsubs")
            elif "descarga directa" in normalized_key:
                forum_link = cols[1].find("a", href=re.compile(r"showthread\.php", re.IGNORECASE))
                forum_url = self._sanitize_remote_url(
                    forum_link.get("href") if forum_link else None,
                    allowed_hosts=frozenset({"foro.unionfansub.com"}),
                    allowed_query_keys=frozenset({"tid"}),
                )
                observed_fields.add("forum_url")

        if technical_rows_seen == 0:
            warnings.append("La ficha técnica no contenía campos reconocibles.")
        elif not technical_complete:
            warnings.append("La ficha técnica contenía campos vacíos y quedó incompleta.")
            technical = {}
            title_metadata = []
            tags_list = []
        else:
            observed_fields.add("tags")

        if forum_url is None:
            any_thread_link = soup.find('a', title=re.compile(r'^Descarga Directa en el Foro$', re.I), href=True)
            if any_thread_link:
                forum_url = self._sanitize_remote_url(
                    any_thread_link.get("href"),
                    allowed_hosts=frozenset({"foro.unionfansub.com"}),
                    allowed_query_keys=frozenset({"tid"}),
                )
                observed_fields.add("forum_url")
        if forum_url is not None:
            from core.app.indexers.forum import reference_id
            thread_id = reference_id(forum_url, base=DETAILS_BASE_URL, host='foro.unionfansub.com',
                                     path='/showthread.php', parameter='tid')
            forum_url = f'https://foro.unionfansub.com/showthread.php?tid={thread_id}' if thread_id else None
        # Ausencia observada permite limpiar una URL antigua incorrecta al rehidratar.
        observed_fields.add('forum_url')

        tracker_seeders = None
        tracker_leechers = None
        peer_container = soup.find(id="cpeerlist")
        if peer_container:
            peer_text = peer_container.get_text(" ", strip=True).lower()
            seed_match = re.search(r"(\d[\d\.,]*)\s*semilla", peer_text, re.IGNORECASE)
            leech_match = re.search(r"(\d[\d\.,]*)\s*leecher", peer_text, re.IGNORECASE)
            if seed_match:
                tracker_seeders = self._parse_tracker_int(seed_match.group(1))
                observed_fields.add("tracker_seeders")
            if leech_match:
                tracker_leechers = self._parse_tracker_int(leech_match.group(1))
                observed_fields.add("tracker_leechers")

        freeleech_marker = soup.find(string=re.compile(r"FREEleech", re.IGNORECASE))
        freeleech_present = freeleech_marker is not None
        freeleech_until = None
        if freeleech_present:
            marker_text = str(freeleech_marker).strip()
            duration = re.search(
                r"FREEleech\s+durante\s*(?:(\d+)\s*d[ií]as?)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?",
                marker_text,
                re.IGNORECASE,
            )
            if duration:
                days = int(duration.group(1) or 0)
                hours = int(duration.group(2) or 0)
                minutes = int(duration.group(3) or 0)
                total_seconds = days * 86400 + hours * 3600 + minutes * 60
                if total_seconds > 0:
                    base_time = scraped_at
                    if base_time.tzinfo is not None:
                        base_time = base_time.astimezone(timezone.utc).replace(tzinfo=None)
                    freeleech_until = base_time + timedelta(seconds=total_seconds)
            if freeleech_until is None:
                warnings.append("Se observó freeleech, pero no se pudo calcular su vencimiento.")

        file_entries = None
        embedded_filelist = soup.find(id="cfilelist")
        if embedded_filelist:
            file_entries, embedded_was_truncated = self._parse_file_entries_container(embedded_filelist)
            if embedded_was_truncated:
                warnings.append("El filelist embebido supera 5000 archivos y quedó incompleto.")
                file_entries = None
            if file_entries is None and file_count == 0 and not embedded_was_truncated:
                file_entries = tuple()
            if (
                file_entries is not None
                and file_count is not None
                and len(file_entries) != file_count
            ):
                warnings.append(
                    "El filelist embebido quedó incompleto: "
                    f"se anunciaron {file_count} archivos y se obtuvieron {len(file_entries)}."
                )
                file_entries = None
            if file_entries is not None:
                observed_fields.add("file_entries")

        if size_bytes is None:
            warnings.append("La ficha no contiene un tamaño de torrent reconocible.")
        if published_at is None:
            warnings.append("La fecha de publicación no está presente o no se pudo interpretar.")

        formatted_fansub = self._extract_fansub_from_details(html_content)
        if formatted_fansub:
            observed_fields.add("fansub")

        tracker_metadata = {
            "version": TRACKER_METADATA_VERSION,
            "scrape_revision": self.SCRAPE_REVISION,
        }
        if technical_rows_seen > 0 and technical_complete:
            tracker_metadata["technical"] = technical
        present_metadata = {
            "category": category,
            "torrent_filename": torrent_filename,
            "uploader": uploader,
            "views": views,
            "hits": hits,
            "grabs": grabs,
            "file_count": file_count,
            "last_seed": last_seed,
        }
        tracker_metadata.update({
            key: value
            for key, value in present_metadata.items()
            if value is not None
        })
        if size_bytes is not None and size_source is not None:
            tracker_metadata["size"] = {"bytes": size_bytes, "source": size_source}
        if len(tracker_metadata) > 2:
            observed_fields.add("tracker_metadata")

        return TrackerSnapshot(
            source_guid=source_guid,
            tracker_title=tracker_title,
            scrape_revision=self.SCRAPE_REVISION,
            scraped_at=scraped_at,
            tracker_metadata=tracker_metadata,
            fansub=formatted_fansub,
            description=description,
            forum_url=forum_url,
            screenshots=screenshots,
            size_bytes=size_bytes,
            size_source=size_source,
            published_at=published_at,
            tracker_seeders=tracker_seeders,
            tracker_leechers=tracker_leechers,
            freeleech_present=freeleech_present,
            freeleech_until=freeleech_until,
            file_entries=file_entries,
            extra_info=" ".join(title_metadata),
            tags=tuple(dict.fromkeys(tags_list)),
            observed_fields=frozenset(observed_fields),
            partial=bool(warnings),
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------
    # Adapta HTML y GUID esperado opcional a la API dict histórica y devuelve
    # claves legacy más presencia/revisión/metadata tipadas. No hace red/DB ni
    # muta entradas, aunque el parser de fecha/zona puede escribir warnings y
    # usa el reloj UTC al no recibir observed_at. Propaga InvalidTrackerSnapshot
    # y errores de DOM/serialización. Depende de _parse_ficha_snapshot y de
    # TrackerSnapshot.to_payload para construir el resultado.
    # ------------------------------------------------------------
    def _parse_ficha_metadata(
        self,
        html_content: str,
        expected_source_guid: Optional[str] = None,
    ) -> dict[str, Any]:
        return self._parse_ficha_snapshot(html_content, expected_source_guid).to_payload()

    # ------------------------------------------------------------
    # Completa un TrackerSnapshot usando cookie y AsyncClient suministrados,
    # y devuelve una copia nueva con filelist/portada observados o warnings.
    # Hace red secuencial al tracker/foro, envía la cookie al host previsto y
    # no cierra ni muta el cliente del caller; no escribe DB. HTTPError del
    # filelist y ausencias opcionales se convierten en partial+warnings, pero
    # paced_get comparte el ritmo con búsquedas/rehidratación concurrentes;
    # cancelación y errores inesperados de parser/DTO se propagan. Depende de
    # _parse_filelist_response, get_poster y dataclasses.replace, preservando
    # valores anteriores al no marcar colecciones incompletas como observadas.
    # Captura relaciones del mismo GET de portada, verificadas por source_guid;
    # no recorre destinos ni convierte relaciones narrativas en identificaciones.
    # forum_cache prestada pertenece al job acotado; evita repetir un hilo para
    # sus torrents audio/vídeo y solo reutiliza observaciones con pertenencia.
    # Los archivos salen de la ficha; si no los trae, del hilo cuando su recuento
    # coincide con el anunciado (_forum_file_entries), y solo si falta se pide
    # filelist.php. Con lista en ambos, prevalece la ficha y la diferencia se
    # registra. La lista del hilo no se copia a tracker_metadata.
    # ------------------------------------------------------------
    async def _complete_optional_snapshot_resources(
        self,
        snapshot: TrackerSnapshot,
        cookie_string: str,
        client: httpx.AsyncClient,
        *, forum_cache=None,
    ) -> TrackerSnapshot:
        warnings = list(snapshot.warnings)
        observed_fields = set(snapshot.observed_fields)
        file_entries = snapshot.file_entries
        poster_url = snapshot.poster_url
        tracker_metadata = dict(snapshot.tracker_metadata)
        forum_url = snapshot.forum_url
        if snapshot.forum_url is None:
            tracker_metadata['forum'] = dict(version=1, verified=False, relations=[], torrent_ids=[])
            observed_fields.add('tracker_metadata')

        expected_file_count = snapshot.tracker_metadata.get("file_count")
        if snapshot.forum_url:
            observation = {}
            poster_url = await self.get_poster(snapshot.forum_url, cookie_string, client=client,
                source_guid=snapshot.source_guid, observation=observation, forum_cache=forum_cache)
            forum_files = self._forum_file_entries(
                (observation.pop('files', None) or {}).get(snapshot.source_guid), expected_file_count)
            if file_entries is None and forum_files is not None:
                file_entries = forum_files
                observed_fields.add("file_entries")
            elif forum_files is not None and {item.path for item in forum_files} != {item.path for item in file_entries}:
                logger.warning('La lista de archivos del hilo difiere de la ficha; se conserva la ficha | guid=UNF-%s',
                    snapshot.source_guid, extra={'category': 'INDEXER'})
            if observation.get('verified') is True:
                tracker_metadata['forum'] = observation
                forum_url = observation['url']
                observed_fields.add('tracker_metadata')
                logger.debug('Relaciones del foro observadas | guid=UNF-%s | relaciones=%s | torrents=%s',
                    snapshot.source_guid, len(observation['relations']), len(observation['torrent_ids']), extra={'category': 'INDEXER'})
            elif observation.get('verified') is False:
                forum_url = None
                tracker_metadata['forum'] = dict(version=1, verified=False, relations=[], torrent_ids=[])
                observed_fields.update(('forum_url', 'tracker_metadata'))
            if poster_url is not None:
                observed_fields.add("poster_url")
            else:
                warnings.append("La ficha del foro no aportó una portada válida.")

        if file_entries is None:
            filelist_url = (
                f"https://torrent.unionfansub.com/filelist.php?"
                f"id={snapshot.source_guid}&ajax=1"
            )
            headers = self._get_base_headers()
            headers["Cookie"] = cookie_string
            headers["Host"] = "torrent.unionfansub.com"
            try:
                response = await self._tracker_get(client,
                    filelist_url,
                    headers=headers,
                    timeout=30.0,
                    follow_redirects=False,
                )
                if response.status_code == 302:
                    warnings.append("El filelist redirigió a autenticación.")
                else:
                    response.raise_for_status()
                    parsed_entries, filelist_warning = self._parse_filelist_response(
                        response.text,
                        expected_file_count=expected_file_count,
                    )
                    if parsed_entries is not None:
                        file_entries = parsed_entries
                        observed_fields.add("file_entries")
                    if filelist_warning:
                        warnings.append(filelist_warning)
            except httpx.HTTPError as exc:
                warnings.append(f"No se pudo obtener el filelist: {type(exc).__name__}.")

        return replace(
            snapshot,
            poster_url=poster_url,
            file_entries=file_entries,
            tracker_metadata=tracker_metadata,
            forum_url=forum_url,
            observed_fields=frozenset(observed_fields),
            partial=bool(warnings),
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------
    # Recibe usuario/contraseña y devuelve cookie de sesión o None ante fallo.
    # Abre/cierra AsyncClient para autenticar en el foro y acceder al tracker;
    # registra diagnóstico saneado y captura excepciones de la operación. No
    # persiste credenciales: el caller cifra/guarda la cookie válida. Depende de
    # cabeceras del adaptador y HTTPX.
    # ------------------------------------------------------------
    async def login(self, username: str, password: str) -> Optional[str]:
        tracker_url = "https://torrent.unionfansub.com/index.php"
        login_url = "https://foro.unionfansub.com/member.php"
        headers = self._get_base_headers()

        try:
            async with httpx.AsyncClient(follow_redirects=True, headers=headers, timeout=30.0) as client:
                logger.info(f"[INDEXER] [{self.name}] Visitando tracker para obtener cookies iniciales.")
                await client.get(tracker_url)

                payload = {
                    "action": "do_login", "url": "//torrent.unionfansub.com/",
                    "quick_login": "1", "quick_username": username,
                    "quick_password": password, "submit": "Iniciar sesion", "quick_remember": "yes"
                }

                client.headers.update({
                    "Origin": "https://torrent.unionfansub.com",
                    "Referer": "https://torrent.unionfansub.com/",
                    "Content-Type": "application/x-www-form-urlencoded"
                })

                await client.post(login_url, data=payload)

                full_cookie_string = "; ".join([f"{name}={value}" for name, value in client.cookies.items()])

                if "mybbuser" in full_cookie_string:
                    logger.info(f"[INDEXER] [{self.name}] Login exitoso. Cookie 'mybbuser' generada.")
                    return full_cookie_string
                return None
        except Exception as e:
            logger.error(f"[INDEXER] [{self.name}] Error de red durante el login: {e}")
            return None

    # ------------------------------------------------------------
    # Comprueba una cookie mediante GET al explorador y valida también
    # el contrato HTML autenticado. Abre/cierra un cliente HTTP local,
    # devuelve False ante redirects, login servido con 200 o errores de
    # red y depende de _is_authenticated_tracker_page para la estructura.
    # paced_get comparte el ritmo de raspado incluso durante pruebas de conexión.
    # Actualiza `availability`: error de red, 5xx o página sin el marco del sitio
    # (y sin formulario de login) marcan el tracker como caído; una página válida
    # lo marca disponible. Una cookie caducada no cuenta como caída, ni una que no
    # puede ir en una cabecera (LocalProtocolError: el fallo es local y la petición
    # no llega a salir). La usan test_indexer, toggle_indexer, save_indexer y check_trackers.
    # ------------------------------------------------------------
    async def test_connection(self, cookie_string: str) -> bool:
        url = "https://torrent.unionfansub.com/browse.php"
        headers = self._get_base_headers()
        headers["Cookie"] = cookie_string
        headers["Host"] = "torrent.unionfansub.com"

        try:
            async with httpx.AsyncClient(follow_redirects=False) as client:
                resp = await paced_get(client, url, headers=headers, timeout=10.0)
        except httpx.LocalProtocolError:
            return False
        except httpx.TransportError as error:
            availability.mark_down(self.identifier, type(error).__name__)
            return False
        except (httpx.HTTPError, ValueError):
            return False
        if resp.status_code >= 500:
            availability.mark_down(self.identifier, f'http_{resp.status_code}')
            return False
        if resp.status_code == 200 and not has_site_chrome(resp.text):
            if not self._looks_like_login_page(BeautifulSoup(resp.text or '', 'lxml')):
                availability.mark_down(self.identifier, 'pagina_de_error')
            return False
        if resp.status_code != 200:
            return False
        availability.mark_up(self.identifier)
        return self._is_authenticated_tracker_page(resp.text)

    # ------------------------------------------------------------
    # Sonda mínima: GET al explorador sin consulta con las mismas cabeceras.
    # Devuelve True si responde 200 con el explorador autenticado. Solo se usa
    # tras un fallo, nunca en el camino normal. Depende de paced_get y
    # _is_authenticated_tracker_page. La usan _tracker_get y _raise_invalid_page.
    # ------------------------------------------------------------
    async def _probe_tracker(self, client, headers):
        try:
            probe = await paced_get(client, 'https://torrent.unionfansub.com/browse.php',
                headers=dict(headers or {}), timeout=10.0, follow_redirects=False)
        except httpx.HTTPError:
            return False
        return probe.status_code == 200 and self._is_authenticated_tracker_page(probe.text)

    # ------------------------------------------------------------
    # GET a torrent.unionfansub.com con el ritmo compartido y control de
    # disponibilidad. Si el tracker está marcado como caído y su espera no ha
    # vencido, lanza TrackerUnavailable sin tocar la red. Ante error de
    # transporte o 5xx lanza una sonda: si el explorador responde, el fallo es
    # de esta petición y se conserva el comportamiento de siempre (se relanza el
    # error httpx o se devuelve la respuesta para su raise_for_status); si
    # tampoco responde, marca caída y lanza TrackerUnavailable. Una página 200
    # propia del sitio marca disponible. El contenido no se valida aquí: cada
    # caller usa su validador y, si lo rechaza, llama a _raise_invalid_page.
    # Las redirecciones (302 a login) se devuelven tal cual. Depende de
    # paced_get, _probe_tracker, has_site_chrome y availability. La usan
    # _search_internal, _obtain_search_result, rehydrate_torrent y el filelist
    # de _complete_optional_snapshot_resources.
    # ------------------------------------------------------------
    async def _tracker_get(self, client, url, **kwargs):
        if availability.blocked(self.identifier):
            raise TrackerUnavailable('El tracker no está disponible; se reintentará más tarde.')
        try:
            response = await paced_get(client, url, **kwargs)
        except httpx.TransportError as error:
            if await self._probe_tracker(client, kwargs.get('headers')):
                raise
            availability.mark_down(self.identifier, type(error).__name__)
            raise TrackerUnavailable('El tracker no respondió.') from None
        if response.status_code >= 500:
            if await self._probe_tracker(client, kwargs.get('headers')):
                return response
            availability.mark_down(self.identifier, f'http_{response.status_code}')
            raise TrackerUnavailable('El tracker devolvió un error de servidor.')
        if response.status_code == 200 and has_site_chrome(response.text):
            availability.mark_up(self.identifier)
        return response

    # ------------------------------------------------------------
    # Decide qué significa una página que el validador del caller rechazó. Si es
    # el login o una página propia del sitio con otra estructura, lanza
    # InvalidTrackerSnapshot(message) como hasta ahora. Si no es una página del
    # sitio (error PHP, Redis, proxy…), la contrasta con _probe_tracker: con la
    # sonda válida el tracker funciona y la culpa es de esta petición (lanza
    # `rejected`: TrackerQueryRejected en listados, InvalidTrackerSnapshot en
    # fichas); si la sonda también falla, marca caída y lanza TrackerUnavailable.
    # Depende de _probe_tracker, has_site_chrome, _looks_like_login_page y
    # availability. La usan _search_internal, _obtain_search_result y
    # rehydrate_torrent.
    # ------------------------------------------------------------
    async def _raise_invalid_page(self, client, headers, text, message, *, rejected=InvalidTrackerSnapshot):
        if has_site_chrome(text) or self._looks_like_login_page(BeautifulSoup(text or '', 'lxml')):
            raise InvalidTrackerSnapshot(message)
        if await self._probe_tracker(client, headers):
            availability.mark_up(self.identifier)
            raise rejected('El tracker no pudo procesar esta petición.')
        availability.mark_down(self.identifier, 'pagina_de_error')
        raise TrackerUnavailable('El tracker devolvió una página de error.')

    # ------------------------------------------------------------
    # Extrae del HTML autenticado y devuelve dicts de descubrimiento con GUID,
    # título, fansub y URL details saneada; filas cortas, URLs ajenas e IDs no
    # numéricos se omiten. Construye un DOM local pero no hace red/DB, logging
    # ni muta la entrada. Errores inesperados de BeautifulSoup, urllib o helpers
    # se propagan. Depende de _extract_fansub_from_list_row,
    # _build_original_title, _sanitize_remote_url, urllib.parse y GUID_PREFIX;
    # tamaño/swarm se obtienen después desde el snapshot details. La URL conserva
    # solo «id»: «hit» sumaría una visita al contador público de la ficha.
    # «category» es el número de categoría del enlace de la fila (None si la fila no lo trae).
    # «pinned» marca las filas doradas (freeleech), que el tracker fija arriba del listado.
    # ------------------------------------------------------------
    def _parse_search_rows(self, html_content: str) -> list[dict]:
        soup = BeautifulSoup(html_content, "lxml")
        torrents_table = soup.find("table", class_="tlist")
        if not torrents_table:
            return []

        parsed_rows = []
        for row in torrents_table.find_all("tr")[1:]:
            cols = row.find_all("td")
            if len(cols) < 11:
                continue

            title_tag = cols[1].find("b", class_="name")
            title = title_tag.text.strip() if title_tag else "Sin titulo"

            formatted_fansub = self._extract_fansub_from_list_row(cols[1], title)
            original_title = self._build_original_title(formatted_fansub, title)

            details_link = cols[1].find("a", href=re.compile(r"details\.php", re.IGNORECASE))
            details_url = self._sanitize_remote_url(
                details_link.get("href") if details_link else None,
                allowed_hosts=frozenset({"torrent.unionfansub.com"}),
                allowed_query_keys=frozenset({"id"}),
            )
            details_params = urllib.parse.parse_qs(urllib.parse.urlparse(details_url or "").query)
            torrent_id = str((details_params.get("id") or [""])[0])
            if not details_url or not torrent_id.isdigit():
                continue

            category_link = cols[0].find("a", href=re.compile(r"cat=[0-9]+"))
            category = re.search(r"cat=([0-9]+)", category_link.get("href")) if category_link else None
            parsed_rows.append({
                "category": category.group(1) if category else None,
                "guid": f"{self.GUID_PREFIX}-{torrent_id}",
                "source_guid": torrent_id,
                "fansub": formatted_fansub,
                "raw_title": title,
                "original_title": original_title,
                "details_url": details_url,
                "pinned": any("gold" in (tag.get("class") or []) for tag in (row, cols[0], cols[1])),
            })

        return parsed_rows

    # ------------------------------------------------------------
    # Lee una página del listado de anime sin texto de búsqueda. Recibe AsyncClient
    # del caller, cookie y número de página; devuelve (filas, hay_siguiente) con las
    # filas de _parse_search_rows de categorías de anime. Una redirección o una
    # página ajena lanzan InvalidTrackerSnapshot; un tracker caído,
    # TrackerUnavailable. Solo hace GET, sin escribir en la base de datos. Depende de
    # _tracker_get, _raise_invalid_page y _has_next_search_page. La usa
    # RecentUploads.listing.
    # ------------------------------------------------------------
    async def recent_page(self, client, cookie_string: str, page: int) -> tuple[list[dict], bool]:
        headers = self._get_base_headers()
        headers["Cookie"] = cookie_string
        headers["Host"] = "torrent.unionfansub.com"
        categories = "".join(f"&c{number}=1" for number in self.ANIME_CATEGORIES)
        response = await self._tracker_get(client,
            f"https://torrent.unionfansub.com/browse.php?search=&incldead=0{categories}&page={page}", headers=headers)
        if response.status_code == 302:
            raise InvalidTrackerSnapshot("El tracker redirigió a autenticación al abrir el listado.")
        response.raise_for_status()
        if not self._is_authenticated_tracker_page(response.text):
            await self._raise_invalid_page(client, headers, response.text,
                "El listado no contiene la estructura autenticada esperada.", rejected=TrackerQueryRejected)
        rows = [row for row in self._parse_search_rows(response.text)
                if row["category"] in (None, *self.ANIME_CATEGORIES)]
        return rows, self._has_next_search_page(response.text, page)

    # ------------------------------------------------------------
    # Detecta enlaces a páginas posteriores del propio browse, incluidas URLs
    # relativas de query. Ignora foros/otros hosts y valores inválidos para no
    # prolongar búsquedas por paginadores ajenos. Recibe HTML/página y devuelve
    # bool; BeautifulSoup/urllib locales, sin HTTP ni límites de página.
    # ------------------------------------------------------------
    def _has_next_search_page(self, html_content: str, current_page: int) -> bool:
        soup = BeautifulSoup(html_content, "lxml")
        for link in soup.find_all("a", href=True):
            href = link.get("href") or ""
            try:
                parsed = urllib.parse.urlparse(href)
                if parsed.netloc and parsed.hostname != 'torrent.unionfansub.com':
                    continue
            except ValueError:
                continue
            if parsed.path not in ('', 'browse.php', '/browse.php'):
                continue
            params = urllib.parse.parse_qs(parsed.query)
            for raw_page in params.get("page", []):
                if raw_page.isascii() and raw_page.isdecimal() and len(raw_page) <= 10 and int(raw_page) > current_page:
                    return True
        return False

    # ------------------------------------------------------------
    # Compara tiempo monotónico con presupuesto del caller, reservando margen
    # de retorno. Si queda menos margen no concede un segundo extra de I/O.
    # None/no positivo conserva modo legacy sin límite; función pura, sin red.
    # ------------------------------------------------------------
    def _is_deadline_reached(self, started_at: float, deadline_seconds: Optional[float]) -> bool:
        if not deadline_seconds or deadline_seconds <= 0:
            return False
        effective_deadline = max(0.0, deadline_seconds - self.TORZNAB_DEADLINE_SAFETY_MARGIN_SECONDS)
        return (time.monotonic() - started_at) >= effective_deadline

    # ------------------------------------------------------------
    # Proyecta una fila TorrentCache ya existente al dict compatible de
    # búsqueda sin afirmar que hubo scraping remoto. Recibe la fila y
    # fallbacks de identidad/título/fansub, devuelve un payload nuevo y no
    # modifica DB ni hace I/O. Conserva métricas tracker separadas de qB y
    # omite el estado freeleech si nunca se observó; una fecha legacy implica
    # presencia verdadera. Solo depende del modelo TorrentCache y de
    # _format_datetime_to_rfc; una fila incompatible propaga su error al caller.
    # ------------------------------------------------------------
    def _build_cached_search_result(
        self,
        db_torrent: TorrentCache,
        source_guid: str,
        original_title: str,
        incoming_fansub: str,
    ) -> dict[str, Any]:
        cached_original_title = db_torrent.original_title or original_title
        published_at = getattr(db_torrent, "published_at", None)
        raw_size_bytes = getattr(db_torrent, "size_bytes", None)
        cached_size_bytes = (
            int(raw_size_bytes)
            if isinstance(raw_size_bytes, int) and not isinstance(raw_size_bytes, bool) and raw_size_bytes > 1
            else None
        )

        if hasattr(db_torrent, "tracker_seeders"):
            tracker_seeders = getattr(db_torrent, "tracker_seeders", None)
            tracker_leechers = getattr(db_torrent, "tracker_leechers", None)
        else:
            tracker_seeders = getattr(db_torrent, "peers_seeds", None)
            tracker_leechers = getattr(db_torrent, "peers_leechs", None)

        result: dict[str, Any] = {
            "guid": db_torrent.guid,
            "source_guid": db_torrent.source_guid or source_guid,
            "tracker_title": getattr(db_torrent, "tracker_title", None),
            "original_title": cached_original_title,
            "title": db_torrent.enriched_title or cached_original_title,
            "description": db_torrent.description,
            "poster_url": db_torrent.poster_url,
            "forum_url": getattr(db_torrent, "forum_url", None),
            "screenshots_json": getattr(db_torrent, "screenshots_json", None),
            "tracker_metadata_json": getattr(db_torrent, "tracker_metadata_json", None),
            "file_entries_json": getattr(db_torrent, "file_entries_json", None),
            "size_bytes": cached_size_bytes,
            "tracker_seeders": tracker_seeders,
            "tracker_leechers": tracker_leechers,
            "seeders": tracker_seeders,
            "leechers": tracker_leechers,
            "published_at": published_at,
            "publish_date": self._format_datetime_to_rfc(published_at),
            "last_scraped_at": getattr(db_torrent, "last_scraped_at", None),
            "scrape_revision": getattr(db_torrent, "scrape_revision", 0),
            "freeleech_until": db_torrent.freeleech_until,
            "raw_filenames": db_torrent.raw_filenames,
            "tags": db_torrent.tags,
            "fansub": db_torrent.fansub_name or incoming_fansub,
            "partial": False,
            "warnings": [],
            "scraped_from_tracker": False,
        }

        cached_freeleech = getattr(db_torrent, "tracker_freeleech", None)
        if cached_freeleech is None and db_torrent.freeleech_until is not None:
            cached_freeleech = True
        if cached_freeleech is not None:
            result["freeleech_present"] = bool(cached_freeleech)
            result["tracker_freeleech"] = bool(cached_freeleech)

        return result

    # ------------------------------------------------------------
    # Lee UNA ficha actual por GUID y la proyecta sin ORM fuera de la sesión.
    # Se ejecuta mediante database_call dentro de ficha_guard, después de esperar
    # a otros raspados. Ausencia devuelve None; no red, guardado ni frescura falsa.
    # ------------------------------------------------------------
    def _cached_search_result(self, item):
        with Session(engine) as session:
            row = session.get(TorrentCache, item['guid'])
            return self._build_cached_search_result(row, item['source_guid'],
                item['original_title'], item['fansub']) if row else None

    # ------------------------------------------------------------
    # Obtiene una ficha aceptada: caché actual o details/AJAX/foro validados.
    # Mantiene exclusión por GUID hasta que el callback async confirma el guardado;
    # otro consumidor podrá releer entonces la fila sin repetir HTTP. Clientes son
    # del caller, SQL fuera del loop y cerrado durante red. Fallos remotos se
    # propagan; fallo del callback es IndexerResultError, nunca un error de parser.
    # Cancelación se propaga, drena SQL iniciado y libera ficha_guard.
    # ------------------------------------------------------------
    async def _obtain_search_result(self, item, client, headers, cookie_string, on_result):
        from services.metadata.catalog import database_call
        guid, source_guid = item['guid'], item['source_guid']
        async with ficha_guard(engine, guid):
            result = await database_call(self._cached_search_result, item)
            if result is not None:
                logger.debug('Ficha desde caché (sin nuevo raspado) | guid=%s', guid, extra={'category': 'INDEXER'})
            else:
                logger.debug('Raspado iniciado | guid=%s', guid, extra={'category': 'INDEXER'})
                details_url = item.get('details_url') or f'https://torrent.unionfansub.com/details.php?id={source_guid}'
                response = await self._tracker_get(client, details_url, headers=headers,
                    timeout=30.0, follow_redirects=False)
                if response.status_code == 302:
                    raise InvalidTrackerSnapshot('El tracker redirigió a autenticación al abrir details.php.')
                response.raise_for_status()
                try:
                    snapshot = self._parse_ficha_snapshot(response.text, expected_source_guid=source_guid)
                except InvalidTrackerSnapshot as error:
                    await self._raise_invalid_page(client, headers, response.text, str(error))
                if snapshot.size_bytes is None:
                    raise InvalidTrackerSnapshot('La ficha nueva no tiene un tamaño verificable y no se publicará.')
                snapshot = await self._complete_optional_snapshot_resources(snapshot, cookie_string, client)
                fansub = snapshot.fansub or item['fansub'] or self._format_fansub_label('Union Fansub')
                original = self._build_original_title(fansub, snapshot.tracker_title or item['raw_title'])
                result = snapshot.to_payload()
                result.update(guid=guid, source_guid=source_guid, original_title=original,
                    title=f'{original} {snapshot.extra_info}'.strip(), fansub=fansub)
                logger.info('Raspado obtenido | guid=%s | bytes=%s | parcial=%s',
                    guid, snapshot.size_bytes, snapshot.partial, extra={'category': 'INDEXER'})
            if on_result is not None:
                try:
                    await on_result(result)
                except Exception:
                    raise IndexerResultError('No se pudo confirmar la ficha obtenida.') from None
            return result

    # ------------------------------------------------------------
    # Busca query con cookie y deadline opcional, y devuelve una lista de
    # payloads legacy desde caché o snapshots remotos; el corte puede producir
    # una lista parcial. Abre/cierra un AsyncClient, hace red, una lectura
    # SQLite corta, pausas de cortesía y logging. on_result confirma cada ficha
    # antes de avanzar; sin callback conserva contrato legacy sin persistencia.
    # Los fallos por ficha se registran y omiten; cualquier fallo global,
    # incluido auth/HTTP/DB/parser, se registra y se normaliza a [] en legacy;
    # strict_errors eleva error cerrado para la búsqueda. Recorre todas las páginas con
    # consulta hasta agotar paginador/plazo; RSS queda en primera página. No hay
    # máximo numérico salvo max_results explícito de un caller legacy. Con callback
    # devuelve solo GUIDs confirmados; payload completo se libera por ficha.
    # Parcial explícito si hay corte/fichas fallidas; caller aporta presupuesto.
    # Depende de
    # parsers de listado/details, control de deadline, Session/TorrentCache,
    # _build_cached_search_result y _complete_optional_snapshot_resources.
    # Trazabilidad por GUID distingue hit local y raspado remoto, sin cookies.
    # paced_get serializa páginas/details/AJAX/foro entre búsquedas y deja la pausa configurada;
    # la espera comparte el deadline externo y no bloquea el event loop. Antes de cada
    # página y ficha, wait_turn cede el tracker si hay trabajo de Sonarr en curso.
    # title_match descarta <70% desde listado antes de SQL/details; RSS se omite.
    # filter_aliases contiene nombres Sonarr de la misma serie, solo datos locales
    # para el prefiltro; no causa nuevas peticiones ni asigna TVDB/temporada.
    # Procesa una página cada vez. skip_guids evita repetir GUIDs ya entregados
    # por aliases del mismo contexto. Fallos tardíos conservan resultados ya
    # confirmados como parciales; cero resultados ante fallo sigue siendo error.
    # phrase=True envía la consulta entre comillas (frase exacta del buscador
    # MySQL del tracker, que además mira el nombre del torrent y el título
    # original). Se quitan comillas internas; el prefiltro usa el texto original.
    # El prefiltro es silencioso: una línea INFO por página con el resumen y el
    # detalle de cada descarte solo en DEBUG. Deja de paginar si una página
    # repite exactamente otra anterior o, en modo frase, si no trae ninguna fila
    # aceptada ni ya entregada (la frase solo coincide ya con fichas ajenas).
    # ------------------------------------------------------------
    async def _search_internal(self, query: str, cookie_string: str, deadline_seconds: Optional[float] = None, *, strict_errors=False, max_results=None, filter_aliases=(), on_result=None, skip_guids=(), phrase=False) -> List[Dict[str, Any]]:
        sent_query = query
        if phrase and query and query.strip():
            sent_query = '"' + ' '.join(query.replace('"', ' ').split()) + '"'
        encoded_query = urllib.parse.quote_plus(sent_query) if query else ""
        categories = "".join(f"&c{number}=1" for number in self.ANIME_CATEGORIES)
        headers = self._get_base_headers()
        headers["Cookie"] = cookie_string
        headers["Host"] = "torrent.unionfansub.com"
        started_at = time.monotonic()
        timed_out = False
        deadline_mode = bool(deadline_seconds and deadline_seconds > 0)

        logger.debug('Búsqueda en el tracker iniciada | consulta=%s | limite=%s',
            sent_query, f'{deadline_seconds:.0f}s' if deadline_mode else 'sin límite', extra={'category': 'INDEXER'})

        results = SearchResults()
        accepted_rows = deep_scrape_errors = 0
        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
                seen_page_guids = set()
                page_signatures = set()

                has_search_query = bool(query and query.strip())
                page = 0

                while True:
                    await wait_turn()
                    if self._is_deadline_reached(started_at, deadline_seconds):
                        timed_out = True
                        logger.warning('Corte por tiempo en la paginación | consulta=%s | pagina=%s | aceptadas=%s',
                            sent_query, page, accepted_rows, extra={'category': 'INDEXER'})
                        break
                    url = f"https://torrent.unionfansub.com/browse.php?search={encoded_query}&incldead=0{categories}&page={page}"
                    logger.debug('Solicitando página del tracker | consulta=%s | pagina=%s',
                        sent_query or 'novedades', page, extra={'category': 'INDEXER'})
                    resp = await self._tracker_get(client, url, headers=headers)
                    if resp.status_code == 302:
                        raise Exception("El tracker rechazo la cookie (Redireccion 302).")
                    resp.raise_for_status()

                    if not self._is_authenticated_tracker_page(resp.text):
                        await self._raise_invalid_page(client, headers, resp.text,
                            "El explorador no contiene la estructura autenticada esperada.",
                            rejected=TrackerQueryRejected)

                    if "No se ha encontrado nada" in resp.text:
                        if page == 0:
                            return results
                        break

                    page_rows = self._parse_search_rows(resp.text)
                    new_rows = 0
                    rejected_rows = 0
                    known_rows = 0
                    signature = tuple(item.get("guid") for item in page_rows)
                    repeated_page = bool(signature) and signature in page_signatures
                    page_signatures.add(signature)
                    for item in page_rows if not repeated_page else ():
                        guid = item.get("guid")
                        if guid and (guid in seen_page_guids or guid in skip_guids):
                            known_rows += 1
                        if guid and guid not in seen_page_guids and guid not in skip_guids:
                            # Fila de otra categoría (novelas, música, manga…) aunque se
                            # pidió solo anime: se descarta sin raspar.
                            if item.get('category') not in (None, *self.ANIME_CATEGORIES):
                                rejected_rows += 1
                                logger.debug('Prefiltro descarta ficha | guid=%s | categoría=%s',
                                             guid, item['category'], extra={'category': 'INDEXER'})
                                continue
                            # Filtrar antes de leer caché o descargar details/AJAX.
                            from services.metadata.title_filter import title_match
                            accepted, score = title_match(query, item.get('raw_title') or item.get('original_title', ''), aliases=filter_aliases)
                            if not accepted:
                                rejected_rows += 1
                                logger.debug('Prefiltro descarta ficha | guid=%s | coincidencia=%.0f%% | umbral=70%%',
                                             guid, score * 100, extra={'category': 'INDEXER'})
                                continue
                            # Solo conservar IDs que pasaron el filtro: millones
                            # de descartes no deben acumularse durante paginación.
                            seen_page_guids.add(guid)
                            new_rows += 1
                            accepted_rows += 1
                            await wait_turn()
                            if self._is_deadline_reached(started_at, deadline_seconds):
                                timed_out = True
                                break
                            try:
                                result = await self._obtain_search_result(item, client, headers, cookie_string, on_result)
                                results.append({'guid': guid} if on_result is not None else result)
                            except (httpx.HTTPError, InvalidTrackerSnapshot, ValueError) as error:
                                deep_scrape_errors += 1
                                logger.error('Raspado fallido | guid=%s | motivo=%s',
                                    guid, type(error).__name__, extra={'category': 'INDEXER'})
                            if max_results is not None and accepted_rows >= max_results:
                                results.partial = True
                                break

                    has_next = self._has_next_search_page(resp.text, page)
                    # Corte de paginación: una página repetida no aporta nada y, en
                    # modo frase, una página sin ninguna fila de la serie indica que
                    # la frase ya solo coincide con fichas ajenas.
                    stop = ('pagina_repetida' if repeated_page else
                            'sin_filas_de_la_serie' if phrase and has_next and page_rows
                            and not new_rows and not known_rows else None)
                    logger.info('Página del tracker | consulta=%s | pagina=%s | filas=%s | aceptadas=%s | ya_vistas=%s | descartadas=%s | siguiente=%s',
                        sent_query or 'novedades', page, len(page_rows), new_rows, known_rows, rejected_rows,
                        f'no ({stop})' if stop else 'sí' if has_next else 'no', extra={'category': 'INDEXER'})
                    if stop:
                        break
                    if timed_out or (max_results is not None and accepted_rows >= max_results):
                        results.partial = True
                        break
                    if not has_next:
                        break
                    if not has_search_query:
                        break
                    page += 1

            results.partial = results.partial or timed_out or deep_scrape_errors > 0
            if strict_errors and deep_scrape_errors and not results:
                raise IndexerSearchError("No se pudo obtener ninguna ficha válida del tracker.")
            logger.debug('Búsqueda en el tracker completada | consulta=%s | fichas=%s | errores_raspado=%s | corte_por_tiempo=%s | segundos=%.1f',
                sent_query, len(results), deep_scrape_errors, 'sí' if timed_out else 'no',
                time.monotonic() - started_at, extra={'category': 'INDEXER'})
            return results

        except IndexerResultError:
            if strict_errors:
                raise
            return []
        except (TrackerUnavailable, TrackerQueryRejected) as error:
            logger.warning('Búsqueda en el tracker interrumpida | consulta=%s | motivo=%s | fichas=%s',
                query, type(error).__name__, len(results), extra={'category': 'INDEXER'})
            if strict_errors and results:
                results.partial = True
                return results
            if strict_errors:
                raise
            return []
        except Exception as e:
            logger.error(f"[INDEXER] [{self.name}] Error de búsqueda: {type(e).__name__}")
            if strict_errors and results:
                results.partial = True
                return results
            if strict_errors:
                raise IndexerSearchError("El tracker no pudo completar la búsqueda.") from None
            return []

    # ------------------------------------------------------------
    # Recibe consulta y cookie; delega en _search_internal sin deadline explícito
    # y devuelve su colección compatible de resultados. El caller gestiona su
    # presupuesto superior. Conserva pacing, deduplicación y errores del scraper.
    # ------------------------------------------------------------
    async def search(self, query: str, cookie_string: str) -> List[Dict[str, Any]]:
        return await self._search_internal(query, cookie_string, deadline_seconds=None)

    # ------------------------------------------------------------
    # Wrapper compatible: recibe consulta/cookie y devuelve resultados de
    # _search_internal con TORZNAB_DEADLINE_SECONDS. Comparte parser, pacing,
    # caché y parcialidad del adaptador; no posee el productor supervisado ni
    # garantiza completar todas las páginas dentro del request.
    # ------------------------------------------------------------
    async def search_with_deadline(self, query: str, cookie_string: str) -> List[Dict[str, Any]]:
        return await self._search_internal(query, cookie_string, deadline_seconds=self.TORZNAB_DEADLINE_SECONDS)

    supports_filter_aliases = True
    supports_phrase_search = True

    # ------------------------------------------------------------
    # Entrada de búsqueda: comparte presupuesto operativo restante con endpoints; sin corte
    # de filas por defecto. max_results opcional conserva callers explícitos.
    # Devuelve lista con flag parcial o error cerrado; _search_internal cierra
    # HTTP/SQL. La cancelación del timeout externo no se convierte en éxito vacío.
    # filter_aliases opcional conserva búsquedas legacy/literales sin alternativas.
    # on_result async entrega y confirma cada ficha; skip_guids contiene solo
    # GUIDs ya entregados por el contexto. Con callback devuelve referencias GUID
    # para no acumular snapshots. Errores/cancelación siguen al caller.
    # phrase lo decide services.metadata.search.search_plan (frase o modo amplio).
    # ------------------------------------------------------------
    async def search_for_context(self, query, cookie_string, *, budget_seconds, max_results=None, filter_aliases=(), on_result=None, skip_guids=(), phrase=False):
        return await self._search_internal(query, cookie_string,
            deadline_seconds=budget_seconds, strict_errors=True, max_results=max_results,
            filter_aliases=filter_aliases, on_result=on_result, skip_guids=skip_guids, phrase=phrase)

    # ------------------------------------------------------------
    # Rehidrata source_guid con cookie, títulos fallback y AsyncClient opcional,
    # y devuelve payload snapshot compatible o None. Hace red y logging; usa el
    # cliente prestado sin cerrarlo o crea/cierra uno propio, nunca serializa la
    # cookie y no escribe DB ni avanza frescura. GUID/tamaño inválido, HTTP,
    # InvalidTrackerSnapshot y ValueError se normalizan a None (con log cuando
    # corresponde); cancelación y errores inesperados se propagan. Depende de
    # _parse_ficha_snapshot, _complete_optional_snapshot_resources, builders de
    # título y TrackerSnapshot.to_payload; opcionales no observados no se borran.
    # paced_get aplica el mismo ritmo global que las búsquedas Torznab/WebUI.
    # Cache de foro opcional del job se comparte entre fichas del mismo hilo.
    # ------------------------------------------------------------
    async def rehydrate_torrent(
        self,
        source_guid: str,
        cookie_string: str,
        base_title: str,
        current_original_title: str = "",
        client: Optional[httpx.AsyncClient] = None,
        *, forum_cache=None,
    ) -> Optional[Dict[str, Any]]:
        if not source_guid or not str(source_guid).isdigit():
            return None

        headers = self._get_base_headers()
        headers["Cookie"] = cookie_string
        headers["Host"] = "torrent.unionfansub.com"
        details_url = f"https://torrent.unionfansub.com/details.php?id={source_guid}"
        owns_client = client is None
        active_client = client or httpx.AsyncClient(follow_redirects=False, timeout=30.0)

        try:
            details_resp = await self._tracker_get(active_client,
                details_url,
                headers=headers,
                timeout=30.0,
                follow_redirects=False,
            )
            if details_resp.status_code == 302:
                raise InvalidTrackerSnapshot("El tracker redirigió a autenticación durante rehydrate.")
            details_resp.raise_for_status()

            try:
                snapshot = self._parse_ficha_snapshot(
                    details_resp.text,
                    expected_source_guid=str(source_guid),
                )
            except InvalidTrackerSnapshot as error:
                await self._raise_invalid_page(active_client, headers, details_resp.text, str(error))
            if snapshot.size_bytes is None:
                logger.warning(
                    f"[INDEXER] [{self.name}] Rehydrate rechazado sin tamaño "
                    f"para source_guid={source_guid}."
                )
                return None
            snapshot = await self._complete_optional_snapshot_resources(
                snapshot,
                cookie_string,
                active_client,
                forum_cache=forum_cache,
            )

            formatted_fansub = snapshot.fansub or self._format_fansub_label("Union Fansub")
            safe_base_title = (
                (snapshot.tracker_title or "").strip()
                or (base_title or "").strip()
                or (current_original_title or "").strip()
                or f"Torrent {source_guid}"
            )
            rebuilt_original_title = self._build_original_title(formatted_fansub, safe_base_title)
            enriched_title = f"{rebuilt_original_title} {snapshot.extra_info}".strip()

            payload = snapshot.to_payload()
            payload.update({
                "source_guid": str(source_guid),
                "fansub": formatted_fansub,
                "original_title": rebuilt_original_title,
            })
            if "tags" in snapshot.observed_fields:
                payload["title"] = enriched_title
            return payload
        except (httpx.HTTPError, InvalidTrackerSnapshot, ValueError) as e:
            logger.error(f"[INDEXER] [{self.name}] Error rehidratando ficha {source_guid}: {e}")
            return None
        finally:
            if owns_client:
                await active_client.aclose()

    # ------------------------------------------------------------
    # Obtiene desde url/cookie y AsyncClient opcional una URL de imagen
    # saneada o None. Hace red y logging, envía la cookie solo al host exacto
    # del foro y cierra únicamente el cliente creado aquí; no escribe DB ni
    # muta el cliente prestado. URL/login/redirect/portada inválidos y
    # HTTPError/ValueError se normalizan a None, mientras cancelación y errores
    # inesperados se propagan. Depende de _sanitize_remote_url,
    # _looks_like_login_page, selectores BeautifulSoup y httpx.AsyncClient.
    # Cada página/redirect usa paced_get para respetar el ritmo compartido.
    # Con source_guid exige correspondencia del primer post; observation opcional
    # recibe solo relaciones tipadas y URLs saneadas de esa misma respuesta.
    # Cache prestada conserva hasta 32 observaciones, sin HTML/cookies; sin GUID
    # permite descubrir IDs desde un hilo enlazado antes de validar sus details.
    # Antes de descargar consulta la tabla forum_thread (forum_cache.load_thread):
    # un hilo reciente que ya contiene la ficha pedida se reutiliza sin red. Tras
    # una observación válida la guarda (store_thread) con los archivos de cada
    # torrent en `files` (_parse_forum_file_lists). Un fallo de esa caché no
    # impide la descarga normal. Depende también de forum_cache y database_call.
    # ------------------------------------------------------------
    async def get_poster(
        self,
        url: str,
        cookie_string: str,
        client: Optional[httpx.AsyncClient] = None,
        *, source_guid: Optional[str] = None, observation: Optional[dict] = None, forum_cache=None,
    ) -> Optional[str]:
        safe_forum_url = self._sanitize_remote_url(
            url,
            allowed_hosts=frozenset({"foro.unionfansub.com"}),
            allowed_query_keys=frozenset({"tid"}),
        )
        if safe_forum_url is None:
            logger.warning(f"[INDEXER] [{self.name}] Se rechazó una URL de foro no permitida.")
            return None

        if forum_cache is not None and safe_forum_url in forum_cache:
            cached, poster = forum_cache[safe_forum_url]
            if source_guid is None or int(source_guid) in cached.get('torrent_ids', ()):
                if observation is not None:
                    observation.update(cached)
                return poster

        from core.app.indexers.forum_cache import thread_id, load_thread, store_thread
        from services.metadata.catalog import database_call
        tid = thread_id(safe_forum_url)
        wants_observation = source_guid is not None or observation is not None
        if tid is not None and wants_observation:
            try:
                stored = await database_call(load_thread, engine, tid, source_guid)
            except Exception as error:
                stored = None
                logger.warning('Caché de hilos no disponible | motivo=%s', type(error).__name__,
                    extra={'category': 'INDEXER'})
            if stored is not None:
                cached, poster = stored
                if observation is not None:
                    observation.update(cached)
                if forum_cache is not None and len(forum_cache) < 32:
                    forum_cache[safe_forum_url] = (cached, poster)
                logger.debug('Hilo del foro desde caché | hilo=%s', tid, extra={'category': 'INDEXER'})
                return poster

        # --------------------------------------------------------
        # Guarda la observación ya validada y su portada en forum_thread. Un
        # fallo de escritura solo se registra: la respuesta ya obtenida sigue.
        # --------------------------------------------------------
        async def remember(observed, poster):
            if tid is None or observed is None:
                return
            try:
                await database_call(store_thread, engine, tid, observed, poster)
            except Exception as error:
                logger.warning('No se pudo guardar el hilo en caché | hilo=%s | motivo=%s',
                    tid, type(error).__name__, extra={'category': 'INDEXER'})

        headers = self._get_base_headers()
        headers["Cookie"] = cookie_string
        headers["Host"] = "foro.unionfansub.com"
        owns_client = client is None
        active_client = client or httpx.AsyncClient(follow_redirects=False, timeout=15.0)

        try:
            response = await paced_get(active_client,
                safe_forum_url,
                headers=headers,
                timeout=15.0,
                follow_redirects=False,
            )
            if 300 <= response.status_code < 400 and response.headers.get("location"):
                redirect_url = self._sanitize_remote_url(
                    response.headers.get("location"),
                    base_url=safe_forum_url,
                    allowed_hosts=frozenset({"foro.unionfansub.com"}),
                    allowed_query_keys=frozenset({"tid"}),
                )
                if redirect_url is None:
                    return None
                safe_forum_url = redirect_url
                response = await paced_get(active_client,
                    redirect_url,
                    headers=headers,
                    timeout=15.0,
                    follow_redirects=False,
                )
            response.raise_for_status()

            if len(response.content) > 2 * 1024 * 1024:
                return None

            soup = BeautifulSoup(response.text, "lxml")
            if self._looks_like_login_page(soup):
                return None

            observed = None
            if source_guid is not None or observation is not None:
                from core.app.indexers.forum import forum_observation
                observed = forum_observation(soup, safe_forum_url, source_guid)
                if observed is None:
                    if observation is not None:
                        observation['verified'] = False
                    logger.warning('Ficha de foro sin correspondencia con torrent | guid=UNF-%s',
                        source_guid, extra={'category': 'INDEXER'})
                    return None
                observed['files'] = self._parse_forum_file_lists(soup, safe_forum_url)
                if observation is not None:
                    observation.update(observed)
                if forum_cache is not None and len(forum_cache) < 32:
                    forum_cache[safe_forum_url] = (observed, None)

            candidates = []
            portada_div = soup.find("div", class_="portada")
            if portada_div and portada_div.has_attr("style"):
                style_match = re.search(r"url\(['\"]?(.*?)['\"]?\)", portada_div["style"])
                if style_match:
                    candidates.append(style_match.group(1))

            portada_img = soup.select_one("div.portada img")
            if portada_img and portada_img.get("src"):
                candidates.append(portada_img.get("src"))

            og_img = soup.select_one('meta[property="og:image"]')
            if og_img and og_img.get("content"):
                candidates.append(og_img.get("content"))

            first_post_img = soup.select_one(".post_body img, .postcontent img, .post img")
            if first_post_img and first_post_img.get("src"):
                candidates.append(first_post_img.get("src"))

            for candidate in candidates:
                safe_image_url = self._sanitize_remote_url(
                    candidate,
                    base_url=safe_forum_url,
                    allowed_hosts=ALLOWED_TRACKER_HOSTS,
                    allowed_query_keys=frozenset({"id"}),
                )
                if safe_image_url:
                    if forum_cache is not None and safe_forum_url in forum_cache:
                        forum_cache[safe_forum_url] = (forum_cache[safe_forum_url][0], safe_image_url)
                    await remember(observed, safe_image_url)
                    return safe_image_url

            logger.debug('Hilo del foro sin portada válida | hilo=%s', tid, extra={'category': 'INDEXER'})
            await remember(observed, None)
            return None
        except (httpx.HTTPError, ValueError) as e:
            logger.warning(f"[INDEXER] [{self.name}] Error extrayendo portada: {type(e).__name__}.")
            return None
        finally:
            if owns_client:
                await active_client.aclose()

    # ------------------------------------------------------------
    # Solicita una URL de descarga y devuelve la Response final después de hasta
    # tres redirects en el tracker. Recibe cliente, URL, cabeceras y el GUID
    # opcional de la variante que puede confirmar el aviso. Usa solo HTTPS para
    # el I/O, incluida la confirmación construida cuando aviso.php llega por HTTP.
    # Lanza TorrentDownloadError ante destinos inválidos o exceso de redirects
    # y propaga fallos de transporte. Depende de urllib.parse y AsyncClient.
    # ------------------------------------------------------------
    async def _get_torrent_response_with_safe_redirects(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        *,
        notice_guid: str | None = None,
    ) -> httpx.Response:
        current_url = url
        notice_confirmed = False
        for redirect_count in range(MAX_DOWNLOAD_REDIRECTS + 1):
            response = await client.get(
                current_url,
                headers=headers,
                timeout=15.0,
                follow_redirects=False,
            )
            if response.status_code not in DOWNLOAD_REDIRECT_STATUSES:
                return response

            location = response.headers.get("location")
            if not location:
                raise TorrentDownloadError("redirect_sin_destino")
            if redirect_count >= MAX_DOWNLOAD_REDIRECTS:
                raise TorrentDownloadError("demasiados_redirects")

            try:
                next_url = urllib.parse.urljoin(str(response.url), location)
                parsed = urllib.parse.urlparse(next_url)
                port = parsed.port
            except ValueError:
                raise TorrentDownloadError("redirect_invalido") from None

            if (
                parsed.hostname != "torrent.unionfansub.com"
                or parsed.username is not None
                or parsed.password is not None
            ):
                raise TorrentDownloadError("redirect_fuera_del_tracker_permitido")

            if notice_guid is not None and parsed.path == "/aviso.php":
                default_port = {"http": 80, "https": 443}.get(parsed.scheme)
                notice_query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                if (
                    default_port is None
                    or port not in (None, default_port)
                    or notice_query.get("torrent") != [notice_guid]
                ):
                    raise TorrentDownloadError("redirect_aviso_invalido")
                if notice_confirmed:
                    raise TorrentDownloadError("redirect_aviso_repetido")

                current_url = (
                    f"{DETAILS_BASE_URL}download.php?torrent={notice_guid}&aviso=1"
                )
                notice_confirmed = True
                continue

            if parsed.scheme != "https" or port not in (None, 443):
                raise TorrentDownloadError("redirect_fuera_del_tracker_permitido")
            current_url = next_url

        raise TorrentDownloadError("demasiados_redirects")

    # ------------------------------------------------------------
    # Valida bytes de metainfo y devuelve bool si forman un diccionario bencode
    # con una sección info también diccionario. No hace I/O, logging ni muta la
    # entrada; normaliza errores de decodificación a False. Depende de bencodepy
    # y la usan todos los candidatos de download_torrent antes de devolver bytes.
    # ------------------------------------------------------------
    def _is_valid_torrent_payload(self, payload: bytes) -> bool:
        if not payload:
            return False
        try:
            decoded = bencodepy.decode(payload)
        except Exception:
            return False
        return isinstance(decoded, dict) and isinstance(decoded.get(b"info"), dict)

    # ------------------------------------------------------------
    # Descarga el metainfo crudo de un GUID numérico probando las variantes
    # torrent= e id= de Union Fansub. La primera puede confirmar el aviso del
    # mismo torrent. Recibe GUID/cookie, devuelve bencode válido y usa un
    # AsyncClient; no toca DB. Continúa tras HTTP/transporte/payload inválido y
    # termina con TorrentDownloadError sin secretos; depende de los dos helpers.
    # ------------------------------------------------------------
    async def download_torrent(self, guid: str, cookie_string: str) -> bytes:
        source_guid = str(guid or "").strip()
        if not source_guid.isdigit():
            raise TorrentDownloadError("source_guid_no_numerico")

        headers = self._get_base_headers()
        headers["Cookie"] = cookie_string
        headers["Referer"] = f"https://torrent.unionfansub.com/details.php?id={source_guid}"
        headers["Accept"] = "application/x-bittorrent,application/octet-stream;q=0.9,*/*;q=0.8"
        headers["Sec-Fetch-Site"] = "same-origin"

        candidates = (
            ("torrent", f"https://torrent.unionfansub.com/download.php?torrent={source_guid}"),
            ("id", f"https://torrent.unionfansub.com/download.php?id={source_guid}"),
        )
        diagnostics = []
        async with httpx.AsyncClient(follow_redirects=False) as client:
            for candidate_name, candidate_url in candidates:
                try:
                    response = await self._get_torrent_response_with_safe_redirects(
                        client,
                        candidate_url,
                        headers,
                        notice_guid=source_guid if candidate_name == "torrent" else None,
                    )
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    diagnostics.append(f"{candidate_name}:http_{exc.response.status_code}")
                    continue
                except httpx.RequestError as exc:
                    diagnostics.append(f"{candidate_name}:{type(exc).__name__}")
                    continue
                except TorrentDownloadError as exc:
                    diagnostics.append(f"{candidate_name}:{exc}")
                    continue

                if self._is_valid_torrent_payload(response.content):
                    return response.content

                content_type = response.headers.get("content-type", "").lower()
                payload_kind = "html_o_login" if "html" in content_type else "metainfo_invalido"
                diagnostics.append(f"{candidate_name}:{payload_kind}")

        summary = ",".join(diagnostics) or "sin_respuesta"
        raise TorrentDownloadError(f"fallaron_variantes[{summary}]")

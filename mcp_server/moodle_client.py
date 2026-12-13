"""Pure-stdlib Moodle REST Web Services, File Upload, and File Download client."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .config import MoodleProfile, normalize_base_url


class MoodleAPIError(RuntimeError):
    """Raised when Moodle returns an API exception or HTTP error."""

    def __init__(self, message: str, errorcode: str = "moodle_error", exception: str = "") -> None:
        super().__init__(message)
        self.errorcode = errorcode
        self.exception = exception


class _HTMLTextExtractor(HTMLParser):
    """Convert Moodle HTML snippets into readable plain text."""

    _BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in self._BLOCK_TAGS:
            self._parts.append("\n")
        if tag_lower == "li":
            self._parts.append("- ")
        elif tag_lower == "a":
            attr_map = dict(attrs)
            self._href = attr_map.get("href")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == "a" and self._href:
            self._parts.append(f" ({self._href})")
            self._href = None
        elif tag_lower in {"p", "div", "ul", "ol", "table"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        raw = unescape("".join(self._parts))
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        collapsed: list[str] = []
        blank_run = 0
        for line in lines:
            if not line:
                blank_run += 1
                if blank_run <= 1 and collapsed:
                    collapsed.append("")
            else:
                blank_run = 0
                collapsed.append(line)
        return "\n".join(collapsed).strip()


def strip_html(value: str | None) -> str:
    """Convert HTML string into clean normalized text."""
    if not value:
        return ""
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return parser.get_text()


def flatten_params(params: dict[str, Any] | None, prefix: str = "") -> list[tuple[str, str]]:
    """Flatten nested dicts/lists into Moodle PHP form-encoded key/value pairs."""
    pairs: list[tuple[str, str]] = []
    if not params:
        return pairs
    for key, value in params.items():
        if value is None:
            continue
        full_key = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            pairs.extend(flatten_params(value, full_key))
        elif isinstance(value, (list, tuple)):
            for idx, item in enumerate(value):
                item_key = f"{full_key}[{idx}]"
                if isinstance(item, dict):
                    pairs.extend(flatten_params(item, item_key))
                elif isinstance(item, (list, tuple)):
                    pairs.extend(flatten_params({str(i): v for i, v in enumerate(item)}, item_key))
                elif item is not None:
                    pairs.append((item_key, _serialize_scalar(item)))
        else:
            pairs.append((full_key, _serialize_scalar(value)))
    return pairs


def _serialize_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def sanitize_filename(name: str) -> str:
    """Return a safe single-segment filename preventing path traversal."""
    base = Path(name).name
    cleaned = re.sub(r"[^\w.\- ()\[\]]+", "_", base).strip()
    return cleaned or "download"


def obtain_token_with_credentials(
    base_url: str,
    username: str,
    password: str,
    service: str = "moodle_mobile_app",
    timeout: int = 30,
) -> dict[str, Any]:
    """Authenticate against Moodle's /login/token.php endpoint to get a WS token."""
    clean_url = normalize_base_url(base_url)
    endpoint = f"{clean_url}/login/token.php"
    body = urllib.parse.urlencode(
        {
            "username": username,
            "password": password,
            "service": service or "moodle_mobile_app",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise MoodleAPIError(f"Error HTTP {exc.code} al autenticar en Moodle.", "http_error") from exc
    except urllib.error.URLError as exc:
        raise MoodleAPIError(f"No se pudo conectar a {clean_url}: {exc.reason}", "connection_error") from exc
    except json.JSONDecodeError as exc:
        raise MoodleAPIError("Moodle devolvió una respuesta no JSON en /login/token.php.", "invalid_json") from exc

    if not isinstance(payload, dict):
        raise MoodleAPIError("Respuesta inesperada al obtener token.", "invalid_response")
    if payload.get("error"):
        raise MoodleAPIError(
            str(payload.get("error")),
            errorcode=str(payload.get("errorcode", "auth_error")),
        )
    if not payload.get("token"):
        raise MoodleAPIError("Moodle no devolvió ningún token.", "missing_token")
    return payload


class MoodleClient:
    """HTTP client wrapping Moodle REST Web Services and file endpoints."""

    def __init__(self, profile: MoodleProfile, timeout: int = 45) -> None:
        self.profile = profile
        self.timeout = timeout
        self._site_info_cache: dict[str, Any] | None = None

    @property
    def base_url(self) -> str:
        return self.profile.base_url

    def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
        """Invoke a Moodle Web Service function via POST /webservice/rest/server.php."""
        endpoint = f"{self.base_url}/webservice/rest/server.php"
        pairs = [
            ("wstoken", self.profile.token),
            ("wsfunction", wsfunction),
            ("moodlewsrestformat", "json"),
        ]
        pairs.extend(flatten_params(params))
        encoded = urllib.parse.urlencode(pairs).encode("utf-8")

        req = urllib.request.Request(
            endpoint,
            data=encoded,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": "Antigravity-Moodle-Plugin/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise MoodleAPIError(
                f"Error HTTP {exc.code} llamando a {wsfunction}.",
                errorcode=f"http_{exc.code}",
            ) from exc
        except urllib.error.URLError as exc:
            raise MoodleAPIError(
                f"Error de red conectando con {self.base_url}: {exc.reason}",
                errorcode="connection_error",
            ) from exc

        if raw == "null" or raw == "":
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MoodleAPIError(
                f"Respuesta inválida (no JSON) de {wsfunction}: {raw[:200]}",
                errorcode="invalid_json",
            ) from exc

        if isinstance(data, dict) and ("exception" in data or "errorcode" in data):
            msg = str(data.get("message") or data.get("debuginfo") or data.get("errorcode"))
            raise MoodleAPIError(
                f"Moodle error en {wsfunction}: {msg}",
                errorcode=str(data.get("errorcode", "moodle_exception")),
                exception=str(data.get("exception", "")),
            )
        return data

    def get_site_info(self, refresh: bool = False) -> dict[str, Any]:
        """Return cached core_webservice_get_site_info."""
        if self._site_info_cache is None or refresh:
            info = self.call("core_webservice_get_site_info")
            if not isinstance(info, dict):
                raise MoodleAPIError("core_webservice_get_site_info no devolvió un objeto.")
            self._site_info_cache = info
        return self._site_info_cache

    def get_user_id(self) -> int:
        """Return the authenticated user's Moodle ID."""
        return int(self.get_site_info()["userid"])

    def available_functions(self) -> set[str]:
        """Return set of WS function names enabled for this token."""
        info = self.get_site_info()
        funcs = info.get("functions", []) or []
        return {str(f.get("name")) for f in funcs if isinstance(f, dict) and f.get("name")}

    def upload_file(
        self,
        file_path: str | Path,
        itemid: int = 0,
        filearea: str = "draft",
        filepath: str = "/",
    ) -> dict[str, Any]:
        """Upload a local file to /webservice/upload.php and return Moodle's metadata dict."""
        path = Path(file_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Archivo no encontrado: {path}")

        mime_type, _ = mimetypes.guess_type(path.name)
        mime_type = mime_type or "application/octet-stream"
        boundary = f"----AntigravityMoodleBoundary{uuid.uuid4().hex}"

        fields = {
            "token": self.profile.token,
            "filearea": filearea,
            "itemid": str(itemid),
            "filepath": filepath,
        }

        body = bytearray()
        for key, val in fields.items():
            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
            body.extend(f"{val}\r\n".encode("utf-8"))

        safe_name = path.name.replace('"', "_")
        file_bytes = path.read_bytes()
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="file_1"; filename="{safe_name}"\r\n'.encode("utf-8")
        )
        body.extend(f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"))
        body.extend(file_bytes)
        body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        endpoint = f"{self.base_url}/webservice/upload.php"
        req = urllib.request.Request(
            endpoint,
            data=bytes(body),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "application/json",
                "User-Agent": "Antigravity-Moodle-Plugin/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=max(self.timeout, 120)) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise MoodleAPIError(f"Error HTTP {exc.code} subiendo archivo {path.name}.", "upload_http_error") from exc
        except urllib.error.URLError as exc:
            raise MoodleAPIError(f"Error de red subiendo {path.name}: {exc.reason}", "connection_error") from exc

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MoodleAPIError(f"Respuesta inválida de upload.php: {raw[:200]}", "invalid_json") from exc

        if isinstance(payload, dict) and ("error" in payload or "exception" in payload):
            raise MoodleAPIError(
                str(payload.get("error") or payload.get("message") or "Error al subir archivo"),
                errorcode=str(payload.get("errorcode", "upload_error")),
            )
        if not isinstance(payload, list) or not payload:
            raise MoodleAPIError(f"upload.php devolvió un payload inesperado: {payload}", "upload_error")
        item = payload[0]
        if isinstance(item, dict) and item.get("errortype"):
            raise MoodleAPIError(
                str(item.get("error") or item.get("errortype")),
                errorcode=str(item.get("errortype")),
            )
        return item

    def build_authenticated_file_url(self, fileurl: str) -> str:
        """Append token query parameter to a Moodle pluginfile.php URL if missing."""
        parsed = urllib.parse.urlsplit(fileurl)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if "token" not in query:
            query["token"] = [self.profile.token]
        new_query = urllib.parse.urlencode(query, doseq=True)
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))

    def download_file(
        self,
        fileurl: str,
        destination_dir: str | Path,
        filename: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Download a Moodle pluginfile URL to destination_dir safely."""
        dest_root = Path(destination_dir).expanduser().resolve()
        dest_root.mkdir(parents=True, exist_ok=True)

        parsed = urllib.parse.urlsplit(fileurl)
        inferred_name = filename or os.path.basename(urllib.parse.unquote(parsed.path)) or "moodle_file"
        safe_name = sanitize_filename(inferred_name)
        target = (dest_root / safe_name).resolve()
        if dest_root != target and dest_root not in target.parents:
            raise ValueError("Ruta de destino inválida fuera del directorio objetivo.")

        if target.exists() and not overwrite:
            return {
                "path": str(target),
                "filename": safe_name,
                "bytes": target.stat().st_size,
                "status": "skipped_exists",
            }

        auth_url = self.build_authenticated_file_url(fileurl)
        req = urllib.request.Request(
            auth_url,
            headers={"User-Agent": "Antigravity-Moodle-Plugin/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=max(self.timeout, 120)) as resp:
                content = resp.read()
        except urllib.error.HTTPError as exc:
            raise MoodleAPIError(f"Error HTTP {exc.code} descargando {safe_name}.", "download_http_error") from exc
        except urllib.error.URLError as exc:
            raise MoodleAPIError(f"Error de red descargando {safe_name}: {exc.reason}", "connection_error") from exc

        target.write_bytes(content)
        return {
            "path": str(target),
            "filename": safe_name,
            "bytes": len(content),
            "status": "downloaded",
        }

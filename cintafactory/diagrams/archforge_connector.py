# SPDX-License-Identifier: AGPL-3.0-only

"""Same-origin connector for the ArchForge editor and administrator settings."""

import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from cintafactory.async_jobs import enqueue_drawio_export_job
from .access import get_diagram_for_user, require_diagram_write
from .models import DrawIODiagram
from .validation import BLANK_DRAWIO_XML, validate_drawio_xml
from .views import _build_embed_url, _collect_library_urls, _resolve_public_drawio_url

logger = logging.getLogger(__name__)
_PROXY_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_MAX_API_BODY = 80_000_000
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
_ASSET_PATH = re.compile(r"(?:_app|icons)(?:/[A-Za-z0-9_.-]+)+")
_ROOT_ASSETS = {"Cintamaya_ArchForge_Vector.svg", "cintamaya-loader.png"}
_DIAGRAM_ACCESS_ERRORS = (Http404, PermissionDenied, ValidationError, ValueError, TypeError)
_SETTINGS_SCOPE = "archforge-settings-v1"
_SETTINGS_API_PREFIX = "settings/api/"
_SETTINGS_SKILL = re.compile(r"harness/skills/(?i:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")
_SETTINGS_METHODS = {
    "config/prompts": {"GET", "HEAD", "PUT"},
    "config/chat-providers": {"GET", "HEAD", "PUT"},
    "config/providers/openrouter": {"GET", "HEAD", "PUT"},
    "config/providers/ollama": {"GET", "HEAD", "PUT"},
    "harness/config": {"GET", "HEAD", "PUT"},
    "harness/tools": {"GET", "HEAD"},
    "harness/skills": {"GET", "HEAD", "POST"},
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_upstream = build_opener(ProxyHandler({}), _NoRedirect())


def _request_id(request) -> str:
    """Keep one safe correlation ID across browser, DoDAT, and ArchForge logs."""
    value = request.headers.get("X-Request-ID", "")
    if not value:
        value = request.GET.get("dodat_request_id", "")
    return value if _REQUEST_ID_PATTERN.fullmatch(value) else str(uuid.uuid4())


def _log(level: int, message: str, request_id: str, **fields) -> None:
    extra = {"request_id": request_id, "extra_data": fields}
    for key in ("user_id", "path", "method"):
        if key in fields:
            extra[key] = fields[key]
    logger.log(level, message, extra=extra)


def _with_request_id(response, request_id: str):
    response["X-Request-ID"] = request_id
    return response


def _connector_enabled() -> bool:
    return bool(
        getattr(settings, "ARCHFORGE_INTERNAL_URL", "")
        and getattr(settings, "ARCHFORGE_CONNECTOR_SECRET", "")
    )


def _signed_headers(request, scope, method, target, content_type, body):
    timestamp = str(int(time.time()))
    user_id = str(request.user.pk)
    digest = hashlib.sha256(body or b"").hexdigest()
    payload = "\n".join((timestamp, method, target, user_id, scope, content_type, digest))
    key = settings.ARCHFORGE_CONNECTOR_SECRET.encode("utf-8")
    if scope == _SETTINGS_SCOPE:
        key = hmac.new(key, _SETTINGS_SCOPE.encode("utf-8"), hashlib.sha256).hexdigest().encode("ascii")
    signature = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-DoDAT-User-Id": user_id,
        "X-DoDAT-Diagram-Id": scope,
        "X-DoDAT-Timestamp": timestamp,
        "X-DoDAT-Body-SHA256": digest,
        "X-DoDAT-Signature": signature,
    }


def _safe_path(path: str) -> bool:
    if not path:
        return True
    segments = path.split("/")
    return all(segment and segment not in {".", ".."} for segment in segments) and not any(
        character in path for character in ("\\", "\x00", "%")
    )


def _editable_diagram(user, diagram_id):
    diagram = get_diagram_for_user(DrawIODiagram, user, pk=diagram_id)
    return require_diagram_write(diagram, user)


def _proxy_response(request, path: str, *, diagram=None, body=None, settings_scope=False):
    request_id = _request_id(request)
    base_url = str(getattr(settings, "ARCHFORGE_INTERNAL_URL", "") or "").rstrip("/")
    if not base_url or not _safe_path(path):
        reason = "upstream_url_missing" if not base_url else "unsafe_upstream_path"
        _log(
            logging.ERROR,
            "ArchForge upstream request cannot be built",
            request_id,
            reason=reason,
            path="/" + path.lstrip("/"),
        )
        return _with_request_id(HttpResponse(status=404), request_id)
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        _log(
            logging.ERROR,
            "ArchForge upstream URL is invalid",
            request_id,
            scheme=parsed.scheme,
            host=parsed.netloc,
            has_credentials=bool(parsed.username or parsed.password),
            path="/" + path.lstrip("/"),
        )
        return _with_request_id(HttpResponse(status=404), request_id)

    target = "/" + quote(path, safe="/@:+,;=-._~")
    if (diagram is not None or settings_scope) and request.GET:
        target += "?" + request.GET.urlencode()
    upstream_url = base_url + target
    method = request.method
    payload = body
    headers = {"Accept": request.headers.get("Accept", "*/*"), "X-Request-ID": request_id}
    content_type = ""
    if payload is not None:
        content_type = (request.headers.get("Content-Type") or "application/json").strip()
        headers["Content-Type"] = content_type
    if settings_scope:
        headers.update(_signed_headers(request, _SETTINGS_SCOPE, method, target, content_type, payload))
    elif diagram is not None:
        headers.update(_signed_headers(request, str(diagram.pk), method, target, content_type, payload))
    upstream_request = Request(upstream_url, data=payload, headers=headers, method=method)
    timeout = max(1, int(getattr(settings, "ARCHFORGE_CONNECTOR_TIMEOUT", 30)))
    if path.endswith("/events"):
        timeout = max(timeout, 300)
    started = time.monotonic()
    _log(
        logging.INFO,
        "ArchForge upstream request started",
        request_id,
        method=method,
        path="/" + path.lstrip("/"),
        diagram_id=str(diagram.pk) if diagram is not None else None,
        upstream_host=parsed.netloc,
        request_bytes=len(payload or b""),
        timeout_seconds=timeout,
    )
    try:
        upstream = _upstream.open(upstream_request, timeout=timeout)
        status = upstream.status
        response_headers = upstream.headers
    except HTTPError as error:
        with error:
            data = error.read()
        if 300 <= error.code < 400:
            return _with_request_id(HttpResponse(status=502), request_id)
        response = HttpResponse(data, status=error.code)
        response["Content-Type"] = error.headers.get("Content-Type", "application/json")
        response["Cache-Control"] = "no-store"
        _log(
            logging.WARNING,
            "ArchForge upstream returned an error",
            request_id,
            method=method,
            path="/" + path.lstrip("/"),
            status=error.code,
            elapsed_ms=round((time.monotonic() - started) * 1000),
            response_bytes=len(data),
        )
        return _with_request_id(response, request_id)
    except (URLError, TimeoutError, OSError) as error:
        _log(
            logging.ERROR,
            "ArchForge upstream unavailable",
            request_id,
            method=method,
            path="/" + path.lstrip("/"),
            error_type=type(error).__name__,
            elapsed_ms=round((time.monotonic() - started) * 1000),
        )
        return _with_request_id(
            JsonResponse({"detail": "ArchForge est indisponible.", "request_id": request_id}, status=502),
            request_id,
        )

    content_type = response_headers.get("Content-Type", "application/octet-stream")
    if path and diagram is None and content_type.startswith("text/html"):
        # A missing asset can fall back to the editor document upstream.
        upstream.close()
        return _with_request_id(HttpResponse(status=404), request_id)
    if content_type.startswith("text/event-stream"):
        def chunks():
            response_bytes = 0
            try:
                while True:
                    chunk = upstream.read1(8192)
                    if not chunk:
                        break
                    if diagram is not None:
                        session = type(request.session)(session_key=request.session.session_key)
                        if session.get(SESSION_KEY) != str(request.user.pk):
                            break
                        user = get_user_model().objects.filter(pk=request.user.pk, is_active=True).first()
                        try:
                            _editable_diagram(user, diagram.pk)
                        except _DIAGRAM_ACCESS_ERRORS:
                            break
                    response_bytes += len(chunk)
                    yield chunk
            finally:
                upstream.close()
                _log(
                    logging.INFO,
                    "ArchForge upstream stream completed",
                    request_id,
                    method=method,
                    path="/" + path.lstrip("/"),
                    status=status,
                    elapsed_ms=round((time.monotonic() - started) * 1000),
                    response_bytes=response_bytes,
                )

        response = StreamingHttpResponse(chunks(), status=status, content_type=content_type)
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return _with_request_id(response, request_id)

    data = upstream.read()
    upstream.close()
    response = HttpResponse(data, status=status, content_type=content_type)
    for name in ("Cache-Control", "ETag", "Last-Modified", "Content-Disposition", "X-Request-ID"):
        value = response_headers.get(name)
        if value:
            response[name] = value
    _log(
        logging.INFO,
        "ArchForge upstream response received",
        request_id,
        method=method,
        path="/" + path.lstrip("/"),
        status=status,
        elapsed_ms=round((time.monotonic() - started) * 1000),
        response_bytes=len(data),
        content_type=content_type,
    )
    return _with_request_id(response, request_id)


def _read_api_body(request, request_id):
    if request.method in {"GET", "HEAD"}:
        return None, None
    try:
        content_length = int(request.META.get("CONTENT_LENGTH") or "0")
    except ValueError:
        return None, _with_request_id(JsonResponse({"detail": "Invalid content length."}, status=400), request_id)
    if content_length <= _MAX_API_BODY:
        body = request.read(_MAX_API_BODY + 1)
        if len(body) <= _MAX_API_BODY:
            return body, None
    return None, _with_request_id(JsonResponse({"detail": "Request is too large."}, status=413), request_id)


def _proxy_settings(request, path, request_id):
    if path == "settings":
        if request.method not in {"GET", "HEAD"}:
            return _with_request_id(HttpResponse(status=405, headers={"Allow": "GET, HEAD"}), request_id)
        # Serve the SPA shell at the dedicated settings URL.
        return _proxy_response(request, "")

    api_path = path.removeprefix(_SETTINGS_API_PREFIX)
    if api_path == "csrf-token" and request.method == "GET":
        return _with_request_id(JsonResponse({"csrf_token": get_token(request)}), request_id)
    allowed_methods = _SETTINGS_METHODS.get(api_path)
    if _SETTINGS_SKILL.fullmatch(api_path):
        allowed_methods = {"PUT", "DELETE"}
    if not allowed_methods or request.method not in allowed_methods:
        return _with_request_id(HttpResponse(status=404), request_id)
    body, error = _read_api_body(request, request_id)
    if error is not None:
        return error
    return _proxy_response(request, f"api/{api_path}", body=body, settings_scope=True)


@never_cache
@login_required
@csrf_protect
@ensure_csrf_cookie
@require_http_methods(_PROXY_METHODS)
def archforge_proxy(request, path=""):
    """Proxy ArchForge assets/API through DoDAT's authenticated origin."""
    request_id = _request_id(request)
    path = path or ""
    settings_request = path == "settings" or path.startswith(_SETTINGS_API_PREFIX)
    if settings_request and not (request.user.is_active and request.user.is_superuser):
        return _with_request_id(HttpResponse(status=403), request_id)
    _log(
        logging.INFO,
        "ArchForge connector request received",
        request_id,
        method=request.method,
        path="/" + path,
        user_id=str(request.user.pk),
        archforge_configured=_connector_enabled(),
        diagram_id=request.GET.get("diagram_id") or None,
    )
    if not _connector_enabled():
        _log(logging.ERROR, "ArchForge connector is not configured", request_id, method=request.method)
        response = JsonResponse({"detail": "ArchForge connector is not configured."}, status=503)
        return _with_request_id(response, request_id)
    if not _safe_path(path):
        _log(logging.WARNING, "ArchForge connector rejected unsafe path", request_id, path="[redacted]")
        return _with_request_id(HttpResponse(status=404), request_id)

    if settings_request:
        return _proxy_settings(request, path, request_id)

    if path.startswith("api/"):
        api_path = path[4:]
        diagram_id = request.GET.get("diagram_id", "").strip()
        try:
            diagram = _editable_diagram(request.user, diagram_id)
        except _DIAGRAM_ACCESS_ERRORS as error:
            _log(
                logging.WARNING,
                "ArchForge connector diagram access denied",
                request_id,
                method=request.method,
                path="/" + path,
                diagram_id=diagram_id or None,
                user_id=str(request.user.pk),
                reason=type(error).__name__,
            )
            return _with_request_id(HttpResponse(status=404), request_id)
        _log(
            logging.INFO,
            "ArchForge connector diagram authorized",
            request_id,
            method=request.method,
            path="/" + path,
            diagram_id=str(diagram.pk),
            user_id=str(request.user.pk),
        )
        body, error = _read_api_body(request, request_id)
        if error is not None:
            return error

        if api_path == "integrations/dodat/csrf-token" and request.method == "GET":
            response = JsonResponse({"csrf_token": get_token(request)})
            response["Cache-Control"] = "no-store"
            _log(logging.INFO, "ArchForge CSRF token issued", request_id, path="/" + path, diagram_id=str(diagram.pk))
            return _with_request_id(response, request_id)

        if api_path == "integrations/dodat/editor-config" and request.method == "GET":
            drawio_url = _build_embed_url(
                _collect_library_urls(request), _resolve_public_drawio_url(request), request, archforge_bridge=True
            )
            return _with_request_id(JsonResponse({"drawioUrl": drawio_url}), request_id)

        if api_path == "integrations/dodat/workspace":
            if request.method != "POST":
                return _with_request_id(HttpResponse(status=405, headers={"Allow": "POST"}), request_id)
            xml = diagram.read_xml()
            if not xml and diagram.xml_file:
                # read_xml also returns an empty string on storage failure.
                response = JsonResponse({"detail": "Impossible de lire le fichier Draw.io."}, status=503)
                return _with_request_id(response, request_id)
            if xml.strip() in {"", "<mxGraphModel/>"}:
                xml = BLANK_DRAWIO_XML
            payload = json.dumps({"name": diagram.title, "xml": xml}).encode("utf-8")
            _log(
                logging.INFO,
                "ArchForge workspace requested",
                request_id,
                diagram_id=str(diagram.pk),
                xml_bytes=len(payload),
            )
            return _proxy_response(
                request,
                "api/integrations/dodat/workspace",
                diagram=diagram,
                body=payload,
            )

        if api_path == "integrations/dodat/save" and request.method == "POST":
            try:
                data = json.loads((body or b"").decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                _log(logging.WARNING, "ArchForge save rejected: invalid JSON", request_id, diagram_id=str(diagram.pk))
                return _with_request_id(JsonResponse({"detail": "Invalid JSON payload."}, status=400), request_id)
            if not isinstance(data, dict):
                _log(
                    logging.WARNING,
                    "ArchForge save rejected: invalid payload",
                    request_id,
                    diagram_id=str(diagram.pk),
                )
                return _with_request_id(JsonResponse({"detail": "Invalid XML payload."}, status=400), request_id)
            xml_payload = data.get("xml")
            if not isinstance(xml_payload, str):
                _log(logging.WARNING, "ArchForge save rejected: XML missing", request_id, diagram_id=str(diagram.pk))
                return _with_request_id(JsonResponse({"detail": "Invalid XML payload."}, status=400), request_id)
            try:
                normalized_xml = validate_drawio_xml(xml_payload)
            except ValidationError as error:
                message = error.messages[0] if getattr(error, "messages", None) else str(error)
                _log(
                    logging.WARNING,
                    "ArchForge save rejected: XML invalid",
                    request_id,
                    diagram_id=str(diagram.pk),
                    xml_bytes=len(xml_payload.encode("utf-8")),
                )
                return _with_request_id(JsonResponse({"detail": message}, status=400), request_id)
            if normalized_xml != diagram.read_xml():
                diagram.write_xml(normalized_xml)
                job = enqueue_drawio_export_job(
                    diagram.pk,
                    xml_payload=normalized_xml,
                    requested_by=request.user,
                    source="archforge_save",
                )
                _log(
                    logging.INFO,
                    "ArchForge save persisted",
                    request_id,
                    diagram_id=str(diagram.pk),
                    source_revision=diagram.source_revision,
                    job_id=str(job.id),
                    xml_bytes=len(normalized_xml.encode("utf-8")),
                )
                response = JsonResponse(
                    {"ok": True, "source_revision": diagram.source_revision, "job_id": str(job.id)}
                )
                return _with_request_id(response, request_id)
            _log(
                logging.INFO,
                "ArchForge save unchanged",
                request_id,
                diagram_id=str(diagram.pk),
                source_revision=diagram.source_revision,
            )
            return _with_request_id(JsonResponse({"ok": True, "source_revision": diagram.source_revision}), request_id)

        upstream_path = "api/" + api_path
        return _proxy_response(
            request,
            upstream_path,
            diagram=diagram,
            body=body,
        )

    # The workspace document is loaded by the Svelte app from its query string.
    if request.method not in {"GET", "HEAD"}:
        return _with_request_id(HttpResponse(status=405), request_id)
    if not path:
        diagram_id = request.GET.get("diagram_id", "").strip()
        if request.GET.get("mode") != "dodat" or not diagram_id:
            response = JsonResponse({"detail": "A DoDAT diagram context is required."}, status=400)
            return _with_request_id(response, request_id)
        try:
            _editable_diagram(request.user, diagram_id)
        except _DIAGRAM_ACCESS_ERRORS as error:
            _log(
                logging.WARNING,
                "ArchForge embed access denied",
                request_id,
                diagram_id=diagram_id or None,
                user_id=str(request.user.pk),
                reason=type(error).__name__,
            )
            return _with_request_id(HttpResponse(status=404), request_id)
    elif path not in _ROOT_ASSETS and not _ASSET_PATH.fullmatch(path):
        return _with_request_id(HttpResponse(status=404), request_id)
    return _proxy_response(request, path)

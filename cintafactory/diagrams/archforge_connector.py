# SPDX-License-Identifier: AGPL-3.0-only

"""Same-origin connector for the private ArchForge embedded workspace."""

import hashlib
import hmac
import json
import logging
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from cintafactory.async_jobs import enqueue_drawio_export_job
from .access import get_diagram_for_user, require_diagram_write
from .models import DrawIODiagram
from .validation import validate_drawio_xml

logger = logging.getLogger(__name__)
_PROXY_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_MAX_API_BODY = 80_000_000


def _connector_enabled() -> bool:
    return bool(
        getattr(settings, "ARCHFORGE_INTERNAL_URL", "")
        and getattr(settings, "ARCHFORGE_CONNECTOR_SECRET", "")
    )


def _signed_headers(request, diagram, method: str, path: str) -> dict[str, str]:
    timestamp = str(int(time.time()))
    user_id = str(request.user.pk)
    diagram_id = str(diagram.pk)
    payload = f"{timestamp}\n{method}\n{path}\n{user_id}\n{diagram_id}".encode("utf-8")
    signature = hmac.new(
        settings.ARCHFORGE_CONNECTOR_SECRET.encode("utf-8"), payload, hashlib.sha256
    ).hexdigest()
    return {
        "X-DoDAT-User-Id": user_id,
        "X-DoDAT-Diagram-Id": diagram_id,
        "X-DoDAT-Timestamp": timestamp,
        "X-DoDAT-Signature": signature,
    }


def _safe_path(path: str) -> bool:
    if not path:
        return True
    segments = path.split("/")
    return all(segment not in {".", ".."} for segment in segments) and "\\" not in path and "\x00" not in path


def _proxy_response(request, path: str, *, diagram=None, override_method=None, body=None):
    base_url = str(getattr(settings, "ARCHFORGE_INTERNAL_URL", "") or "").rstrip("/")
    if not base_url or not _safe_path(path):
        raise Http404("ArchForge unavailable")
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
        logger.error("ARCHFORGE_INTERNAL_URL must be an http(s) URL without credentials")
        raise Http404("ArchForge unavailable")

    encoded_path = quote(path, safe="/@:+,;=-._~")
    upstream_url = f"{base_url}/{encoded_path}"
    if request.GET:
        upstream_url += "?" + request.GET.urlencode()
    method = override_method or request.method
    payload = request.body if body is None and method not in {"GET", "HEAD"} else body
    headers = {"Accept": request.headers.get("Accept", "*/*")}
    content_type = request.headers.get("Content-Type")
    if body is not None and not content_type:
        content_type = "application/json"
    if content_type and payload is not None:
        headers["Content-Type"] = content_type
    if diagram is not None:
        signed_path = "/" + path.lstrip("/")
        headers.update(_signed_headers(request, diagram, method, signed_path))
    upstream_request = Request(upstream_url, data=payload, headers=headers, method=method)
    timeout = max(1, int(getattr(settings, "ARCHFORGE_CONNECTOR_TIMEOUT", 30)))
    if path.endswith("/events"):
        timeout = max(timeout, 300)
    try:
        upstream = urlopen(upstream_request, timeout=timeout)
        status = upstream.status
        response_headers = upstream.headers
    except HTTPError as error:
        data = error.read()
        response = HttpResponse(data, status=error.code)
        response["Content-Type"] = error.headers.get("Content-Type", "application/json")
        response["Cache-Control"] = "no-store"
        return response
    except (URLError, TimeoutError, OSError) as error:
        logger.warning("ArchForge connector upstream unavailable (%s)", type(error).__name__)
        return JsonResponse({"detail": "ArchForge est indisponible."}, status=502)

    content_type = response_headers.get("Content-Type", "application/octet-stream")
    if content_type.startswith("text/event-stream"):
        def chunks():
            try:
                while True:
                    chunk = upstream.read1(8192)
                    if not chunk:
                        break
                    yield chunk
            finally:
                upstream.close()

        response = StreamingHttpResponse(chunks(), status=status, content_type=content_type)
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response

    data = upstream.read()
    upstream.close()
    response = HttpResponse(data, status=status, content_type=content_type)
    for name in ("Cache-Control", "ETag", "Last-Modified", "Content-Disposition"):
        value = response_headers.get(name)
        if value:
            response[name] = value
    return response


@login_required
@ensure_csrf_cookie
@require_http_methods(_PROXY_METHODS)
def archforge_proxy(request, path=""):
    """Proxy ArchForge assets/API through DoDAT's authenticated origin."""
    if not _connector_enabled():
        return JsonResponse({"detail": "ArchForge connector is not configured."}, status=503)
    path = (path or "").lstrip("/")
    if not _safe_path(path):
        raise Http404("ArchForge unavailable")

    if path.startswith("api/"):
        api_path = path[4:]
        diagram_id = request.GET.get("diagram_id", "").strip()
        try:
            diagram = get_diagram_for_user(DrawIODiagram, request.user, pk=diagram_id)
            require_diagram_write(diagram, request.user)
        except (Http404, ValidationError, ValueError, TypeError):
            raise Http404("Diagram not found.") from None
        body = None
        if request.method not in {"GET", "HEAD"}:
            try:
                content_length = int(request.META.get("CONTENT_LENGTH") or "0")
            except ValueError:
                return JsonResponse({"detail": "Invalid content length."}, status=400)
            if content_length > _MAX_API_BODY:
                return JsonResponse({"detail": "Request is too large."}, status=413)
            body = request.read(_MAX_API_BODY + 1)
            if len(body) > _MAX_API_BODY:
                return JsonResponse({"detail": "Request is too large."}, status=413)

        if api_path == "integrations/dodat/csrf-token" and request.method == "GET":
            response = JsonResponse({"csrf_token": get_token(request)})
            response["Cache-Control"] = "no-store"
            return response

        if api_path == "integrations/dodat/workspace" and request.method == "GET":
            payload = json.dumps(
                {"name": diagram.title, "xml": diagram.read_xml() or "<mxGraphModel/>"}
            ).encode("utf-8")
            return _proxy_response(
                request,
                "api/integrations/dodat/workspace",
                diagram=diagram,
                override_method="POST",
                body=payload,
            )

        if api_path == "integrations/dodat/save" and request.method == "POST":
            try:
                data = json.loads((body or b"").decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                return JsonResponse({"detail": "Invalid JSON payload."}, status=400)
            if not isinstance(data, dict):
                return JsonResponse({"detail": "Invalid XML payload."}, status=400)
            xml_payload = data.get("xml")
            if not isinstance(xml_payload, str):
                return JsonResponse({"detail": "Invalid XML payload."}, status=400)
            try:
                normalized_xml = validate_drawio_xml(xml_payload)
            except ValidationError as error:
                message = error.messages[0] if getattr(error, "messages", None) else str(error)
                return JsonResponse({"detail": message}, status=400)
            if normalized_xml != diagram.read_xml():
                diagram.write_xml(normalized_xml)
                job = enqueue_drawio_export_job(
                    diagram.pk,
                    xml_payload=normalized_xml,
                    requested_by=request.user,
                    source="archforge_save",
                )
                return JsonResponse({"ok": True, "source_revision": diagram.source_revision, "job_id": str(job.id)})
            return JsonResponse({"ok": True, "source_revision": diagram.source_revision})

        upstream_method = request.method
        upstream_path = "api/" + api_path
        return _proxy_response(
            request,
            upstream_path,
            diagram=diagram,
            override_method=upstream_method,
            body=body,
        )

    # The workspace document is loaded by the Svelte app from its query string.
    if not path:
        diagram_id = request.GET.get("diagram_id", "").strip()
        if request.GET.get("mode") != "dodat" or not diagram_id:
            return JsonResponse({"detail": "A DoDAT diagram context is required."}, status=400)
        try:
            diagram = get_diagram_for_user(DrawIODiagram, request.user, pk=diagram_id)
            require_diagram_write(diagram, request.user)
        except (Http404, ValidationError, ValueError, TypeError):
            raise Http404("Diagram not found.") from None
    elif request.method not in {"GET", "HEAD"}:
        return HttpResponse(status=405)
    return _proxy_response(request, path)

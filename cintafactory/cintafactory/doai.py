# SPDX-License-Identifier: AGPL-3.0-only

"""DoDat's authenticated gateway for the optional DoAI service."""

import hashlib
import hmac
import json
import logging
import re
import struct
import time
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import RequestDataTooBig
from django.http.multipartparser import MultiPartParserError
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import strip_tags
from django.views.decorators.http import require_http_methods, require_safe

from dat.models import DAT, DATPartEntryType
from dat.permissions import filter_dat_queryset_for_user
from dat.templatetags.dat_extras import dat_columns, dat_has_drawio_columns

from .theming import load_theme_bundle

logger = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 16_000
MAX_ATTACHMENT_BYTES = 64_000
MAX_TURN_BYTES = 512_000
MAX_IMPORT_FILE_BYTES = 10_000_000
MAX_IMPORT_TURN_BYTES = 25_000_000
MAX_IMPORT_REQUEST_BYTES = 26_000_000
MAX_IMPORT_FILES = 5
MAX_RESPONSE_BYTES = 4_000_000
IMPORT_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".html", ".htm", ".csv",
    ".tsv", ".json", ".xml", ".txt", ".md", ".yaml", ".yml", ".log",
}
IMPORT_MAGIC = b"DOAI1"


class ImportRequestError(Exception):
    def __init__(self, code, status):
        self.code = code
        self.status = status
ASSET_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
ASSET_TYPES = {
    "css": "text/css",
    "js": "text/javascript",
    "svg": "image/svg+xml",
    "woff2": "font/woff2",
}
EMBED_POLICY = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'self'"
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


upstream = build_opener(ProxyHandler({}), NoRedirect())


def enabled():
    return bool(settings.DOAI_INTERNAL_URL and settings.DOAI_CONNECTOR_SECRET)


def template_context(_request):
    return {"doai_enabled": enabled()}


def _private(response):
    response["Cache-Control"] = "private, no-store"
    return response


def _error(code, status):
    return _private(JsonResponse({"error": code}, status=status))


def _dat_from_request(request):
    raw_pk = request.GET.get("dat")
    if raw_pk is None:
        return None
    try:
        dat_pk = UUID(raw_pk)
    except ValueError as exc:
        raise Http404 from exc
    return get_object_or_404(filter_dat_queryset_for_user(DAT.objects.all(), request.user), pk=dat_pk)


def _scope(dat):
    return "general" if dat is None else str(dat.pk)


def _signed_headers(request, target, scope, body, *, method=None):
    user_id = str(request.user.pk)
    timestamp = str(int(time.time()))
    body_digest = hashlib.sha256(body).hexdigest()
    canonical = "\n".join((timestamp, method or request.method, target, user_id, scope, body_digest))
    signature = hmac.new(settings.DOAI_CONNECTOR_SECRET.encode(), canonical.encode(), "sha256")
    return {
        "X-DoAI-User": user_id,
        "X-DoAI-Scope": scope,
        "X-DoAI-Timestamp": timestamp,
        "X-DoAI-Signature": signature.hexdigest(),
    }


def _forward(
    request, target, *, scope="general", payload=None, body_bytes=None, request_content_type=None,
    content_type="application/json", method=None, timeout=95,
):
    origin = settings.DOAI_INTERNAL_URL
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError:
        return _error("assistant_unavailable", 503)
    if (
        parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
        or parts.path not in {"", "/"} or parts.query or parts.fragment or port == 0
    ):
        return _error("assistant_unavailable", 503)

    if payload is not None and body_bytes is not None:
        return _error("assistant_unavailable", 503)
    body = body_bytes if body_bytes is not None else (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() if payload is not None else b""
    )
    headers = _signed_headers(request, target, scope, body, method=method)
    if payload is not None or body_bytes is not None:
        headers["Content-Type"] = request_content_type or "application/json"
    forwarded = Request(origin + target, body or None, headers, method=method or request.method)
    try:
        with upstream.open(forwarded, timeout=timeout) as result:
            data = result.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                return _error("assistant_unavailable", 502)
            response = HttpResponse(data, status=result.status, content_type=content_type)
    except HTTPError as exc:
        with exc:
            if content_type == "application/json" and exc.headers.get_content_type() == "application/json":
                data = exc.read(2049)
                if 400 <= exc.code < 600 and len(data) <= 2048:
                    return _private(HttpResponse(data, status=exc.code, content_type=content_type))
        return _error("assistant_unavailable", 502)
    except (URLError, OSError, ValueError):
        logger.warning("DoAI gateway could not reach its upstream")
        return _error("assistant_unavailable", 503)
    return _private(response)


@require_safe
def chat_page(request):
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), reverse("login"))
    return _private(render(request, "doai/chat.html"))


@require_safe
def embed(request):
    if not request.user.is_authenticated:
        raise Http404
    _dat_from_request(request)
    response = _forward(request, "/embed/", content_type="text/html; charset=utf-8")
    if response.status_code != 200:
        response = _private(render(request, "doai/unavailable.html", status=503))
    response["Content-Security-Policy"] = EMBED_POLICY
    return response


@require_safe
def bootstrap(request):
    if not request.user.is_authenticated:
        return _error("login_required", 401)
    dat = _dat_from_request(request)
    protected = dat is not None and dat.secure_export_requires_dual_admin_approval
    styles = []
    if load_theme_bundle() is None:
        styles.append("https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;700&display=swap")
    styles.extend([
        static("material/fonts/material-design-icons/material-icons.css"),
        static("material/fonts/roboto/style.css"),
        static("material/css/materialize.frontend.min.css"),
        static("css/global.css"),
        static("css/design-system.css"),
        reverse("theme_tokens_css"),
        static("dodat-theme/theme.css"),
    ])
    return _private(JsonResponse({
        "csrf_token": get_token(request),
        "dat": None if dat is None or protected else str(dat.pk),
        "protected": protected,
        "styles": styles,
    }))


@require_safe
def mascot(request, name):
    if not request.user.is_authenticated or name not in {"doai.js", "doai.css"}:
        raise Http404
    return _forward(request, f"/mascot/{name}", content_type=ASSET_TYPES[name.rsplit(".", 1)[1]])


@require_safe
def app_asset(request, asset):
    if (
        not request.user.is_authenticated or not ASSET_PATH.fullmatch(asset)
        or any(part.startswith(".") for part in asset.split("/"))
    ):
        raise Http404
    content_type = ASSET_TYPES.get(asset.rpartition(".")[2])
    if content_type is None:
        raise Http404
    return _forward(request, f"/_app/{asset}", content_type=content_type)


@require_safe
def extension_asset(request, asset):
    if not request.user.is_authenticated or asset not in {"proposals.js", "proposals.css"}:
        raise Http404
    return _forward(request, f"/extension/{asset}", content_type=ASSET_TYPES[asset.rsplit(".", 1)[1]])


def _proxy_conversation(request, target):
    if not request.user.is_authenticated:
        return _error("login_required", 401)
    dat = _dat_from_request(request)
    if dat is not None and dat.secure_export_requires_dual_admin_approval:
        return _error("protected_dat", 403)
    payload = {} if request.method == "POST" else None
    if request.method == "DELETE" and dat is not None:
        from django.db import transaction
        from .doai_proposals import lock_dat

        with transaction.atomic():
            lock_dat(dat.pk)
            _dat_from_request(request)
            return _forward(request, target, scope=_scope(dat), timeout=5)
    return _forward(request, target, scope=_scope(dat), payload=payload)


@require_http_methods(["GET", "POST"])
def conversations(request):
    return _proxy_conversation(request, "/api/conversations/")


@require_http_methods(["GET", "DELETE"])
def conversation(request, conversation_id):
    return _proxy_conversation(request, f"/api/conversations/{conversation_id}/")


def _plain(value):
    return "" if value is None else strip_tags(unescape(str(value))).replace("\x00", "").strip()


def _field_value(part):
    entries = part.doai_latest_entries
    value = part.render_value(entries[0].resolved_value if entries else None)
    if part.data_type != DATPartEntryType.REPEATER or not isinstance(value, list):
        return _plain(value)
    columns = [
        column for column in dat_columns(part.config)
        if isinstance(column, dict) and column.get("key") and not dat_has_drawio_columns({"columns": [column]})
        and column.get("render") != "drawio_actions"
    ]
    if not columns:
        return []
    return [
        {_plain(column.get("label", column["key"])): _plain(row.get(column["key"], "")) for column in columns}
        for row in value if isinstance(row, dict)
    ]


def _dat_context(dat, user):
    from dat.views import section_is_locked
    from .doai_proposals import field_descriptor, latest_entries

    locked = section_is_locked(None, dat=dat)
    sections = dat.sections.select_related("metadata").prefetch_related(Prefetch(
        "sub_sections__parts__entries",
        queryset=latest_entries(),
        to_attr="doai_latest_entries",
    ))
    context_sections = []
    for section in sections:
        section.dat = dat
        subsections = []
        for subsection in section.sub_sections.all():
            editable = not locked and subsection.can_user_edit(user)
            fields = []
            for part in subsection.parts.all():
                descriptor = field_descriptor(part) if editable else None
                value = descriptor.pop("current") if descriptor is not None else _field_value(part)
                if value or descriptor is not None:
                    field = {"label": _plain(part.label), "value": value}
                    if descriptor is not None:
                        field.update(id=str(part.pk), key=part.key, edit=descriptor)
                    fields.append(field)
            subsections.append({
                "id": str(subsection.pk), "slug": subsection.slug, "title": _plain(subsection.title), "fields": fields,
            })
        context_sections.append({"slug": section.slug, "title": _plain(section.title), "subsections": subsections})
    return {
        "reference": dat.display_reference(),
        "title": _plain(dat.title),
        "description": _plain(dat.description or ""),
        "sections": context_sections,
    }


def _attachments(raw):
    if not isinstance(raw, list) or len(raw) > 5:
        raise ValueError
    size = 0
    for file in raw:
        if not isinstance(file, dict) or set(file) != {"name", "text"}:
            raise ValueError
        name, content = file["name"], file["text"]
        if (not isinstance(name, str) or not name.strip() or len(name.encode()) > 255 or "\x00" in name
                or not isinstance(content, str) or not content.strip() or "\x00" in content):
            raise ValueError
        size += len(content.encode())
        if size > MAX_ATTACHMENT_BYTES:
            raise ValueError
    return raw


def _import_uploads(request):
    content_length = request.META.get("CONTENT_LENGTH")
    if content_length:
        try:
            if int(content_length) > MAX_IMPORT_REQUEST_BYTES:
                raise ImportRequestError("file_too_large", 413)
        except ValueError as exc:
            raise ImportRequestError("invalid_attachments", 400) from exc

    if request.FILES.keys() != {"files"} or request.POST:
        raise ImportRequestError("invalid_attachments", 400)
    uploads = request.FILES.getlist("files")
    if not uploads or len(uploads) > MAX_IMPORT_FILES:
        raise ImportRequestError("invalid_attachments", 400)

    total = 0
    encoded = bytearray(IMPORT_MAGIC)
    encoded.append(len(uploads))
    for upload in uploads:
        name = upload.name.replace("\\", "/").rsplit("/", 1)[-1]
        name_bytes = name.encode("utf-8")
        extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if (
            not name or len(name_bytes) > 255 or "\x00" in name
            or any(ord(char) < 32 for char in name) or upload.size <= 0
        ):
            raise ImportRequestError("invalid_attachments", 400)
        if extension not in IMPORT_EXTENSIONS:
            if not (upload.content_type or "").lower().startswith("text/"):
                raise ImportRequestError("unsupported_file", 415)
        if upload.size > MAX_IMPORT_FILE_BYTES:
            raise ImportRequestError("file_too_large", 413)
        total += upload.size
        if total > MAX_IMPORT_TURN_BYTES:
            raise ImportRequestError("file_too_large", 413)

        data = upload.read(MAX_IMPORT_FILE_BYTES + 1)
        if len(data) != upload.size or len(data) > MAX_IMPORT_FILE_BYTES:
            raise ImportRequestError("invalid_attachments", 400)
        if extension not in IMPORT_EXTENSIONS:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ImportRequestError("unsupported_file", 415) from exc
        encoded.extend(struct.pack(">H", len(name_bytes)))
        encoded.extend(name_bytes)
        encoded.extend(struct.pack(">I", len(data)))
        encoded.extend(data)
    return bytes(encoded)


@require_http_methods(["POST"])
def import_files(request):
    if not request.user.is_authenticated:
        return _error("login_required", 401)
    dat = _dat_from_request(request)
    if dat is not None and dat.secure_export_requires_dual_admin_approval:
        return _error("protected_dat", 403)
    if request.content_type != "multipart/form-data":
        return _error("invalid_attachments", 400)
    try:
        body = _import_uploads(request)
    except ImportRequestError as exc:
        return _error(exc.code, exc.status)
    except (RequestDataTooBig, MultiPartParserError, ValueError):
        return _error("invalid_attachments", 400)
    return _forward(
        request,
        "/api/import/",
        scope=_scope(dat),
        body_bytes=body,
        request_content_type="application/vnd.doai.file-import",
        timeout=95,
    )


@require_http_methods(["POST"])
def send_turn(request, conversation_id):
    if not request.user.is_authenticated:
        return _error("login_required", 401)
    dat = _dat_from_request(request)
    if dat is not None and dat.secure_export_requires_dual_admin_approval:
        return _error("protected_dat", 403)
    if request.content_type != "application/json":
        return _error("invalid_message", 400)
    try:
        if len(request.body) > MAX_TURN_BYTES:
            return _error("invalid_message", 400)
        data = json.loads(request.body)
        if (not isinstance(data, dict) or not {"message", "request_id"} <= data.keys()
                or data.keys() - {"message", "request_id", "attachments"}):
            return _error("invalid_message", 400)
        message = data["message"].strip() if isinstance(data["message"], str) else ""
        request_id = str(UUID(data["request_id"]))
        if not message or "\x00" in message or len(message.encode()) > MAX_MESSAGE_BYTES:
            return _error("invalid_message", 400)
    except (ValueError, TypeError, AttributeError, RequestDataTooBig):
        return _error("invalid_message", 400)

    payload = {"message": message, "request_id": request_id}
    try:
        if attachments := _attachments(data.get("attachments", [])):
            payload["attachments"] = attachments
    except ValueError:
        return _error("invalid_attachments", 400)
    if dat is not None:
        context = _dat_context(dat, request.user)
        if len(json.dumps(context, ensure_ascii=False, separators=(",", ":")).encode()) > settings.DOAI_CONTEXT_MAX_BYTES:
            return _error("dat_context_too_large", 413)
        payload["context"] = context
    if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_TURN_BYTES:
        return _error("invalid_attachments", 413)
    return _forward(request, f"/api/conversations/{conversation_id}/turns/", scope=_scope(dat), payload=payload)

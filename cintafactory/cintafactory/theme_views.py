# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import hashlib

from django.http import HttpResponse, HttpResponseNotModified
from django.views.decorators.http import require_safe

from .theming import render_theme_tokens_css


@require_safe
def theme_tokens_css(request):
    css = render_theme_tokens_css()
    etag = hashlib.sha256(css.encode("utf-8")).hexdigest()
    quoted_etag = f'"{etag}"'
    if request.headers.get("If-None-Match") == quoted_etag:
        response = HttpResponseNotModified()
    else:
        response = HttpResponse(css, content_type="text/css; charset=utf-8")
    response["ETag"] = quoted_etag
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response

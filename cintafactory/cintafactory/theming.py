# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage

THEME_SCHEMA_VERSION = 1
THEME_STATIC_PREFIX = "dodat-theme"
THEME_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
CSS_VALUE_FORBIDDEN_PATTERN = re.compile(r"[;{}<>\x00-\x1f]")

# Public token names map to the shared DoDat token layer. The --cinta aliases
# keep existing Django templates and styles working while LikeC4 consumes the
# brand-neutral --dodat names.
TOKEN_CSS_VARIABLES: dict[str, tuple[str, ...]] = {
    "color.canvas": ("--dodat-color-canvas", "--cinta-color-canvas"),
    "color.surface": ("--dodat-color-surface", "--cinta-color-surface"),
    "color.surface-subtle": ("--dodat-color-surface-subtle", "--cinta-color-surface-subtle"),
    "color.text": ("--dodat-color-text", "--cinta-color-text"),
    "color.text-secondary": ("--dodat-color-text-secondary", "--cinta-color-text-secondary"),
    "color.text-muted": ("--dodat-color-text-muted", "--cinta-color-text-muted"),
    "color.text-faint": ("--dodat-color-text-faint", "--cinta-color-text-faint"),
    "color.border": ("--dodat-color-border", "--cinta-color-border"),
    "color.border-subtle": ("--dodat-color-border-subtle", "--cinta-color-border-subtle"),
    "color.brand.50": ("--dodat-color-brand-50", "--cinta-color-brand-50"),
    "color.brand.100": ("--dodat-color-brand-100", "--cinta-color-brand-100"),
    "color.brand.300": ("--dodat-color-brand-300", "--cinta-color-brand-300"),
    "color.brand.500": ("--dodat-color-brand-500", "--cinta-color-brand-500"),
    "color.brand.600": ("--dodat-color-brand-600", "--cinta-color-brand-600"),
    "color.brand.700": ("--dodat-color-brand-700", "--cinta-color-brand-700"),
    "color.brand.800": ("--dodat-color-brand-800", "--cinta-color-brand-800"),
    "color.success": ("--dodat-color-success", "--cinta-color-success"),
    "color.success-strong": ("--dodat-color-success-strong", "--cinta-color-success-strong"),
    "color.success-bg": ("--dodat-color-success-bg", "--cinta-color-success-bg"),
    "color.success-text": ("--dodat-color-success-text", "--cinta-color-success-text"),
    "color.warning": ("--dodat-color-warning", "--cinta-color-warning"),
    "color.warning-strong": ("--dodat-color-warning-strong", "--cinta-color-warning-strong"),
    "color.warning-bg": ("--dodat-color-warning-bg", "--cinta-color-warning-bg"),
    "color.warning-text": ("--dodat-color-warning-text", "--cinta-color-warning-text"),
    "color.danger": ("--dodat-color-danger", "--cinta-color-danger"),
    "color.danger-strong": ("--dodat-color-danger-strong", "--cinta-color-danger-strong"),
    "color.danger-bg": ("--dodat-color-danger-bg", "--cinta-color-danger-bg"),
    "color.danger-text": ("--dodat-color-danger-text", "--cinta-color-danger-text"),
    "color.info": ("--dodat-color-info", "--cinta-color-info"),
    "color.info-bg": ("--dodat-color-info-bg", "--cinta-color-info-bg"),
    "color.info-text": ("--dodat-color-info-text", "--cinta-color-info-text"),
    "color.status.todo": ("--dodat-color-status-todo", "--cinta-color-status-todo"),
    "color.status.todo-tint": ("--dodat-color-status-todo-tint", "--cinta-color-status-todo-tint"),
    "color.status.todo-text": ("--dodat-color-status-todo-text", "--cinta-color-status-todo-text"),
    "color.status.in-progress": ("--dodat-color-status-in-progress", "--cinta-color-status-in-progress"),
    "color.status.in-progress-tint": ("--dodat-color-status-in-progress-tint", "--cinta-color-status-in-progress-tint"),
    "color.status.in-progress-text": ("--dodat-color-status-in-progress-text", "--cinta-color-status-in-progress-text"),
    "color.status.review": ("--dodat-color-status-review", "--cinta-color-status-review"),
    "color.status.review-tint": ("--dodat-color-status-review-tint", "--cinta-color-status-review-tint"),
    "color.status.review-text": ("--dodat-color-status-review-text", "--cinta-color-status-review-text"),
    "color.status.reserve": ("--dodat-color-status-reserve", "--cinta-color-status-reserve"),
    "color.status.reserve-tint": ("--dodat-color-status-reserve-tint", "--cinta-color-status-reserve-tint"),
    "color.status.reserve-text": ("--dodat-color-status-reserve-text", "--cinta-color-status-reserve-text"),
    "color.status.refused": ("--dodat-color-status-refused", "--cinta-color-status-refused"),
    "color.status.refused-tint": ("--dodat-color-status-refused-tint", "--cinta-color-status-refused-tint"),
    "color.status.refused-text": ("--dodat-color-status-refused-text", "--cinta-color-status-refused-text"),
    "color.status.validated": ("--dodat-color-status-validated", "--cinta-color-status-validated"),
    "color.status.validated-tint": ("--dodat-color-status-validated-tint", "--cinta-color-status-validated-tint"),
    "color.status.validated-text": ("--dodat-color-status-validated-text", "--cinta-color-status-validated-text"),
    "color.status.foreground": ("--dodat-color-status-foreground", "--cinta-color-status-foreground"),
    "font.family": ("--dodat-font-family", "--cinta-font-family-base"),
    "font.mono": ("--dodat-font-mono",),
    "font.size.base": ("--dodat-font-size-base",),
    "font.weight.heading": ("--dodat-font-weight-heading",),
    "radius.control": ("--dodat-radius-control", "--cinta-radius-control"),
    "radius.navigation": ("--dodat-radius-navigation", "--cinta-radius-nav"),
    "radius.card": ("--dodat-radius-card", "--cinta-radius-card"),
    "radius.pill": ("--dodat-radius-pill", "--cinta-radius-pill"),
    "shadow.card": ("--dodat-shadow-card", "--cinta-shadow-card"),
    "shadow.popover": ("--dodat-shadow-popover", "--cinta-shadow-popover"),
    "focus.ring": ("--dodat-focus-ring", "--cinta-focus-ring"),
    "layout.sidebar.width": ("--dodat-sidebar-width", "--cinta-sidebar-width"),
    "layout.sidebar.mobile-width": ("--dodat-sidebar-mobile-width", "--cinta-sidebar-mobile-width"),
    "layout.topbar.height": ("--dodat-topbar-height", "--cinta-topbar-height"),
    **{
        f"space.{step}": (f"--dodat-space-{step}", f"--cinta-space-{step}")
        for step in (1, 2, 3, 4, 5, 6, 8)
    },
}


class ThemeConfigurationError(ValueError):
    """Raised when a configured theme bundle is invalid."""


@dataclass(frozen=True)
class ThemeBundle:
    root: Path
    theme_id: str
    name: str
    tokens: dict[str, str]
    brand: dict[str, str]
    css_path: Path | None


def configured_theme_dir() -> Path | None:
    configured = getattr(settings, "DODAT_THEME_DIR", None)
    if not configured:
        return None
    return Path(configured).expanduser().resolve()


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ThemeConfigurationError(f"Could not read {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise ThemeConfigurationError(f"{label} must contain a JSON object.")
    return value


def _validate_bundle_file(root: Path, filename: str) -> Path:
    path = root / filename
    if path.is_symlink() or not path.is_file():
        raise ThemeConfigurationError(f"Theme bundle requires a regular {filename} file.")
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ThemeConfigurationError(f"Theme {filename} must stay inside the theme bundle.") from exc
    return path


def _validate_asset(root: Path, raw_path: Any, label: str) -> str:
    if not isinstance(raw_path, str) or not raw_path or "\\" in raw_path:
        raise ThemeConfigurationError(f"Theme {label} must be a relative asset path.")
    relative = PurePosixPath(raw_path)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ThemeConfigurationError(f"Theme {label} must stay inside the theme bundle.")
    asset_path = root.joinpath(*relative.parts)
    try:
        asset_path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ThemeConfigurationError(f"Theme {label} must stay inside the theme bundle.") from exc
    if not asset_path.is_file():
        raise ThemeConfigurationError(f"Theme {label} asset does not exist: {raw_path}")
    return relative.as_posix()


def _validate_css_value(token_name: str, raw_value: Any) -> str:
    if not isinstance(raw_value, str):
        raise ThemeConfigurationError(f"Theme token '{token_name}' must be a CSS value string.")
    value = raw_value.strip()
    lowered = value.lower()
    if (
        not value
        or len(value) > 256
        or CSS_VALUE_FORBIDDEN_PATTERN.search(value)
        or "/*" in value
        or "*/" in value
        or "url(" in lowered
        or "expression(" in lowered
    ):
        raise ThemeConfigurationError(f"Theme token '{token_name}' contains an unsupported CSS value.")
    return value


def _load_theme_bundle_uncached(root_text: str, manifest_mtime_ns: int, tokens_mtime_ns: int) -> ThemeBundle:
    del manifest_mtime_ns, tokens_mtime_ns
    root = Path(root_text)
    if not root.is_dir():
        raise ThemeConfigurationError(f"DODAT_THEME_DIR is not a directory: {root}")

    manifest_path = _validate_bundle_file(root, "manifest.json")
    manifest = _read_json(manifest_path, "manifest.json")
    if manifest.get("schema_version") != THEME_SCHEMA_VERSION:
        raise ThemeConfigurationError(
            f"Theme manifest schema_version must be {THEME_SCHEMA_VERSION}."
        )
    theme_id = manifest.get("id")
    name = manifest.get("name")
    if not isinstance(theme_id, str) or not THEME_ID_PATTERN.fullmatch(theme_id):
        raise ThemeConfigurationError("Theme manifest id must be a lowercase slug.")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ThemeConfigurationError("Theme manifest name must be a non-empty string of at most 120 characters.")

    tokens_path = _validate_bundle_file(root, "tokens.json")
    token_file = _read_json(tokens_path, "tokens.json")
    if token_file.get("schema_version") != THEME_SCHEMA_VERSION:
        raise ThemeConfigurationError(
            f"Theme tokens schema_version must be {THEME_SCHEMA_VERSION}."
        )
    tokens = token_file.get("tokens")
    if not isinstance(tokens, dict):
        raise ThemeConfigurationError("Theme tokens.json must contain a 'tokens' object.")
    unknown_tokens = sorted(set(tokens) - set(TOKEN_CSS_VARIABLES))
    if unknown_tokens:
        raise ThemeConfigurationError(f"Unknown theme token(s): {', '.join(unknown_tokens)}")
    safe_tokens = {
        token_name: _validate_css_value(token_name, raw_value)
        for token_name, raw_value in tokens.items()
    }

    brand_data = manifest.get("brand", {})
    if not isinstance(brand_data, dict):
        raise ThemeConfigurationError("Theme manifest 'brand' must be an object.")
    brand: dict[str, str] = {}
    for field in ("logo", "mark", "favicon"):
        if field in brand_data:
            brand[field] = _validate_asset(root, brand_data[field], f"brand.{field}")
    label = brand_data.get("label")
    if label is not None:
        if not isinstance(label, str) or len(label) > 80:
            raise ThemeConfigurationError("Theme brand label must be a string of at most 80 characters.")
        brand["label"] = label

    css_path = root / "theme.css"
    if css_path.is_symlink():
        raise ThemeConfigurationError("Theme theme.css must be a regular file.")
    if css_path.exists() and not css_path.is_file():
        raise ThemeConfigurationError("Theme theme.css must be a regular file.")
    if css_path.is_file():
        try:
            css_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ThemeConfigurationError(f"Could not read theme.css: {exc}") from exc
    else:
        css_path = None

    return ThemeBundle(
        root=root,
        theme_id=theme_id,
        name=name.strip(),
        tokens=safe_tokens,
        brand=brand,
        css_path=css_path,
    )


@lru_cache(maxsize=16)
def _load_theme_bundle_cached(root_text: str, manifest_mtime_ns: int, tokens_mtime_ns: int) -> ThemeBundle:
    return _load_theme_bundle_uncached(root_text, manifest_mtime_ns, tokens_mtime_ns)


def load_theme_bundle() -> ThemeBundle | None:
    root = configured_theme_dir()
    if root is None:
        return None
    try:
        manifest_mtime_ns = (root / "manifest.json").stat().st_mtime_ns
        tokens_mtime_ns = (root / "tokens.json").stat().st_mtime_ns
    except OSError as exc:
        raise ThemeConfigurationError(f"Theme bundle is incomplete at {root}: {exc}") from exc
    return _load_theme_bundle_cached(str(root), manifest_mtime_ns, tokens_mtime_ns)


def clear_theme_cache() -> None:
    _load_theme_bundle_cached.cache_clear()


def render_theme_tokens_css() -> str:
    bundle = load_theme_bundle()
    if bundle is None or not bundle.tokens:
        return ":root {}\n"
    declarations = []
    for token_name, value in bundle.tokens.items():
        for variable in TOKEN_CSS_VARIABLES[token_name]:
            declarations.append(f"  {variable}: {value};")
    return ":root {\n" + "\n".join(declarations) + "\n}\n"


def theme_branding_context() -> dict[str, str | bool]:
    bundle = load_theme_bundle()
    if bundle is None:
        return {
            "theme_bundle_enabled": False,
            "theme_name": "",
            "theme_brand_label": "",
            "theme_logo_url": "",
            "theme_mark_url": "",
            "theme_favicon_url": "",
        }

    def asset_url(asset: str) -> str:
        return staticfiles_storage.url(f"{THEME_STATIC_PREFIX}/{asset}")

    logo_asset = bundle.brand.get("logo") or bundle.brand.get("mark")
    mark_asset = bundle.brand.get("mark") or logo_asset
    return {
        "theme_bundle_enabled": True,
        "theme_name": bundle.name,
        "theme_brand_label": bundle.brand.get("label", ""),
        "theme_logo_url": asset_url(logo_asset) if logo_asset else "",
        "theme_mark_url": asset_url(mark_asset) if mark_asset else "",
        "theme_favicon_url": asset_url(bundle.brand["favicon"]) if "favicon" in bundle.brand else "",
    }

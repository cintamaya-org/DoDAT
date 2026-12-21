# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from .theming import (
    ThemeConfigurationError,
    clear_theme_cache,
    load_theme_bundle,
    render_theme_tokens_css,
    theme_branding_context,
)


class ThemeBundleTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.theme_dir = Path(self.temp_dir.name)
        (self.theme_dir / "assets").mkdir()
        (self.theme_dir / "assets" / "logo.svg").write_text("<svg></svg>", encoding="utf-8")
        (self.theme_dir / "assets" / "favicon.svg").write_text("<svg></svg>", encoding="utf-8")
        (self.theme_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": "example-company",
                    "name": "Example Company Design System",
                    "brand": {
                        "label": "Example",
                        "logo": "assets/logo.svg",
                        "favicon": "assets/favicon.svg",
                    },
                }
            ),
            encoding="utf-8",
        )
        self.write_tokens({"color.brand.600": "#123456", "font.family": "Example Sans, sans-serif"})
        (self.theme_dir / "theme.css").write_text(":root { --example-extra: 1; }\n", encoding="utf-8")

    def tearDown(self):
        clear_theme_cache()
        self.temp_dir.cleanup()
        super().tearDown()

    def write_tokens(self, tokens):
        (self.theme_dir / "tokens.json").write_text(
            json.dumps({"schema_version": 1, "tokens": tokens}),
            encoding="utf-8",
        )
        clear_theme_cache()

    def test_unset_theme_keeps_builtin_theme_and_empty_token_stylesheet(self):
        with override_settings(DODAT_THEME_DIR=None):
            clear_theme_cache()
            self.assertIsNone(load_theme_bundle())
            self.assertEqual(render_theme_tokens_css(), ":root {}\n")

    def test_valid_theme_loads_tokens_assets_and_branding(self):
        with override_settings(DODAT_THEME_DIR=self.theme_dir):
            clear_theme_cache()
            bundle = load_theme_bundle()
            css = render_theme_tokens_css()
            branding = theme_branding_context()

        self.assertEqual(bundle.theme_id, "example-company")
        self.assertIn("--dodat-color-brand-600: #123456;", css)
        self.assertIn("--cinta-color-brand-600: #123456;", css)
        self.assertIn("--dodat-font-family: Example Sans, sans-serif;", css)
        self.assertTrue(branding["theme_bundle_enabled"])
        self.assertEqual(branding["theme_brand_label"], "Example")
        self.assertIn("dodat-theme/assets/logo.svg", branding["theme_logo_url"])
        self.assertIn("dodat-theme/assets/favicon.svg", branding["theme_favicon_url"])

    def test_unknown_token_and_css_injection_are_rejected(self):
        with override_settings(DODAT_THEME_DIR=self.theme_dir):
            self.write_tokens({"color.not-supported": "red"})
            with self.assertRaisesMessage(ThemeConfigurationError, "Unknown theme token"):
                load_theme_bundle()

            self.write_tokens({"color.brand.600": "red; color: blue"})
            with self.assertRaisesMessage(ThemeConfigurationError, "unsupported CSS value"):
                load_theme_bundle()

    def test_asset_paths_cannot_escape_bundle(self):
        manifest_path = self.theme_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["brand"]["logo"] = "../outside.svg"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        clear_theme_cache()

        with override_settings(DODAT_THEME_DIR=self.theme_dir):
            with self.assertRaisesMessage(ThemeConfigurationError, "stay inside"):
                load_theme_bundle()

    def test_check_theme_management_command_reports_invalid_bundle(self):
        (self.theme_dir / "tokens.json").write_text("not-json", encoding="utf-8")

        with override_settings(DODAT_THEME_DIR=self.theme_dir):
            clear_theme_cache()
            with self.assertRaises(CommandError):
                call_command("check_theme", verbosity=0)

    def test_theme_stylesheet_endpoint_serves_css_and_etag(self):
        with override_settings(DODAT_THEME_DIR=self.theme_dir):
            clear_theme_cache()
            response = self.client.get(reverse("theme_tokens_css"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "text/css; charset=utf-8")
            self.assertIn("--dodat-color-brand-600: #123456;", response.content.decode())
            self.assertEqual(response["Cache-Control"], "no-cache")

            cached = self.client.get(reverse("theme_tokens_css"), HTTP_IF_NONE_MATCH=response["ETag"])
            self.assertEqual(cached.status_code, 304)

    @override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies")
    def test_login_loads_theme_after_application_styles(self):
        with override_settings(DODAT_THEME_DIR=None):
            clear_theme_cache()
            response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("/theme/tokens.css", html)
        self.assertIn("dodat-theme/theme.css", html)
        self.assertLess(html.index("css/login.css"), html.index("dodat-theme/theme.css"))

# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from django.core.management.base import BaseCommand, CommandError

from cintafactory.theming import ThemeConfigurationError, load_theme_bundle


class Command(BaseCommand):
    help = "Validate the configured DoDat theme bundle."
    requires_system_checks = ()

    def handle(self, *args, **options):
        try:
            bundle = load_theme_bundle()
        except ThemeConfigurationError as exc:
            raise CommandError(str(exc)) from exc

        if bundle is None:
            self.stdout.write("Built-in DoDat theme active.")
            return

        self.stdout.write(f"Theme '{bundle.theme_id}' ({bundle.name}) is valid.")

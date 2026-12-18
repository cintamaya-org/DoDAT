# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from workflows.sync import sync_selected_workflow, upgrade_legacy_workflows
from workflows.exceptions import WorkflowError


class Command(BaseCommand):
    help = "Publish the selected workflow and restart open DATs using another version."

    def add_arguments(self, parser):
        parser.add_argument("--json", dest="json_path", help="Publish a workflow graph from a JSON file.")
        parser.add_argument(
            "--check",
            action="store_true",
            help="Validate and preview synchronization, then roll back all database writes.",
        )
        parser.add_argument(
            "--upgrade-legacy",
            action="store_true",
            help="Upgrade legacy DATs to the approval graph while preserving existing graph publications.",
        )

    def handle(self, *args, **options):
        try:
            if options["upgrade_legacy"]:
                result = upgrade_legacy_workflows(options["json_path"], preview=options["check"])
            else:
                result = sync_selected_workflow(options["json_path"], preview=options["check"])
        except WorkflowError as exc:
            raise CommandError(str(exc)) from exc
        if options["upgrade_legacy"]:
            mode = "Preview" if options["check"] else "Upgraded"
            message = (
                f"{mode} legacy workflows to graph v{result.target_version}. "
                f"Open DATs restarted: {result.migrated}. Closed DATs archived: {result.archived}."
            )
            if options["check"]:
                message += " No changes saved."
        elif options["check"]:
            message = f"Workflow v{result.target_version} is valid. Open DATs to restart: {result.migrated}. No changes saved."
        else:
            message = f"Published workflow v{result.target_version}. Open DATs restarted: {result.migrated}."
        self.stdout.write(self.style.SUCCESS(message))

# SPDX-License-Identifier: AGPL-3.0-only
"""CLI-only debug reset of DAT workflow and section validation state."""

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from dat.models import DAT, DATPart, DATReserveHistory, DATReserveHistoryAction
from dat.sections import SECTION_STATUS_DEFAULT, SECTION_STATUS_ENTRY_KEY
from workflows.graph_engine import _execution
from workflows.models import Workflow
from workflows.services import restart_dat


def reset_section_statuses(dat, *, apply):
    """Update only saved validation fields, retaining the rest of each row."""
    changed_count = 0
    reserve_count = 0
    parts = DATPart.objects.filter(
        sub_section__section__dat=dat,
        key=SECTION_STATUS_ENTRY_KEY,
    )
    status_parts = list(parts.filter(sub_section__section__metadata__slug="validation"))
    if not status_parts:
        # Match the legacy lookup when the validation section has been moved.
        status_parts = list(parts[:1])
    for part in status_parts:
        rows = part.value
        if not isinstance(rows, list):
            continue

        updated_rows = []
        for row in rows:
            if not isinstance(row, dict):
                updated_rows.append(row)
                continue

            updated = {
                **row,
                "statut": SECTION_STATUS_DEFAULT,
                "statut_responsable": SECTION_STATUS_DEFAULT,
                "reserve_message": "",
                "reserve_by_id": None,
                "reserve_by_display": "",
            }
            updated_rows.append(updated)
            if updated != row:
                changed_count += 1

            reserve_message = row.get("reserve_message")
            if reserve_message:
                reserve_count += 1
                if apply:
                    DATReserveHistory.objects.create(
                        dat=dat,
                        section_slug=row.get("section_slug") or "",
                        section_title=row.get("section") or "",
                        action=DATReserveHistoryAction.CLEARED,
                        reserve_message=reserve_message,
                        reserved_by_display="Système",
                    )

        if apply and updated_rows != rows:
            part.update_value(updated_rows)

    return changed_count, reserve_count


class Command(BaseCommand):
    help = (
        "Debug: restart every DAT on the active approval graph and reset section "
        "statuses, preserving content and history. Dry-run by default."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Persist the reset for all DATs, including closed and archived DATs.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        examined = 0
        section_count = 0
        reserve_count = 0

        with transaction.atomic(), _execution():
            content_type = ContentType.objects.filter(
                app_label=DAT._meta.app_label,
                model=DAT._meta.model_name,
            ).first()
            workflows = Workflow.objects.filter(
                code="dat-validation", content_type=content_type, is_active=True,
            )
            if apply:
                # Match the lock order used during workflow publication and approval.
                workflows = workflows.select_for_update()
            workflow = workflows.first()
            if not workflow or not workflow.active_version_id:
                raise CommandError("Active DAT validation workflow is not configured.")
            version = workflow.active_version
            if version.specification.get("schema_version") != 2:
                raise CommandError("The active DAT workflow must be an approval graph.")

            dat_ids = DAT.objects.order_by("pk").values_list("pk", flat=True)
            for dat_id in dat_ids.iterator(chunk_size=100):
                dats = DAT.objects.filter(pk=dat_id)
                if apply:
                    instance = workflow.instances.select_for_update().filter(
                        content_type=content_type, object_id=str(dat_id),
                    ).first()
                    dats = dats.select_for_update()
                dat = dats.first()
                if dat is None:
                    continue

                examined += 1
                changed, reserves = reset_section_statuses(dat, apply=apply)
                section_count += changed
                reserve_count += reserves
                if apply:
                    restart_dat(workflow, dat, instance, defer_reconciliation=True)

        mode = "applied" if apply else "dry-run (use --apply to persist)"
        self.stdout.write(self.style.SUCCESS(
            f"{mode}: DATs={examined}, section rows={section_count}, "
            f"reserves={reserve_count}, target=v{version.version}"
        ))

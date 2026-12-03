# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

from itertools import batched

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Prefetch

from dat.models import DAT, DATPart, DATPartEntry, DATSection
from dat.sections import (
    SECTION_STATUS_BLOCKED_VALUE,
    SECTION_STATUS_DEFAULT,
    SECTION_STATUS_ENTRY_KEY,
    SECTION_STATUS_VALIDATED_VALUE,
    section_has_status,
)
from workflows.graph_engine import is_graph
from workflows.graph_schema import TERMINAL_STATES
from workflows.models import Workflow, WorkflowInstance


def audit_section_status_rows(
    raw_rows,
    expected_sections: dict[str, str],
    allowed_statuses: set[str],
) -> list[tuple[str, str]]:
    """Return read-only findings for a DAT's saved section status rows."""
    findings: list[tuple[str, str]] = []
    if not isinstance(raw_rows, list):
        return [("section_status_payload_invalid", "saved rows are not a list")]

    sections_by_title = {title: slug for slug, title in expected_sections.items()}
    seen_slugs: set[str] = set()
    for row_index, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            findings.append(("section_status_row_invalid", f"row {row_index} is not an object"))
            continue

        raw_slug = row.get("section_slug")
        slug = str(raw_slug).strip() if raw_slug not in (None, "") else ""
        if not slug:
            title = str(row.get("section") or "").strip()
            slug = sections_by_title.get(title, "")
            if slug:
                findings.append(("section_status_slug_missing", f"row {row_index} uses title {title!r}"))
            else:
                findings.append(("section_status_row_stale", f"row {row_index} has no known section identifier"))
                continue

        if slug not in expected_sections:
            findings.append(("section_status_row_stale", f"row {row_index} references {slug!r}"))
            continue
        if slug in seen_slugs:
            findings.append(("section_status_row_duplicate", f"section {slug!r} appears more than once"))
        seen_slugs.add(slug)

        title = str(row.get("section") or "").strip()
        if title != expected_sections[slug]:
            findings.append(("section_status_title_stale", f"{slug!r} is labelled {title!r}"))
        for field in ("statut", "statut_responsable"):
            value = row.get(field)
            if str(value) not in allowed_statuses:
                findings.append(
                    ("section_status_value_invalid", f"{slug!r}.{field} has value {value!r}")
                )
        if (
            row.get("statut_responsable") == SECTION_STATUS_VALIDATED_VALUE
            and row.get("statut") != SECTION_STATUS_VALIDATED_VALUE
        ):
            findings.append(
                (
                    "responsible_validation_without_section_validation",
                    f"{slug!r} is validated by its responsible while section status is {row.get('statut')!r}",
                )
            )
        reserve_message = str(row.get("reserve_message") or "").strip()
        reserve_owner = row.get("reserve_by_id")
        reserve_display = str(row.get("reserve_by_display") or "").strip()
        if reserve_message and (reserve_owner in (None, "") or not reserve_display):
            findings.append(
                ("section_reserve_owner_missing", f"{slug!r} has a reserve message without complete owner details")
            )
        elif not reserve_message and (reserve_owner not in (None, "") or reserve_display):
            findings.append(
                ("section_reserve_owner_stale", f"{slug!r} has reserve owner details without a reserve message")
            )

    for slug in sorted(expected_sections.keys() - seen_slugs):
        findings.append(("section_status_row_missing", f"section {slug!r} has no saved row"))
    return findings


def _status_choice_values(part: DATPart | None) -> set[str]:
    config = part.config if part and isinstance(part.config, dict) else {}
    columns = config.get("columns")
    if isinstance(columns, list):
        values = {
            str(choice["value"])
            for column in columns
            if isinstance(column, dict) and column.get("key") in {"statut", "statut_responsable"}
            for choice in (column.get("choices") if isinstance(column.get("choices"), list) else [])
            if isinstance(choice, dict) and choice.get("value") not in (None, "")
        }
        if values:
            return values
    return {
        SECTION_STATUS_DEFAULT,
        SECTION_STATUS_BLOCKED_VALUE,
        SECTION_STATUS_VALIDATED_VALUE,
    }


class Command(BaseCommand):
    help = "Report DAT workflow and section-status integrity findings without changing data."

    def handle(self, *args, **options):
        content_type = ContentType.objects.filter(
            app_label=DAT._meta.app_label,
            model=DAT._meta.model_name,
        ).first()
        if content_type is None:
            raise CommandError("DAT content type is not configured.")
        workflow = (
            Workflow.objects.filter(
                code="dat-validation",
                content_type=content_type,
                is_active=True,
            )
            .select_related("active_version")
            .first()
        )
        if workflow is None or workflow.active_version_id is None:
            raise CommandError("Active DAT validation workflow is not configured.")

        examined = 0
        affected = 0
        finding_count = 0
        archived_legacy_count = 0
        dat_rows = DAT.objects.select_related("application").order_by("pk").iterator(chunk_size=200)
        for dat_batch in batched(dat_rows, 200):
            dat_ids = [dat.pk for dat in dat_batch]
            object_ids = [str(dat_id) for dat_id in dat_ids]
            instances = {
                instance.object_id: instance
                for instance in WorkflowInstance.objects.filter(
                    workflow=workflow,
                    content_type=content_type,
                    object_id__in=object_ids,
                ).select_related("definition_version")
            }
            expected_sections: dict[object, dict[str, str]] = {dat_id: {} for dat_id in dat_ids}
            for section in DATSection.objects.filter(dat_id__in=dat_ids).select_related("metadata"):
                if section_has_status(section.slug):
                    expected_sections[section.dat_id][section.slug] = section.title or section.slug

            status_parts: dict[object, list[DATPart]] = {dat_id: [] for dat_id in dat_ids}
            part_prefetch = Prefetch(
                "entries",
                queryset=DATPartEntry.objects.select_related("payload").order_by("-updated_at", "-id"),
            )
            parts = (
                DATPart.objects.filter(
                    sub_section__section__dat_id__in=dat_ids,
                    sub_section__section__metadata__slug="validation",
                    key=SECTION_STATUS_ENTRY_KEY,
                )
                .select_related("sub_section__section")
                .prefetch_related(part_prefetch)
            )
            for part in parts:
                status_parts[part.sub_section.section.dat_id].append(part)

            for dat in dat_batch:
                examined += 1
                instance = instances.get(str(dat.pk))
                findings: list[tuple[str, str]] = []
                if instance is None:
                    findings.append(("workflow_instance_missing", "no pinned DAT workflow instance"))
                else:
                    if dat.status != instance.current_state:
                        findings.append(
                            (
                                "workflow_status_projection_mismatch",
                                f"DAT status is {dat.status!r}; workflow state is {instance.current_state!r}",
                            )
                        )
                    is_closed = instance.current_state in TERMINAL_STATES or bool(instance.data.get("archived"))
                    if not is_graph(instance) and not is_closed:
                        findings.append(
                            (
                                "workflow_legacy_open",
                                f"open DAT is pinned to workflow v{instance.definition_version.version}",
                            )
                        )
                    elif instance.definition_version_id != workflow.active_version_id and not is_closed:
                        findings.append(
                            (
                                "workflow_version_stale",
                                f"open DAT uses v{instance.definition_version.version}; active version is v{workflow.active_version.version}",
                            )
                        )
                    elif not is_graph(instance):
                        archived_legacy_count += 1

                dat_status_parts = status_parts[dat.pk]
                if not dat_status_parts:
                    findings.append(("section_status_part_missing", "validation section has no suivi_sections part"))
                else:
                    if len(dat_status_parts) > 1:
                        findings.append(
                            ("section_status_part_duplicate", f"found {len(dat_status_parts)} suivi_sections parts")
                        )
                    status_part = dat_status_parts[0]
                    current_entry = status_part._get_current_entry()
                    raw_rows = current_entry.resolved_value if current_entry is not None else None
                    findings.extend(
                        audit_section_status_rows(
                            raw_rows,
                            expected_sections[dat.pk],
                            _status_choice_values(status_part),
                        )
                    )

                if findings:
                    affected += 1
                    finding_count += len(findings)
                    reference = dat.reference or str(dat.pk)
                    details = "; ".join(f"{code}: {detail}" for code, detail in findings)
                    self.stdout.write(f"DAT {reference} [{dat.pk}]: {details}")

        self.stdout.write(
            "DAT section integrity: "
            f"examined={examined}, affected={affected}, findings={finding_count}, "
            f"archived_legacy={archived_legacy_count}. No data changed."
        )
        if finding_count:
            raise CommandError("Integrity findings detected; report is read-only.")

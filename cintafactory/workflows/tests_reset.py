# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for the CLI-only DAT validation reset."""

from copy import deepcopy
from io import StringIO
from unittest import mock
from uuid import uuid4

from django.core.management import call_command
from django.test import TestCase

from dat.models import (
    DAT, DATPart, DATPartEntry, DATPartPayload, DATReserveHistory,
    DATReserveHistoryAction, DATSectionAttachment, DATStatus,
)
from dat.sections import SECTION_STATUS_ENTRY_KEY
from diagrams.models import DrawIODiagram

from .definitions import WORKFLOW_DEFINITIONS
from .graph_config import publish_graph
from .graph_engine import WorkflowConflict, act_on_node, reconcile_graph
from .graph_targets import TargetFacts
from .models import WorkflowApprovalDecision, WorkflowInstance
from .services import ensure_workflow_instance, restart_dat
from .sync import sync_workflow_definitions
from .tests_graph import GraphFixture


class ResetDatStatusesTests(GraphFixture, TestCase):
    def create_dat(self, status, *, pin=True):
        dat = DAT.objects.create(
            title=f"DAT {status}", description="Keep this description",
            application=self.dat.application, owner=self.dat.owner, status=status,
        )
        if pin:
            instance = ensure_workflow_instance(dat)
            instance.current_state = status
            instance.save(update_fields=["current_state"])
        return dat

    def status_part(self, dat):
        return DATPart.objects.get(
            sub_section__section__dat=dat,
            sub_section__section__metadata__slug="validation",
            key=SECTION_STATUS_ENTRY_KEY,
        )

    def run_reset(self, *, apply=False):
        output = StringIO()
        call_command("reset_dat_statuses", apply=apply, stdout=output)
        return output.getvalue()

    def test_reset_all_states_and_legacy_pins_preserves_content_and_history(self):
        part = DATPart.objects.get(sub_section__section__dat=self.dat, key="nom_projet")
        part.update_value("Preserve project content")
        unrelated_part = DATPart.objects.create(
            sub_section=part.sub_section, key=SECTION_STATUS_ENTRY_KEY, label="Custom content",
        )
        unrelated_part.update_value([{"statut": "Custom value", "commentaire": "Keep content"}])
        section = self.dat.sections.get(metadata__slug="exploitation")
        attachment = DATSectionAttachment.objects.create(
            section=section, storage_path="attachments/example.txt",
            original_name="example.txt", display_name="Example", extension="txt", size=42,
        )
        diagram = DrawIODiagram.objects.create(
            dat=self.dat, owner=self.dat.owner, title="Architecture diagram",
            xml_file="diagrams/example.drawio", xml_size=123,
        )
        diagram.sections.add(section)
        self.prepare()
        old_instance = ensure_workflow_instance(self.dat)
        old_attempts = set(old_instance.node_attempts.values_list("pk", flat=True))
        old_decisions = list(WorkflowApprovalDecision.objects.filter(
            attempt__instance=old_instance,
        ).order_by("pk").values())
        old_snapshots = list(old_instance.content_snapshots.order_by("pk").values())
        self.assertEqual(len(old_decisions), 3)

        status_part = self.status_part(self.dat)
        rows = deepcopy(status_part.value)
        row = rows[0]
        row.update(
            statut="bloque", statut_responsable="valide", commentaire="Keep comment",
            reserve_message="Keep reserve history", reserve_by_id=str(self.dat.owner_id),
            reserve_by_display="Original reviewer", extra={"keep": [1, 2]},
        )
        rows[1].pop("section_slug")  # Old DATs can identify a status row by title only.
        rows[1]["statut"] = "valide"
        status_entry = status_part.update_value(rows)
        original_payload_id = status_entry.payload_id
        content = TargetFacts(self.dat).resolve({"dat": True})
        content_entries = list(DATPartEntry.objects.filter(
            part__sub_section__section__dat=self.dat,
        ).exclude(part=status_part).order_by("pk").values())
        participants = list(self.dat.participants.order_by("pk").values())
        editors = list(self.dat.section_participants.order_by("pk").values())
        attachment_data = DATSectionAttachment.objects.filter(pk=attachment.pk).values().get()
        diagram_data = DrawIODiagram.objects.filter(pk=diagram.pk).values().get()
        original_dat = DAT.objects.filter(pk=self.dat.pk).values().get()

        sync_workflow_definitions(WORKFLOW_DEFINITIONS)
        legacy = self.create_dat(DATStatus.EN_ATTENTE_DE_REVUE)
        legacy_instance = ensure_workflow_instance(legacy)
        self.assertNotEqual(legacy_instance.definition_version.specification.get("schema_version"), 2)
        active = publish_graph({**self.spec, "name": "New workflow version"})

        self.create_dat(DATStatus.NOUVELLE_DEMANDE)
        reserved = self.create_dat(DATStatus.RESERVE)
        reserved_instance = ensure_workflow_instance(reserved)
        reserved_instance.data = {"correction_node": "need", "refusal_links": {}}
        reserved_instance.save(update_fields=["data"])
        archived = self.create_dat(DATStatus.VALIDER)
        self.assertTrue(ensure_workflow_instance(archived).data["archived"])
        refused = self.create_dat(DATStatus.REFUSE, pin=False)
        self.assertFalse(WorkflowInstance.objects.filter(object_id=str(refused.pk)).exists())

        total = DAT.objects.count()
        with mock.patch("workflows.graph_artifacts.snapshot_files") as snapshot_files:
            output = self.run_reset(apply=True)
        snapshot_files.assert_not_called()
        self.assertIn(f"DATs={total}", output)
        self.assertIn("reserves=1", output)

        self.assertFalse(DAT.objects.exclude(status=DATStatus.NOUVELLE_DEMANDE).exists())
        for dat in DAT.objects.all():
            instance = ensure_workflow_instance(dat)
            self.assertEqual(instance.definition_version_id, active.pk)
            self.assertEqual(instance.current_state, DATStatus.NOUVELLE_DEMANDE)
            self.assertEqual(instance.data, {})
            attempts = instance.node_attempts.filter(is_current=True)
            self.assertEqual(attempts.count(), len(self.spec["nodes"]))
            self.assertFalse(attempts.exclude(status="waiting").exists())
            self.assertFalse(attempts.filter(decisions__isnull=False).exists())
            self.assertTrue(instance.transition_events.filter(event="workflow-restarted").exists())

        self.assertFalse(old_instance.node_attempts.filter(pk__in=old_attempts, is_current=True).exists())
        self.assertEqual(list(WorkflowApprovalDecision.objects.filter(
            attempt__instance=old_instance,
        ).order_by("pk").values()), old_decisions)
        self.assertEqual(list(old_instance.content_snapshots.order_by("pk").values()), old_snapshots)
        expected_rows = [{
            **item, "statut": "en_cours", "statut_responsable": "en_cours",
            "reserve_message": "", "reserve_by_id": None, "reserve_by_display": "",
        } for item in rows]
        self.assertEqual(self.status_part(self.dat).value, expected_rows)
        self.assertEqual(DATPartPayload.objects.get(pk=original_payload_id).data, rows)
        self.assertTrue(DATReserveHistory.objects.filter(
            dat=self.dat, action=DATReserveHistoryAction.CLEARED, reserve_message="Keep reserve history",
        ).exists())
        self.assertEqual(TargetFacts(self.dat).resolve({"dat": True}), content)
        self.assertEqual(list(DATPartEntry.objects.filter(
            part__sub_section__section__dat=self.dat,
        ).exclude(part=status_part).order_by("pk").values()), content_entries)
        self.assertEqual(list(self.dat.participants.order_by("pk").values()), participants)
        self.assertEqual(list(self.dat.section_participants.order_by("pk").values()), editors)
        self.assertEqual(DATSectionAttachment.objects.filter(pk=attachment.pk).values().get(), attachment_data)
        self.assertEqual(DrawIODiagram.objects.filter(pk=diagram.pk).values().get(), diagram_data)
        self.assertEqual(list(diagram.sections.values_list("pk", flat=True)), [section.pk])
        current_dat = DAT.objects.filter(pk=self.dat.pk).values().get()
        for field in original_dat.keys() - {"status", "updated_at"}:
            self.assertEqual(current_dat[field], original_dat[field], field)

        self.dat.refresh_from_db()
        self.assertEqual(reconcile_graph(self.dat)["need"].status, "ready")
        old_submission = next(decision for decision in old_decisions if decision["outcome"] == "submit")
        with self.assertRaises(WorkflowConflict):
            act_on_node(
                self.dat, "need", self.actors["porteur-demande"], outcome="submit",
                attempt_id=old_submission["attempt_id"], request_id=uuid4(),
            )
        self.act("need", "porteur-demande", "submit")
        self.dat.refresh_from_db()
        self.assertEqual(self.dat.status, DATStatus.EN_COURS)

    def test_preview_is_read_only_and_repeated_resets_start_fresh(self):
        self.prepare()
        instance = ensure_workflow_instance(self.dat)
        status_part = self.status_part(self.dat)
        rows = deepcopy(status_part.value)
        rows[0]["statut"] = "valide"
        status_part.update_value(rows)
        before = list(instance.node_attempts.order_by("pk").values())
        history_before = list(instance.transition_events.order_by("pk").values())
        payload_count = DATPartPayload.objects.count()

        output = self.run_reset()
        self.assertIn("dry-run", output)
        instance.refresh_from_db()
        self.assertEqual(instance.current_state, DATStatus.EN_COURS)
        self.assertEqual(list(instance.node_attempts.order_by("pk").values()), before)
        self.assertEqual(list(instance.transition_events.order_by("pk").values()), history_before)
        self.assertEqual(self.status_part(self.dat).value, rows)
        self.assertEqual(DATPartPayload.objects.count(), payload_count)

        self.run_reset(apply=True)
        first_attempts = set(instance.node_attempts.filter(is_current=True).values_list("pk", flat=True))
        reset_payload_count = DATPartPayload.objects.count()
        self.run_reset(apply=True)
        instance.refresh_from_db()
        self.assertEqual(instance.current_state, DATStatus.NOUVELLE_DEMANDE)
        self.assertFalse(instance.node_attempts.filter(pk__in=first_attempts, is_current=True).exists())
        self.assertEqual(instance.node_attempts.filter(is_current=True).count(), len(self.spec["nodes"]))
        self.assertEqual(WorkflowApprovalDecision.objects.filter(attempt__instance=instance).count(), 3)
        self.assertEqual(instance.transition_events.filter(event="workflow-restarted").count(), 2)
        self.assertEqual(DATPartPayload.objects.count(), reset_payload_count)

    def test_error_rolls_back_reset_for_every_dat(self):
        self.prepare()
        self.create_dat(DATStatus.REFUSE)
        rows = deepcopy(self.status_part(self.dat).value)
        rows[0]["statut"] = "valide"
        self.status_part(self.dat).update_value(rows)
        dats_before = list(DAT.objects.order_by("pk").values())
        instances_before = list(WorkflowInstance.objects.order_by("pk").values())

        with mock.patch("dat.management.commands.reset_dat_statuses.restart_dat") as restart:
            def fail_on_second(*args, **kwargs):
                if restart.call_count == 2:
                    raise RuntimeError("Simulated reset failure")
                return restart_dat(*args, **kwargs)

            restart.side_effect = fail_on_second
            with self.assertRaisesRegex(RuntimeError, "Simulated reset failure"):
                self.run_reset(apply=True)

        self.assertEqual(restart.call_count, 2)
        self.assertEqual(list(DAT.objects.order_by("pk").values()), dats_before)
        self.assertEqual(list(WorkflowInstance.objects.order_by("pk").values()), instances_before)
        self.assertEqual(self.status_part(self.dat).value, rows)

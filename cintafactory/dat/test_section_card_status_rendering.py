from types import SimpleNamespace
from unittest import mock

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from dat.views import section_is_locked, section_lock_message


class SectionCardStatusRenderingTests(SimpleTestCase):
    def render_card(self, *, status_locked, section_slug="architecture"):
        metadata = SimpleNamespace(slug=section_slug, title="Architecture", description="")
        section = SimpleNamespace(metadata=metadata)
        status = SimpleNamespace(
            value="en_cours",
            label="En cours",
            commentaire="",
            reserve_message="",
            reserve_by_display="",
            responsable_value="en_cours",
        )
        container = SimpleNamespace(
            section=section,
            has_status=True,
            status=status,
            status_locked=status_locked,
            status_lock_message="Cette ancienne version du workflow est archivée ; ce DAT est en lecture seule.",
            status_values={"blocked": "bloque", "validated": "valide", "default": "en_cours"},
            status_choices={},
            can_update_status=False,
            section_responsibles=[],
            attachments_enabled=False,
            attachments=[],
            attachments_can_upload=False,
            parts=[],
        )
        return render_to_string(
            "dat/partials/dat_section_card.html",
            {
                "container": container,
                "dat": SimpleNamespace(pk="test-dat"),
                "wrap": False,
                "subsection_cards": True,
                "attachments_show_upload": False,
            },
        )

    def test_locked_existing_and_future_sections_show_lock_without_validation_claim(self):
        for section_slug in ("architecture", "future-section"):
            with self.subTest(section_slug=section_slug):
                html = self.render_card(status_locked=True, section_slug=section_slug)

                self.assertNotIn('class="dat-section-status-chip ', html)
                self.assertIn("Verrouillée", html)
                self.assertNotIn("Section validée", html)
                self.assertIn("ancienne version du workflow est archivée", html)

    def test_unlocked_section_has_no_status_chip_or_stale_label(self):
        html = self.render_card(status_locked=False)

        self.assertNotIn('class="dat-section-status-chip ', html)
        self.assertNotIn("En cours", html)


class SectionLockMessageTests(SimpleTestCase):
    def test_legacy_in_progress_workflow_is_explained_as_archived(self):
        instance = SimpleNamespace(
            current_state="en_cours",
            data={},
            definition_version=SimpleNamespace(specification={"schema_version": 1}),
        )
        with (
            mock.patch("dat.views.ensure_workflow_instance", return_value=instance),
            mock.patch("workflows.graph_engine.is_graph", return_value=False),
        ):
            message = section_lock_message(SimpleNamespace())

        self.assertIn("ancienne version du workflow est archivée", message)

    def test_graph_terminal_reason_uses_approved_or_rejected_capability(self):
        instance = SimpleNamespace(
            current_state="valider",
            data={},
            definition_version=SimpleNamespace(specification={"schema_version": 2}),
        )
        cases = (
            (("terminal", "approved"), "Le DAT est validé"),
            (("terminal", "rejected"), "Le DAT est refusé"),
        )
        for capabilities, expected in cases:
            with self.subTest(capabilities=capabilities):
                with (
                    mock.patch("dat.views.ensure_workflow_instance", return_value=instance),
                    mock.patch("workflows.graph_engine.is_graph", return_value=True),
                    mock.patch(
                        "dat.views.workflow_state_metadata",
                        return_value={"capabilities": capabilities},
                    ),
                ):
                    self.assertIn(expected, section_lock_message(SimpleNamespace()))

    def test_archived_graph_without_terminal_state_is_locked(self):
        instance = SimpleNamespace(
            current_state="en_cours",
            data={"archived": True},
            definition_version=SimpleNamespace(specification={"schema_version": 2}),
        )
        with (
            mock.patch("dat.views.ensure_workflow_instance", return_value=instance),
            mock.patch("workflows.graph_engine.is_graph", return_value=True),
            mock.patch("dat.views.workflow_state_metadata", return_value={"capabilities": ()}),
            mock.patch("dat.views.workflow_has_capability", return_value=False),
        ):
            self.assertIn("archivé", section_lock_message(SimpleNamespace()))
            self.assertTrue(section_is_locked(None, dat=SimpleNamespace()))

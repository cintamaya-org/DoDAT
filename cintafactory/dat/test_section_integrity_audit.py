from django.test import SimpleTestCase

from dat.management.commands.audit_dat_section_integrity import audit_section_status_rows


class SectionStatusIntegrityAuditTests(SimpleTestCase):
    expected_sections = {
        "architecture": "Architecture",
        "cybersecurite": "Cybersécurité",
    }
    allowed_statuses = {"en_cours", "bloque", "valide"}

    def test_canonical_status_rows_have_no_findings(self):
        rows = [
            {
                "section_slug": "architecture",
                "section": "Architecture",
                "statut": "valide",
                "statut_responsable": "valide",
            },
            {
                "section_slug": "cybersecurite",
                "section": "Cybersécurité",
                "statut": "bloque",
                "statut_responsable": "en_cours",
            },
        ]

        self.assertEqual(
            audit_section_status_rows(rows, self.expected_sections, self.allowed_statuses),
            [],
        )

    def test_reports_duplicate_missing_stale_and_invalid_rows(self):
        rows = [
            {
                "section_slug": "architecture",
                "section": "Old architecture title",
                "statut": "unknown",
                "statut_responsable": None,
            },
            {
                "section_slug": "architecture",
                "section": "Architecture",
                "statut": "en_cours",
                "statut_responsable": "valide",
            },
            {"section_slug": "removed-section", "statut": "valide"},
            "malformed row",
        ]

        codes = {
            code
            for code, _detail in audit_section_status_rows(
                rows,
                self.expected_sections,
                self.allowed_statuses,
            )
        }

        self.assertTrue(
            {
                "section_status_title_stale",
                "section_status_value_invalid",
                "section_status_row_duplicate",
                "section_status_row_stale",
                "section_status_row_invalid",
                "section_status_row_missing",
                "responsible_validation_without_section_validation",
            }.issubset(codes)
        )

    def test_recognizes_title_only_legacy_rows_but_reports_missing_slug(self):
        rows = [
            {
                "section": "Architecture",
                "statut": "en_cours",
                "statut_responsable": "en_cours",
            },
            {
                "section_slug": "cybersecurite",
                "section": "Cybersécurité",
                "statut": "valide",
                "statut_responsable": "valide",
            },
        ]

        findings = audit_section_status_rows(rows, self.expected_sections, self.allowed_statuses)

        self.assertEqual([code for code, _detail in findings], ["section_status_slug_missing"])

    def test_reports_non_list_payload(self):
        findings = audit_section_status_rows({}, self.expected_sections, self.allowed_statuses)

        self.assertEqual(findings[0][0], "section_status_payload_invalid")

    def test_reports_inconsistent_reserve_owner_metadata(self):
        rows = [
            {
                "section_slug": "architecture",
                "section": "Architecture",
                "statut": "en_cours",
                "statut_responsable": "en_cours",
                "reserve_message": "Corriger le dossier.",
            },
            {
                "section_slug": "cybersecurite",
                "section": "Cybersécurité",
                "statut": "en_cours",
                "statut_responsable": "en_cours",
                "reserve_by_id": "42",
                "reserve_by_display": "Alice",
            },
        ]

        codes = {
            code
            for code, _detail in audit_section_status_rows(
                rows,
                self.expected_sections,
                self.allowed_statuses,
            )
        }

        self.assertIn("section_reserve_owner_missing", codes)
        self.assertIn("section_reserve_owner_stale", codes)

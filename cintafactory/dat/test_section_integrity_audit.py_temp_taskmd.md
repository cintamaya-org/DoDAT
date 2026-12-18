# DAT section integrity audit tests

`SectionStatusIntegrityAuditTests.test_canonical_status_rows_have_no_findings` verifies canonical rows pass integrity checks.

`test_reports_duplicate_missing_stale_and_invalid_rows` verifies the audit identifies duplicate slugs, missing expected sections, stale references and titles, invalid status values, inconsistent responsible validation, and non-object rows.

`test_recognizes_title_only_legacy_rows_but_reports_missing_slug` verifies legacy title matching remains diagnosable without misclassifying a known row as missing.

`test_reports_non_list_payload` verifies malformed top-level payloads are reported.

`test_reports_inconsistent_reserve_owner_metadata` verifies reserve messages have owner details and owner details do not remain after reserve messages are cleared.

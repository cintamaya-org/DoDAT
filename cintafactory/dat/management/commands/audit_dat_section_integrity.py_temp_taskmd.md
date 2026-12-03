# DAT section integrity command notes

`audit_section_status_rows(raw_rows, expected_sections, allowed_statuses)` checks saved rows against expected section slugs, current titles, accepted status values, the invariant that responsible validation requires section validation, and reserve-message ownership consistency. It returns `(finding_code, detail)` pairs and never changes inputs or database records.

`_status_choice_values(part)` reads configured status choices from the `suivi_sections` part. It uses the canonical DAT section values when no configured choices exist.

`Command.handle()` reads DAT workflow pins, DAT status projections, section metadata, and the newest `suivi_sections` payload in batches. It reports missing workflow instances, open legacy or stale workflow pins, projection mismatches, missing or duplicate status parts, and malformed, stale, duplicate, missing, or invalid status rows. It exits with a management-command error when findings exist. It does not create workflow instances or rewrite section status data.

# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from cintafactory.audit_display import change_views, has_details, normalise_value, raw_json, scalar_text, value_lines

from .models import DATHistoryAction


FIELD_LABELS = {
    "title": "Titre",
    "description": "Description",
    "reference": "Référence",
}


def _location_label(value):
    if isinstance(value, dict):
        return value.get("title") or value.get("slug") or ""
    return value if isinstance(value, str) else ""


def _transition(action, details):
    if action == DATHistoryAction.OWNER_CHANGED:
        keys = ("from_username", "to_username", "from_id", "to_id")
        if not any(key in details for key in keys):
            return None
        before = details.get("from_username") or details.get("from_id")
        after = details.get("to_username") or details.get("to_id")
    elif action in {DATHistoryAction.STATUS_CHANGED, DATHistoryAction.RESPONSIBLE_VALIDATION}:
        if "from" not in details and "to" not in details:
            return None
        before, after = details.get("from"), details.get("to")
    else:
        return None

    if isinstance(before, (dict, list)) or isinstance(after, (dict, list)):
        return None
    return {"before": scalar_text(before), "after": scalar_text(after)}


def history_display(entry):
    """Prepare a readable audit entry while retaining its stored JSON."""
    if entry.details is None:
        return None

    details = normalise_value(entry.details, structured_only=True)
    fields = details if isinstance(details, dict) else {}
    section = _location_label(fields.get("section"))
    sub_section = _location_label(fields.get("sub_section"))
    changes = change_views(fields, structured_only=True, field_labels=FIELD_LABELS)
    transition = None if changes else _transition(entry.action, fields)
    lines = []
    if not changes and not transition:
        fallback = details
        if isinstance(details, dict):
            displayed_keys = set()
            if section:
                displayed_keys.add("section")
            if sub_section:
                displayed_keys.add("sub_section")
            fallback = {key: value for key, value in details.items() if key not in displayed_keys}
        if has_details(fallback):
            lines = value_lines(fallback)

    return {
        "section": section,
        "sub_section": sub_section,
        "changes": changes,
        "transition": transition,
        "lines": lines,
        "raw_json": raw_json(entry.details, include_empty=True),
    }

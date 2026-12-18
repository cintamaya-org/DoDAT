# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import json
import re


_MISSING_VALUE = object()
_MAX_DETAIL_DEPTH = 10


def _parse_json(value, *, structured_only=False):
    """Parse a serialized JSON value while preserving ordinary text."""
    if not isinstance(value, str) or not value.strip():
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, RecursionError):
        return value
    if structured_only and not isinstance(parsed, (dict, list)):
        return value
    return parsed


def normalise_value(value, depth: int = 0, *, structured_only=False):
    if depth > _MAX_DETAIL_DEPTH:
        return value
    if isinstance(value, str):
        parsed = _parse_json(value, structured_only=structured_only)
        if isinstance(parsed, str):
            return parsed
        return normalise_value(parsed, depth + 1, structured_only=structured_only)
    if isinstance(value, dict):
        return {
            key: normalise_value(child, depth + 1, structured_only=structured_only)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [
            normalise_value(child, depth + 1, structured_only=structured_only)
            for child in value
        ]
    return value


def field_label(value) -> str:
    label = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value))
    words = re.split(r"[_\-\s]+", label.strip())
    acronyms = {"api", "dat", "id", "url"}
    return " ".join(
        word.upper() if word.casefold() in acronyms else word.capitalize()
        for word in words
        if word
    )


def scalar_text(value) -> str:
    if value is _MISSING_VALUE or value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    return str(value)


def _value_summary(value) -> str:
    if value is _MISSING_VALUE or value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, dict):
        count = len(value)
        return f"{count} champ" if count == 1 else f"{count} champs"
    if isinstance(value, list):
        count = len(value)
        return f"{count} élément" if count == 1 else f"{count} éléments"
    return str(value)


def value_lines(value) -> list[dict[str, object]]:
    """Flatten nested JSON into labeled lines for display."""
    lines: list[dict[str, object]] = []

    def add(label, scalar, depth, *, group=False):
        lines.append({
            "label": label,
            "value": scalar,
            "depth": min(depth, _MAX_DETAIL_DEPTH),
            "is_group": group,
        })

    def visit(current, label, depth):
        if depth > _MAX_DETAIL_DEPTH:
            add(label or "Détail", "Contenu imbriqué : consulter le JSON brut.", depth)
            return
        if isinstance(current, dict):
            if not current:
                add(label or "Détail", "Aucun champ.", depth)
                return
            if label:
                add(label, "", depth, group=True)
            for key, child in current.items():
                child_label = field_label(key)
                if isinstance(child, (dict, list)):
                    visit(child, child_label, depth + 1)
                else:
                    add(child_label, scalar_text(child), depth + 1)
            return
        if isinstance(current, list):
            if not current:
                add(label or "Détail", "Aucun élément.", depth)
                return
            if label:
                add(label, "", depth, group=True)
            for index, child in enumerate(current, start=1):
                visit(child, f"Élément {index}", depth + 1)
            return
        add(label or "Valeur", scalar_text(current), depth)

    visit(value, "", 0)
    return lines


def _identity_token(value):
    if value is None or value == "":
        return None
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return None


def _array_identity_key(before: list, after: list) -> str | None:
    if (
        not before
        or not after
        or not all(isinstance(row, dict) for row in before)
        or not all(isinstance(row, dict) for row in after)
    ):
        return None
    shared_keys = set(before[0]).intersection(after[0])
    for row in before:
        shared_keys.intersection_update(row)
    for row in after:
        shared_keys.intersection_update(row)
    candidates = [key for key in ("id", "key") if key in shared_keys]
    candidates.extend(
        sorted(
            key
            for key in shared_keys
            if key.endswith("_id") and key not in {"id", "key"}
        )
    )
    for key in candidates:
        before_tokens = [_identity_token(row.get(key)) for row in before]
        after_tokens = [_identity_token(row.get(key)) for row in after]
        if (
            all(token is not None for token in before_tokens)
            and all(token is not None for token in after_tokens)
            and len(before_tokens) == len(set(before_tokens))
            and len(after_tokens) == len(set(after_tokens))
        ):
            return key
    return None


def _diff_path(path: str, label: str) -> str:
    return f"{path} · {label}" if path else label


def _diff_leaf(path: str, kind: str, before, after) -> dict[str, str]:
    return {
        "path": path or "Valeur",
        "kind": kind,
        "before": _value_summary(before),
        "after": _value_summary(after),
    }


def _added_or_removed_leaf(value, path: str, kind: str) -> dict[str, str]:
    before = value if kind == "removed" else _MISSING_VALUE
    after = _MISSING_VALUE if kind == "removed" else value
    return _diff_leaf(path, kind, before, after)


def _added_or_removed(
    value,
    path: str,
    kind: str,
    depth: int = 0,
) -> list[dict[str, str]]:
    if depth > _MAX_DETAIL_DEPTH:
        return [_added_or_removed_leaf(value, path, kind)]
    if isinstance(value, dict):
        if not value:
            return [_added_or_removed_leaf(value, path, kind)]
        result = []
        for key, child in value.items():
            result.extend(_added_or_removed(
                child,
                _diff_path(path, field_label(key)),
                kind,
                depth + 1,
            ))
        return result
    if isinstance(value, list):
        if not value:
            return [_added_or_removed_leaf(value, path, kind)]
        result = []
        for index, child in enumerate(value, start=1):
            result.extend(_added_or_removed(
                child,
                _diff_path(path, f"Élément {index}"),
                kind,
                depth + 1,
            ))
        return result
    before = value if kind == "removed" else _MISSING_VALUE
    after = _MISSING_VALUE if kind == "removed" else value
    return [_diff_leaf(path, kind, before, after)]


def _added_or_removed_row(row, path: str, kind: str, depth: int) -> list[dict[str, str]]:
    differences = _added_or_removed(row, path, kind, depth)
    if len(differences) > 1:
        action = "Ajouté" if kind == "added" else "Supprimé"
        for difference in differences:
            difference["row_title"] = f"{path} · {action}"
            difference["row_field"] = difference["path"].removeprefix(f"{path} · ")
    return differences


def _value_differences(
    before,
    after,
    path: str = "",
    depth: int = 0,
) -> list[dict[str, str]]:
    if (
        (depth > _MAX_DETAIL_DEPTH or not isinstance(before, (dict, list)))
        and type(before) is type(after)
        and before == after
    ):
        return []
    if depth > _MAX_DETAIL_DEPTH:
        return [_diff_leaf(path, "changed", before, after)]
    if before is _MISSING_VALUE:
        return _added_or_removed(after, path, "added", depth)
    if after is _MISSING_VALUE:
        return _added_or_removed(before, path, "removed", depth)
    if isinstance(before, dict) and isinstance(after, dict):
        result = []
        for key in dict.fromkeys((*before.keys(), *after.keys())):
            child_path = _diff_path(path, field_label(key))
            result.extend(_value_differences(
                before.get(key, _MISSING_VALUE),
                after.get(key, _MISSING_VALUE),
                child_path,
                depth + 1,
            ))
        return result
    if isinstance(before, list) and isinstance(after, list):
        identity_key = _array_identity_key(before, after)
        if identity_key:
            before_by_id = {
                _identity_token(row[identity_key]): row
                for row in before
            }
            after_by_id = {
                _identity_token(row[identity_key]): row
                for row in after
            }
            result = []
            for row in after:
                token = _identity_token(row[identity_key])
                identity_label = (
                    f"{field_label(identity_key)} {row[identity_key]}"
                )
                row_path = _diff_path(path, identity_label)
                old_row = before_by_id.get(token, _MISSING_VALUE)
                if old_row is _MISSING_VALUE:
                    result.extend(
                        _added_or_removed_row(row, row_path, "added", depth + 1)
                    )
                else:
                    result.extend(
                        _value_differences(old_row, row, row_path, depth + 1)
                    )
            for row in before:
                token = _identity_token(row[identity_key])
                if token not in after_by_id:
                    identity_label = (
                        f"{field_label(identity_key)} {row[identity_key]}"
                    )
                    result.extend(_added_or_removed_row(
                        row,
                        _diff_path(path, identity_label),
                        "removed",
                        depth + 1,
                    ))
            return result
        result = []
        for index in range(max(len(before), len(after))):
            row_path = _diff_path(path, f"Élément {index + 1}")
            old_value = before[index] if index < len(before) else _MISSING_VALUE
            new_value = after[index] if index < len(after) else _MISSING_VALUE
            if old_value is _MISSING_VALUE:
                result.extend(_added_or_removed_row(new_value, row_path, "added", depth + 1))
            elif new_value is _MISSING_VALUE:
                result.extend(_added_or_removed_row(old_value, row_path, "removed", depth + 1))
            else:
                result.extend(_value_differences(old_value, new_value, row_path, depth + 1))
        return result
    return [_diff_leaf(path, "changed", before, after)]


def change_views(details, *, structured_only=False, field_labels=None) -> list[dict[str, object]]:
    details = normalise_value(
        _parse_json(details, structured_only=structured_only),
        structured_only=structured_only,
    )
    changes = details.get("changes") if isinstance(details, dict) else None
    if not isinstance(changes, dict):
        return []
    result = []
    for key, change in changes.items():
        if not isinstance(change, dict) or (
            structured_only and "from" not in change and "to" not in change
        ):
            change = {"to": change}
        before = normalise_value(
            _parse_json(change.get("from", _MISSING_VALUE), structured_only=structured_only),
            structured_only=structured_only,
        )
        after = normalise_value(
            _parse_json(change.get("to", _MISSING_VALUE), structured_only=structured_only),
            structured_only=structured_only,
        )
        result.append({
            "label": str(change.get("label") or (field_labels or {}).get(key) or field_label(key)),
            "part": str(change.get("part") or ""),
            "before_lines": value_lines(before),
            "after_lines": value_lines(after),
            "differences": _value_differences(before, after),
        })
    return result


def detail_lines(details) -> list[dict[str, object]]:
    return value_lines(
        normalise_value(_parse_json(details))
    )


def has_details(details) -> bool:
    return not (details is None or details == "" or details == {} or details == [])


def raw_json(details, *, include_empty=False) -> str:
    if not include_empty and not has_details(details):
        return ""
    try:
        return json.dumps(details, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError, RecursionError):
        return str(details)

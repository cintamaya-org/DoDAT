# SPDX-License-Identifier: AGPL-3.0-only

"""Apply DoAI drafts through DoDat's existing permissions, forms and workflow."""

import json
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, JsonResponse, QueryDict
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from dat.forms import DATSubSectionForm
from dat.models import DAT, DATHistory, DATPartEntry, DATPartEntryType, DATSubSection
from dat.permissions import filter_dat_queryset_for_user
from diagrams.references import diagram_reference_keys, iter_diagram_references
from workflows.exceptions import WorkflowTransitionUnavailable
from workflows.graph_engine import content_mutation
from workflows.graph_targets import digest

from . import doai


class ProposalError(Exception):
    def __init__(self, code, status):
        self.code = code
        self.status = status


def latest_entries():
    return DATPartEntry.objects.select_related("payload").order_by("-updated_at", "-id")[:1]


def _saved_value(part):
    entries = getattr(part, "doai_latest_entries", None)
    if entries is None:
        return part.value
    return entries[0].resolved_value if entries else None


def field_descriptor(part):
    config = part.config if isinstance(part.config, dict) else {}
    if config.get("locked_when"):
        return None
    value = _saved_value(part)
    descriptor = {"type": part.data_type, "required": part.required}
    if choices := config.get("choices"):
        descriptor.update(choices=choices, multiple=bool(config.get("multiple")))
    if part.data_type == DATPartEntryType.REPEATER:
        columns = config.get("columns") or []
        tool_key, reference_key, drawio = diagram_reference_keys(config)
        if not isinstance(columns, list) or not columns or drawio or any(
            not isinstance(column, dict) or column.get("key") in {tool_key, reference_key}
            or column.get("render") == "drawio_actions"
            for column in columns
        ):
            return None
        keys = {column["key"] for column in columns if column.get("key")}
        if value is not None and (not isinstance(value, list) or any(
            not isinstance(row, dict) or row.keys() - keys for row in value
        )):
            return None
        descriptor["columns"] = [
            {key: column[key] for key in ("key", "label", "type", "choices", "required") if key in column}
            for column in columns if column.get("key")
        ]
        descriptor.update({key: config[key] for key in (
            "min_rows", "max_rows", "allow_row_addition", "allow_row_removal",
        ) if key in config})
    descriptor["current"] = value
    descriptor["version"] = digest([part.data_type, part.required, config, value])
    return descriptor


def _check_dat(request, dat_id=None):
    if not request.user.is_authenticated:
        raise ProposalError("login_required", 401)
    if dat_id is None:
        dat = doai._dat_from_request(request)
    else:
        dat = get_object_or_404(filter_dat_queryset_for_user(DAT.objects.all(), request.user), pk=dat_id)
    if dat is None:
        raise Http404
    if dat.secure_export_requires_dual_admin_approval:
        raise ProposalError("protected_dat", 403)
    return dat


def lock_dat(dat_id):
    get_object_or_404(DAT.objects.select_for_update().only("id"), pk=dat_id)


def _upstream(request, dat, proposal_id=None, *, method="GET", payload=None):
    path = "/api/proposals/" if proposal_id is None else f"/api/proposals/{proposal_id}/"
    response = doai._forward(request, path, scope=str(dat.pk), method=method, payload=payload, timeout=5)
    if response.status_code == 404:
        raise ProposalError("proposal_not_found", 404)
    if response.status_code == 409:
        raise ProposalError("proposal_changed", 409)
    if response.status_code == 400:
        raise ProposalError("invalid_proposal", 400)
    if response.status_code == 204:
        return None
    if response.status_code != 200:
        raise ProposalError("assistant_unavailable", 503)
    return json.loads(response.content)


def _subsections(dat, ids):
    return DATSubSection.objects.filter(section__dat=dat, pk__in=ids).select_related(
        "section__metadata", "section__dat",
    ).prefetch_related(Prefetch("parts__entries", queryset=latest_entries(), to_attr="doai_latest_entries"))


def _editable(dat, subsection, user):
    from dat.views import section_is_locked

    return not section_is_locked(None, dat=dat) and subsection.can_user_edit(user)


def _draft_fields(subsection, draft):
    parts = {str(part.pk): part for part in subsection.parts.all()}
    fields = []
    for field in draft["fields"]:
        part = parts.get(field["id"])
        descriptor = field_descriptor(part) if part is not None else None
        fields.append((field, part, descriptor))
    return fields


def _is_stale(fields):
    return any(descriptor is None or descriptor["version"] != field["version"] for field, _, descriptor in fields)


def _form_value(part, value):
    return json.dumps(value, ensure_ascii=False) if part.data_type in {
        DATPartEntryType.JSON, DATPartEntryType.REPEATER,
    } and value is not None else value


def _approval_data(fields):
    data = QueryDict(mutable=True)
    for field, part, _ in fields:
        name, value = part.form_field_name(), field["value"]
        if (part.config or {}).get("multiple"):
            if not isinstance(value, list):
                raise ProposalError("invalid_proposal", 400)
            data.setlist(name, [str(item) for item in value])
        elif value is not None:
            data[name] = str(_form_value(part, value))
    return data


def _valid_repeater(value, descriptor):
    if not isinstance(value, list):
        return False
    current_count = len(descriptor["current"] or [])
    if (len(value) < (descriptor.get("min_rows") or 0)
            or (descriptor.get("max_rows") is not None and len(value) > descriptor["max_rows"])
            or (len(value) > current_count and not descriptor.get("allow_row_addition", True))
            or (len(value) < current_count and not descriptor.get("allow_row_removal", True))):
        return False
    columns = {column["key"]: column for column in descriptor["columns"]}
    for row in value:
        if not isinstance(row, dict) or row.keys() - columns.keys():
            return False
        for key, column in columns.items():
            item = row.get(key)
            if item in (None, ""):
                if column.get("required"):
                    return False
                continue
            if not isinstance(item, (str, int, float, bool)):
                return False
            choices = column.get("choices")
            if choices and str(item) not in {str(choice["value"]) for choice in choices}:
                return False
    return True


def _validated_fields(form, fields):
    updated = []
    for field, part, descriptor in fields:
        cleaned = form.cleaned_data[part.form_field_name()]
        value = part.prepare_value(cleaned)
        if part.data_type == DATPartEntryType.REPEATER:
            rows = [] if cleaned is None else cleaned
            if not _valid_repeater(rows, descriptor):
                raise ValidationError("Les lignes de la proposition ne correspondent pas au format du tableau.")
            for column in (part.config or {}).get("columns", []):
                if column.get("render") == "link" or column.get("type") == "url":
                    for row in rows:
                        link = row.get(column["key"])
                        if link:
                            URLValidator(schemes=["http", "https"])(link)
        if any(iter_diagram_references(part.config, value)):
            raise ValidationError("Les diagrammes sont modifiables depuis l’éditeur du DAT.")
        try:
            encoded = json.dumps(value, allow_nan=False, ensure_ascii=False)
            if "\\u0000" in encoded:
                raise ValueError
            encoded.encode()
        except ValueError as exc:
            raise ValidationError("La proposition contient une valeur non valide.") from exc
        updated.append({**field, "value": value})
    return updated


@require_GET
def proposals(request):
    from dat.views import section_is_locked

    try:
        dat = _check_dat(request)
        drafts = _upstream(request, dat)
    except ProposalError as exc:
        return doai._error(exc.code, exc.status)
    applied = {str(key) for key in dat.history_entries.filter(pk__in=[draft["id"] for draft in drafts])
               .values_list("pk", flat=True)}
    subsections = {str(item.pk): item for item in _subsections(dat, {draft["subsection_id"] for draft in drafts})}
    locked = bool(subsections) and section_is_locked(None, dat=dat)
    editable = {key for key, subsection in subsections.items() if subsection.can_user_edit(request.user)}
    results = []
    for draft in drafts:
        if draft["subsection_id"] not in editable or draft["id"] in applied:
            continue
        subsection = subsections[draft["subsection_id"]]
        fields = _draft_fields(subsection, draft)
        stale = _is_stale(fields)
        section = subsection.section
        query = urlencode({"section": section.slug})
        results.append({
            "id": draft["id"],
            "subsection_id": str(subsection.pk),
            "revision": draft["revision"],
            "title": subsection.title,
            "section": section.title,
            "url": f"{reverse('dat:my_detail', args=[dat.pk])}?{query}#sub-section-{subsection.slug}",
            "edit_url": f"{reverse('dat:sub_section_edit', args=[dat.pk, section.slug, subsection.slug])}?"
                        + urlencode({"proposal": draft["id"]}),
            "stale": stale,
            "locked": locked,
            "fields": [{"label": part.label, "value": field["value"],
                        "columns": descriptor.get("columns", [])}
                       for field, part, descriptor in fields if descriptor is not None],
        })
    return doai._private(JsonResponse({"csrf_token": get_token(request), "proposals": results}))


def editor_state(request, subsection, proposal_id):
    dat = _check_dat(request, subsection.section.dat_id)
    if not _editable(dat, subsection, request.user):
        raise ProposalError("proposal_not_found", 404)
    draft = _upstream(request, dat, proposal_id)
    if draft["subsection_id"] != str(subsection.pk) or dat.history_entries.filter(pk=proposal_id).exists():
        raise ProposalError("proposal_not_found", 404)
    fields = _draft_fields(subsection, draft)
    if _is_stale(fields):
        raise ProposalError("proposal_changed", 409)
    return draft, fields


def edit_proposal(request, subsection, proposal_id, form):
    with transaction.atomic():
        lock_dat(subsection.section.dat_id)
        fresh = _subsections(_check_dat(request, subsection.section.dat_id), [subsection.pk]).first()
        if fresh is None:
            raise ProposalError("proposal_not_found", 404)
        draft, fields = editor_state(request, fresh, proposal_id)
        if request.POST.get("proposal_revision") != str(draft["revision"]):
            raise ProposalError("proposal_changed", 409)
        values = _validated_fields(form, fields)
        _upstream(request, fresh.section.dat, proposal_id, method="PATCH",
                  payload={"revision": draft["revision"], "fields": values})


def _remove_approved(request, dat, proposal_id):
    try:
        _upstream(request, dat, proposal_id, method="DELETE")
    except ProposalError:
        # The committed history entry makes the approval idempotent.
        doai.logger.warning("DoAI could not remove an approved proposal")


@require_POST
def approve(request, proposal_id):
    from dat.views import record_subsection_changes

    try:
        dat = _check_dat(request)
        with content_mutation(dat.pk), transaction.atomic():
            lock_dat(dat.pk)
            dat = _check_dat(request)
            if not dat.history_entries.filter(pk=proposal_id, performed_by=request.user).exists():
                draft = _upstream(request, dat, proposal_id)
                subsection = _subsections(dat, [draft["subsection_id"]]).first()
                if subsection is None or not _editable(dat, subsection, request.user):
                    raise ProposalError("proposal_not_found", 404)
                fields = _draft_fields(subsection, draft)
                if _is_stale(fields) or request.POST.get("revision") != str(draft["revision"]):
                    raise ProposalError("proposal_changed", 409)
                form = DATSubSectionForm(subsection, data=_approval_data(fields), user=request.user,
                                         proposed_values={field["id"]: field["value"] for field, _, _ in fields})
                if not form.is_valid():
                    raise ProposalError("invalid_proposal", 400)
                _validated_fields(form, fields)
                record_subsection_changes(subsection, request.user, form.save(), history_id=proposal_id)
            transaction.on_commit(lambda: _remove_approved(request, dat, proposal_id))
    except ProposalError as exc:
        return doai._error(exc.code, exc.status)
    except WorkflowTransitionUnavailable:
        return doai._error("proposal_changed", 409)
    except (ValidationError, ValueError):
        return doai._error("invalid_proposal", 400)
    return doai._private(JsonResponse({"success": True}))


@require_POST
def discard(request, proposal_id):
    try:
        with transaction.atomic():
            dat = _check_dat(request)
            lock_dat(dat.pk)
            dat = _check_dat(request)
            try:
                draft = _upstream(request, dat, proposal_id)
            except ProposalError as exc:
                if exc.status != 404:
                    raise
                return doai._private(JsonResponse({"success": True}))
            if request.POST.get("revision") != str(draft["revision"]):
                raise ProposalError("proposal_changed", 409)
            _upstream(request, dat, proposal_id, method="DELETE")
    except ProposalError as exc:
        return doai._error(exc.code, exc.status)
    return doai._private(JsonResponse({"success": True}))

# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

import json
import logging
import re
import uuid
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from django.conf import settings
from django.apps import apps as django_apps
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import TruncMonth
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.text import slugify
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import DetailView, ListView, TemplateView, FormView
from django.views.decorators.http import require_POST, require_safe

from material import Fieldset, Layout, Row
from material.frontend.registry import modules as module_registry
from material.frontend.views import CreateModelView, DetailModelView, ListModelView, ModelViewSet, UpdateModelView

from diagrams.access import get_dat_diagram
from diagrams.likec4_scope import refresh_revision, scope_headers
from diagrams.models import DrawIODiagram, LikeC4Diagram
from diagrams.references import iter_diagram_references
from diagrams.validation import sanitize_diagram_title
from cintafactory.french_messages import FrenchCreateMessageMixin, FrenchDeleteView, FrenchUpdateMessageMixin
from cintafactory.url_safety import is_http_url
from cintafactory.pagination import PaginatedMaterialListMixin, PaginatedModelViewSetMixin
from cintafactory.select_options import MAX_REMOTE_SELECT_RESULTS, normalize_remote_select_query

from .attachments import (
    AttachmentSecurityError,
    build_attachment_ui_context,
    build_download_filename,
    create_section_attachment,
    delete_section_attachment as delete_section_attachment_file,
    get_attachment_storage,
)
from .constants import (
    DAT_PORTEUR_ROLE_SLUG,
    DAT_REQUIRED_PARTICIPANT_ROLE_LABELS,
    DAT_REQUIRED_PARTICIPANT_ROLE_SLUGS,
)
from .drawio_parser import (
    BRIQUE_COLUMNS,
    FLUX_COLUMNS,
    MultifluxExpansionLimitExceeded,
    dedupe_architecture_rows,
    parse_architecture_diagram,
)
from .export_access import (
    ExportAccessConflict,
    ExportAccessPermissionDenied,
    approve_request as approve_export_access_request,
    can_download as can_download_export,
    create_request as create_export_access_request,
    get_access_state,
    record_download as record_export_download,
)
from .exporters import get_dat_export_model_builder
from .forms import DATForm, DATImportForm, DATSubSectionForm
from .versioning import DATReferenceError
from .importers import DATImportError, DATImportService
from .models import (
    Application,
    DAT,
    DATAdmin,
    DATExportAccessHistory,
    DATPart,
    DATPartEntryType,
    DATPartEntry,
    DATParticipant,
    DATParticipantType,
    DATReserveHistory,
    DATReserveHistoryAction,
    DATSection,
    DATSectionAttachment,
    DATSectionParticipant,
    DATSectionResponsible,
    DATSubSection,
    DATStatus,
    DATHistory,
    DATHistoryAction,
)
from .pdf import generate_dat_pdf
from .permissions import (
    filter_dat_queryset_for_user,
    user_can_change_dat,
    user_can_create_dat_entities,
    user_can_manage_dat,
    user_can_update_section_status,
    user_is_dat_admin,
    user_is_dat_admin_for_dat,
)
from .section_status_summary import build_dat_list_section_statuses
from .sections import (
    SECTION_STATUS_BLOCKED_VALUE,
    SECTION_STATUS_DEFAULT,
    SECTION_STATUS_ENTRY_KEY,
    SECTION_STATUS_VALIDATED_VALUE,
    index_section_status_rows,
    section_has_attachments,
    section_has_status,
    section_value_is_filled,
    sync_dat_sections_if_needed,
)
from .search import (
    TOPBAR_SEARCH_MAX_RESULTS,
    TOPBAR_SEARCH_MIN_QUERY_LENGTH,
    TopbarSearchOptions,
    TopbarSearchService,
    _to_bool,
)
from .search_filters import SEARCH_FILTER_OPTIONS_LIMIT, SearchPageFilterForm
from .tasks import schedule_dat_pdf_generation
from .utils import (
    dat_pdf_export_exists,
    dat_pdf_export_modified_at,
    format_user_display,
    isoformat_datetime,
    localize_datetime,
    open_dat_pdf_export,
    store_dat_pdf_export,
)
from workflows.notifications import create_user_notification
from workflows.exceptions import WorkflowPermissionDenied, WorkflowTransitionUnavailable
from workflows.services import (
    ensure_workflow_instance,
    transition_workflow,
    workflow_can,
    workflow_has_capability,
    workflow_state_label,
    workflow_state_metadata,
    workflow_state_permission_roles,
    workflow_states,
)
from cintafactory.notifications.external import ExternalNotificationEvent, dispatch_external_notification


logger = logging.getLogger(__name__)

MY_APPLICATION_OPTIONS_LIMIT = 20

VALIDATION_STATUS_LABELS = {
    DATStatus.EN_ATTENTE_DE_REVUE.label,
    DATStatus.RESERVE.label,
    DATStatus.VALIDER.label,
    DATStatus.REFUSE.label,
}

SECTION_FORCED_RESPONSIBLE_ROLE_SLUGS = {
    "architecture": "architecte-referent",
    "cybersecurite": "rssi",
}


def _dispatch_section_status_notification(
    *,
    dat: DAT,
    section: DATSection,
    actor,
    status_from: str | None,
    status_to: str | None,
    status_kind: str,
    message: str = "",
    target_url: str | None = None,
) -> None:
    event = ExternalNotificationEvent(
        kind="dat_section_status",
        title=f"Statut section mis à jour ({section.title})",
        message=message,
        level="info",
        occurred_at=timezone.now(),
        user_id=str(getattr(actor, "pk", "")) if actor is not None else None,
        user_email=getattr(actor, "email", None),
        user_display=format_user_display(actor),
        dat_id=str(getattr(dat, "pk", "")),
        dat_reference=getattr(dat, "reference", None),
        dat_display_reference=dat.display_reference(),
        dat_title=getattr(dat, "title", None),
        dat_status=getattr(dat, "status", None),
        target_url=target_url,
        created_by_id=str(getattr(actor, "pk", "")) if actor is not None else None,
        created_by_display=format_user_display(actor),
        extra_data={
            "section_slug": section.slug,
            "section_title": section.title,
            "status_from": status_from,
            "status_to": status_to,
            "status_kind": status_kind,
        },
    )
    dispatch_external_notification(event)
HISTORY_ENTRIES_PREFETCH = Prefetch(
    "history_entries",
    queryset=DATHistory.objects.select_related("performed_by").order_by("-performed_at", "-id"),
)
RESERVE_HISTORY_ENTRIES_PREFETCH = Prefetch(
    "reserve_history_entries",
    queryset=DATReserveHistory.objects.select_related("reserved_by").order_by("-reserved_at", "-id"),
)


class ModuleContextMixin:
    """Provide a consistent `current_module` entry for templates that extend module bases."""

    module_app_label = "dat"
    default_base_template = "material/frontend/base_module.html"

    def _resolve_module(self):
        module = None
        request = getattr(self, "request", None)
        if request is not None:
            resolver_match = getattr(request, "resolver_match", None)
            if resolver_match:
                module_label = resolver_match.namespace or resolver_match.app_name
                if module_label:
                    try:
                        module = module_registry.get_module(module_label)
                    except KeyError:
                        module = None
        if module is None and self.module_app_label:
            try:
                module = django_apps.get_app_config(self.module_app_label)
            except LookupError:
                module = None
        return module

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        module = context.get("current_module") or self._resolve_module()
        if module:
            context["current_module"] = module
        elif self.default_base_template:
            context["current_module"] = SimpleNamespace(base_template=self.default_base_template)
        return context


class ModuleAwareListView(ModuleContextMixin, PaginatedMaterialListMixin, ListModelView):
    pass


class ApplicationListView(ModuleAwareListView):
    template_name = "dat/application_list.html"

    def get_queryset(self):
        return Application.objects.select_related("business_direction").order_by("name", "pk")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["total_applications"] = context["paginator"].count
        return context


def get_list_search_query(request):
    raw_query = request.GET.get("q", "")
    query = raw_query.strip()
    if 0 < len(query) < 3:
        return raw_query, "", True
    return raw_query, query, False


class MyApplicationListView(ModuleContextMixin, LoginRequiredMixin, ListView):
    model = Application
    template_name = "dat/my_application_list.html"
    context_object_name = "object_list"

    def get_queryset(self):
        self.raw_search_query, self.search_query, self.search_too_short = get_list_search_query(self.request)
        visible_dats = filter_dat_queryset_for_user(DAT.objects.all(), self.request.user).order_by()
        latest_dat = (
            visible_dats.filter(application_id=OuterRef("pk"))
            .order_by("-created_at", "-pk")
        )
        return (
            visible_application_queryset(self.request.user, query=self.search_query)
            .select_related("business_direction")
            .annotate(
                dat_count=Count("dats", filter=Q(dats__in=visible_dats), distinct=True),
                last_dat_reference=Subquery(latest_dat.values("reference")[:1]),
                last_dat_created_at=Subquery(latest_dat.values("created_at")[:1]),
                last_dat_status=Subquery(latest_dat.values("status")[:1]),
            )
            .order_by("name")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        object_list = context.get("object_list")
        if object_list is None:
            object_list = list(self.get_queryset())
            context["object_list"] = object_list
        total_applications = len(object_list) if isinstance(object_list, list) else object_list.count()
        context["total_applications"] = total_applications
        context["can_create_application"] = user_can_create_dat_entities(self.request.user)
        context["can_manage_applications"] = user_can_manage_dat(self.request.user)
        context["search_query"] = self.raw_search_query
        context["search_too_short"] = self.search_too_short
        context["has_search"] = bool(self.search_query)
        return context


def user_can_review_dat(dat: DAT, user) -> bool:
    if dat is None or user is None:
        return False
    return any(
        workflow_can(dat, event, user)
        for event in ("approve", "reject", "request_changes")
    )


def _user_ids_match(left: object, right: object) -> bool:
    """Compare IDs read from JSON payloads with model IDs without type drift."""
    if left in (None, "") or right in (None, ""):
        return False
    return str(left) == str(right)


def refresh_dat_status(
    dat: DAT,
    *,
    actor=None,
    force_in_progress: bool = False,
    status_map: dict | None = None,
    status_choices: dict | None = None,
) -> bool:
    """
    Synchronise the DAT status with the completion state of its sections.
    """
    # Approval state is derived by model-write tracking, never by legacy flags.
    from workflows.graph_engine import reconcile_graph
    before = dat.status
    reconcile_graph(dat, actor=actor)
    dat.refresh_from_db(fields=["status"])
    return before != dat.status


def build_participant_overview(dat: DAT):
    from workflows.graph_config import participant_role_slugs
    role_slugs = tuple(dict.fromkeys((*DAT_REQUIRED_PARTICIPANT_ROLE_SLUGS, *(participant_role_slugs(dat) or ()))) )
    participant_map = {}
    for participant in dat.participants.all():
        role = getattr(participant, "role", None)
        if role and role.slug in role_slugs:
            participant_map.setdefault(role.slug, participant)

    required_roles = set(workflow_state_permission_roles(dat))
    overview = []
    for slug in role_slugs:
        participant = participant_map.get(slug)
        if participant and participant.role:
            role_label = participant.role.name
        else:
            role_label = DAT_REQUIRED_PARTICIPANT_ROLE_LABELS.get(slug, slug)
        user = participant.user if participant else None
        overview.append(
            {
                "role_slug": slug,
                "role_label": role_label,
                "user": user,
                "user_display": format_user_display(user),
                "participant": participant,
                "is_porteur": slug == DAT_PORTEUR_ROLE_SLUG,
                "is_missing": user is None,
                "is_responsible": slug in required_roles,
                "participant_type": (
                    getattr(participant, "participant_type", DATParticipantType.RESPONSABLE)
                    if participant
                    else None
                ),
                "participant_type_label": (
                    participant.get_participant_type_display()
                    if participant and getattr(participant, "participant_type", None)
                    else "—"
                ),
            }
        )
    return overview


def get_current_responsibles(dat: DAT):
    required_roles = workflow_state_permission_roles(dat)
    if not required_roles:
        return []
    participants = {
        getattr(participant.role, "slug", None): participant
        for participant in dat.participants.all()
        if getattr(participant, "role", None) is not None
    }
    responsibles = []
    for slug in required_roles:
        participant = participants.get(slug)
        role_label = DAT_REQUIRED_PARTICIPANT_ROLE_LABELS.get(slug, slug)
        user = getattr(participant, "user", None)
        responsibles.append(
            {
                "role_slug": slug,
                "role_label": role_label,
                "user": user,
                "user_display": format_user_display(user),
                "is_assigned": user is not None,
            }
        )
    return responsibles


def get_dat_history_entries(dat: DAT):
    """
    Return ordered history entries, using any prefetched cache if available to avoid extra queries.
    """
    cache = getattr(dat, "_prefetched_objects_cache", None)
    if cache and "history_entries" in cache:
        return list(cache["history_entries"])
    return list(
        dat.history_entries.select_related("performed_by").order_by("-performed_at", "-id")
    )


def get_dat_reserve_history_entries(dat: DAT):
    """
    Return ordered reserve history entries, using any prefetched cache if available to avoid extra queries.
    """
    cache = getattr(dat, "_prefetched_objects_cache", None)
    if cache and "reserve_history_entries" in cache:
        return list(cache["reserve_history_entries"])
    return list(
        dat.reserve_history_entries.select_related("reserved_by").order_by("-reserved_at", "-id")
    )


def get_dat_validation_history_entries(dat: DAT):
    """
    Return history entries related to validation decisions (DAT status + référent validations).
    """
    entries = []
    for entry in get_dat_history_entries(dat):
        if entry.action == DATHistoryAction.RESPONSIBLE_VALIDATION:
            entries.append(entry)
            continue
        if entry.action == DATHistoryAction.STATUS_CHANGED:
            details = entry.details or {}
            if not isinstance(details, dict):
                continue
            status_from = details.get("from") or ""
            status_to = details.get("to") or ""
            if status_from in VALIDATION_STATUS_LABELS or status_to in VALIDATION_STATUS_LABELS:
                entries.append(entry)
    return entries


def build_dat_reserve_validation_history(dat: DAT):
    combined = []
    for entry in get_dat_reserve_history_entries(dat):
        combined.append(
            {
                "kind": "reserve",
                "timestamp": entry.reserved_at,
                "sequence": entry.id or 0,
                "user_id": entry.reserved_by_id,
                "entry": entry,
            }
        )
    for entry in get_dat_validation_history_entries(dat):
        combined.append(
            {
                "kind": "validation",
                "timestamp": entry.performed_at,
                "sequence": entry.id or 0,
                "user_id": entry.performed_by_id,
                "entry": entry,
            }
        )
    combined.sort(
        key=lambda item: (item["timestamp"] or timezone.now(), item["sequence"]),
        reverse=True,
    )
    return combined


def build_dat_history_user_choices(dat: DAT):
    users_by_id = {}
    owner = getattr(dat, "owner", None)
    owner_id = getattr(owner, "pk", None)
    if owner_id:
        users_by_id[int(owner_id)] = format_user_display(owner)
    try:
        participants = dat.participants.all()
    except Exception:
        participants = []
    for participant in participants:
        user = getattr(participant, "user", None)
        user_id = getattr(user, "pk", None)
        if not user_id:
            continue
        users_by_id.setdefault(int(user_id), format_user_display(user))
    choices = [
        {"id": user_id, "label": label}
        for user_id, label in users_by_id.items()
    ]
    choices.sort(key=lambda item: item["label"].lower())
    return choices


def can_edit_section_responsibles(dat: DAT, user) -> bool:
    return user_is_dat_admin_for_dat(dat, user)


def _find_participant_user_for_role_slug(participants: list[DATParticipant], role_slug: str):
    role_matches = [
        participant
        for participant in participants
        if getattr(getattr(participant, "role", None), "slug", "") == role_slug
        and getattr(participant, "user", None) is not None
    ]
    if not role_matches:
        return None
    for participant in role_matches:
        if getattr(participant, "participant_type", None) == DATParticipantType.RESPONSABLE:
            return getattr(participant, "user", None)
    return getattr(role_matches[0], "user", None)


def _infer_section_responsible_user(section: DATSection, participants: list[DATParticipant]):
    """
    Fallback used when no explicit DATSectionResponsible exists yet.
    Prefer a single eligible participant tagged as Responsable for the section roles.
    """
    forced_role_slug = SECTION_FORCED_RESPONSIBLE_ROLE_SLUGS.get(section.slug)
    if forced_role_slug:
        return _find_participant_user_for_role_slug(participants, forced_role_slug)

    try:
        allowed_role_ids = {int(role_id) for role_id in section.allowed_roles.values_list("pk", flat=True)}
    except Exception:
        allowed_role_ids = set()
    if not allowed_role_ids:
        return None

    eligible_responsables = []
    eligible_participants = []
    for participant in participants:
        role_id = getattr(participant, "role_id", None)
        if role_id is None or int(role_id) not in allowed_role_ids:
            continue
        role_slug = getattr(getattr(participant, "role", None), "slug", "")
        if section.slug == "informations-generales" and role_slug == "architecte-referent":
            continue
        user = getattr(participant, "user", None)
        if user is None:
            continue
        eligible_participants.append(participant)
        if getattr(participant, "participant_type", None) == DATParticipantType.RESPONSABLE:
            eligible_responsables.append(participant)

    if len(eligible_responsables) == 1:
        return getattr(eligible_responsables[0], "user", None)
    if len(eligible_participants) == 1:
        return getattr(eligible_participants[0], "user", None)
    return None


def _load_section_assignment_users(sections: list[DATSection]):
    eligible_role_ids = {
        role.pk
        for section in sections
        for role in section.allowed_roles.all()
    }
    return list(
        get_user_model().objects.filter(
            Q(role_id__in=eligible_role_ids)
            | Q(role__slug__in=SECTION_FORCED_RESPONSIBLE_ROLE_SLUGS.values()),
            is_active=True,
        ).select_related("role")
    )


def build_section_responsible_editor(dat: DAT, user):
    section_qs = dat.sections.select_related("metadata").prefetch_related("allowed_roles").order_by("order", "id")
    sections = list(section_qs)
    all_participants = list(dat.participants.select_related("role", "user"))
    responsibles = [p for p in all_participants if p.participant_type == DATParticipantType.RESPONSABLE]
    # Bootstrap fallback: if no one is tagged Responsable yet, expose existing assignments
    # so the porteur can recover and set section responsibles.
    if not responsibles:
        responsibles = list(all_participants)
    participants_by_role_id: dict[int, list[DATParticipant]] = {}
    participants_by_user_id: dict[int, DATParticipant] = {}
    for participant in responsibles:
        role_id = getattr(participant, "role_id", None)
        user_id = getattr(participant, "user_id", None)
        if role_id is not None:
            participants_by_role_id.setdefault(int(role_id), []).append(participant)
        if user_id is not None:
            participants_by_user_id[int(user_id)] = participant

    assigned_map: dict[str, DATSectionResponsible] = {}
    for assigned in dat.section_responsibles.select_related("section__metadata", "user"):
        section_slug = getattr(getattr(assigned, "section", None), "slug", None)
        if section_slug:
            assigned_map[section_slug] = assigned
    use_inferred_fallback = not bool(assigned_map)

    directory_users = None
    rows = []
    for section in sections:
        forced_role_slug = SECTION_FORCED_RESPONSIBLE_ROLE_SLUGS.get(section.slug)
        allowed_role_ids = set(section.allowed_roles.values_list("pk", flat=True))
        if not allowed_role_ids:
            continue
        section_title = section.title or section.slug
        option_participants: list[DATParticipant] = []
        group_responsible_users = []
        seen_group_responsible_ids: set[int] = set()
        if forced_role_slug:
            for participant in all_participants:
                role_slug = getattr(getattr(participant, "role", None), "slug", "")
                if role_slug != forced_role_slug:
                    continue
                if getattr(participant, "user", None) is None:
                    continue
                option_participants.append(participant)
        else:
            for role_id in sorted(allowed_role_ids):
                for participant in participants_by_role_id.get(int(role_id), []):
                    role_slug = getattr(getattr(participant, "role", None), "slug", "")
                    if section.slug == "informations-generales" and role_slug == "architecte-referent":
                        continue
                    option_participants.append(participant)
                for participant in all_participants:
                    if getattr(participant, "role_id", None) != role_id:
                        continue
                    assignee = getattr(participant, "user", None)
                    group = getattr(assignee, "business_group", None) if assignee is not None else None
                    responsible = getattr(group, "responsible", None) if group is not None else None
                    responsible_id = getattr(responsible, "id", None)
                    if not responsible_id:
                        continue
                    if int(responsible_id) in seen_group_responsible_ids:
                        continue
                    seen_group_responsible_ids.add(int(responsible_id))
                    group_responsible_users.append(responsible)
        option_users = [(participant.user, participant.role) for participant in option_participants]
        if not option_users and not group_responsible_users:
            # DATs without eligible participants still need a way to assign section responsibles.
            if directory_users is None:
                directory_users = _load_section_assignment_users(sections)
            for candidate in directory_users:
                candidate_role = candidate.role
                if forced_role_slug:
                    if candidate_role.slug != forced_role_slug:
                        continue
                elif candidate.role_id not in allowed_role_ids or (
                    section.slug == "informations-generales" and candidate_role.slug == "architecte-referent"
                ):
                    continue
                option_users.append((candidate, candidate_role))

        dedup_options = []
        seen_user_ids: set[int] = set()
        for option_user, option_role in option_users:
            user_id = getattr(option_user, "id", None)
            if not user_id or int(user_id) in seen_user_ids:
                continue
            seen_user_ids.add(int(user_id))
            dedup_options.append(
                {
                    "id": str(user_id),
                    "label": format_user_display(option_user),
                    "role_label": getattr(option_role, "name", ""),
                }
            )
        for manager in group_responsible_users:
            manager_id = getattr(manager, "id", None)
            if not manager_id or int(manager_id) in seen_user_ids:
                continue
            seen_user_ids.add(int(manager_id))
            dedup_options.append(
                {
                    "id": str(manager_id),
                    "label": format_user_display(manager),
                    "role_label": "Responsable de groupe",
                }
            )
        current_assignment = assigned_map.get(section.slug)
        current_user = getattr(current_assignment, "user", None)
        if current_user is None and use_inferred_fallback:
            current_user = _infer_section_responsible_user(section, all_participants)
        current_user_id = getattr(current_user, "id", None)
        if current_user_id and int(current_user_id) not in seen_user_ids:
            participant = participants_by_user_id.get(int(current_user_id))
            dedup_options.append(
                {
                    "id": str(current_user_id),
                    "label": format_user_display(current_user),
                    "role_label": getattr(getattr(participant, "role", None), "name", ""),
                }
            )
            seen_user_ids.add(int(current_user_id))
        options = dedup_options
        options.sort(key=lambda item: item["label"].lower())
        is_current_admin = bool(
            current_user_id
            and dat.dat_admins.filter(user_id=current_user_id).exists()
            and (not dat.owner_id or int(current_user_id) != int(dat.owner_id))
        )
        rows.append(
            {
                "section_slug": section.slug,
                "section_title": section_title,
                "field_name": f"section_responsible__{section.slug}",
                "admin_field_name": f"section_admin__{section.slug}",
                "options": options,
                "current_user_id": str(current_user_id) if current_user_id else "",
                "current_user_display": format_user_display(current_user),
                "current_user_is_dat_admin": is_current_admin,
                "has_options": bool(options),
            }
        )

    return {
        "can_edit": can_edit_section_responsibles(dat, user),
        "has_rows": bool(rows),
        "rows": rows,
        "update_url": reverse("dat:my_section_responsibles_update", args=[dat.pk]),
    }


def _build_section_responsible_user_map(dat: DAT, sections: list[DATSection], participants: list[DATParticipant]) -> dict[str, object]:
    assigned_map = {
        assignment.section.slug: assignment
        for assignment in dat.section_responsibles.select_related("section", "user")
    }
    use_inferred_fallback = not bool(assigned_map)
    by_section_slug: dict[str, object] = {}
    for section in sections:
        current_assignment = assigned_map.get(section.slug)
        current_user = getattr(current_assignment, "user", None)
        if current_user is None and use_inferred_fallback:
            current_user = _infer_section_responsible_user(section, participants)
        if current_user is not None:
            by_section_slug[section.slug] = current_user
    return by_section_slug


def build_section_participant_editor(dat: DAT, user):
    section_qs = dat.sections.select_related("metadata").prefetch_related("allowed_roles").order_by("order", "id")
    sections = list(section_qs)
    participants = list(dat.participants.select_related("role", "user"))
    participants_by_role_id: dict[int, list[DATParticipant]] = {}
    participants_by_user_id: dict[int, DATParticipant] = {}
    for participant in participants:
        role_id = getattr(participant, "role_id", None)
        user_id = getattr(participant, "user_id", None)
        if role_id is not None:
            participants_by_role_id.setdefault(int(role_id), []).append(participant)
        if user_id is not None:
            participants_by_user_id[int(user_id)] = participant

    section_responsible_users = _build_section_responsible_user_map(dat, sections, participants)
    current_assignments = {
        assignment.section.slug: assignment
        for assignment in dat.section_participants.select_related("section", "user")
    }
    current_user_id = getattr(user, "id", None)
    can_edit_any = user_is_dat_admin_for_dat(dat, user)

    directory_users = None
    rows = []
    for section in sections:
        allowed_roles = list(section.allowed_roles.all())
        if not allowed_roles:
            continue
        forced_role_slug = SECTION_FORCED_RESPONSIBLE_ROLE_SLUGS.get(section.slug)
        participant_role_ids = {role.pk for role in allowed_roles if role.slug != forced_role_slug}
        option_participants: list[DATParticipant] = []
        for role_id in sorted(participant_role_ids):
            for participant in participants_by_role_id.get(int(role_id), []):
                if getattr(participant, "user", None) is None:
                    continue
                option_participants.append(participant)
        option_users = [(participant.user, participant.role) for participant in option_participants]
        if not option_users:
            if directory_users is None:
                directory_users = _load_section_assignment_users(sections)
            option_users = [
                (candidate, candidate.role)
                for candidate in directory_users
                if candidate.role_id in participant_role_ids
            ]
        dedup_options = []
        seen_user_ids: set[int] = set()
        for option_user, option_role in option_users:
            option_user_id = getattr(option_user, "id", None)
            if not option_user_id or int(option_user_id) in seen_user_ids:
                continue
            seen_user_ids.add(int(option_user_id))
            dedup_options.append(
                {
                    "id": str(option_user_id),
                    "label": format_user_display(option_user),
                    "role_label": getattr(option_role, "name", ""),
                }
            )

        current_assignment = current_assignments.get(section.slug)
        current_assignee = getattr(current_assignment, "user", None)
        current_assignee_id = getattr(current_assignee, "id", None)
        if current_assignee_id and int(current_assignee_id) not in seen_user_ids:
            participant = participants_by_user_id.get(int(current_assignee_id))
            dedup_options.append(
                {
                    "id": str(current_assignee_id),
                    "label": format_user_display(current_assignee),
                    "role_label": getattr(getattr(participant, "role", None), "name", ""),
                }
            )
            seen_user_ids.add(int(current_assignee_id))

        responsible_user = section_responsible_users.get(section.slug)
        responsible_user_id = getattr(responsible_user, "id", None)
        row_can_edit = bool(can_edit_any or (current_user_id and responsible_user_id and int(current_user_id) == int(responsible_user_id)))

        options = sorted(dedup_options, key=lambda item: item["label"].lower())
        rows.append(
            {
                "section_slug": section.slug,
                "section_title": section.title or section.slug,
                "field_name": f"section_participant__{section.slug}",
                "options": options,
                "has_options": bool(options),
                "current_user_id": str(current_assignee_id) if current_assignee_id else "",
                "current_user_display": format_user_display(current_assignee),
                "can_edit": row_can_edit,
                "responsible_display": format_user_display(responsible_user),
            }
        )

    has_editable_rows = any(bool(row.get("can_edit")) for row in rows)
    return {
        "can_edit_any": can_edit_any,
        "has_editable_rows": has_editable_rows,
        "has_rows": bool(rows),
        "rows": rows,
        "update_url": reverse("dat:my_section_participants_update", args=[dat.pk]),
    }


def build_dat_admin_editor(dat: DAT, user):
    can_edit = can_edit_section_responsibles(dat, user)
    dat_admin_rows = []
    dat_admin_user_ids: set[str] = set()
    owner_key = str(dat.owner_id) if getattr(dat, "owner_id", None) is not None else ""
    for assignment in dat.dat_admins.select_related("user").order_by("created_at", "id"):
        admin_user = getattr(assignment, "user", None)
        admin_user_id = getattr(admin_user, "id", None)
        if admin_user is None or admin_user_id is None:
            continue
        admin_user_key = str(admin_user_id)
        dat_admin_user_ids.add(admin_user_key)
        dat_admin_rows.append(
            {
                "id": admin_user_key,
                "display": format_user_display(admin_user),
                "is_owner": bool(owner_key and admin_user_key == owner_key),
                "remove_url": reverse("dat:my_dat_admin_remove", args=[dat.pk, admin_user_id]),
            }
        )

    candidate_users_by_id: dict[str, object] = {}
    owner = getattr(dat, "owner", None)
    owner_id = getattr(owner, "id", None)
    if owner is not None and owner_id is not None:
        candidate_users_by_id[str(owner_id)] = owner
    for participant in dat.participants.select_related("user"):
        candidate = getattr(participant, "user", None)
        candidate_id = getattr(candidate, "id", None)
        if candidate is None or candidate_id is None:
            continue
        candidate_users_by_id.setdefault(str(candidate_id), candidate)
    for assignment in dat.section_responsibles.select_related("user"):
        candidate = getattr(assignment, "user", None)
        candidate_id = getattr(candidate, "id", None)
        if candidate is None or candidate_id is None:
            continue
        candidate_users_by_id.setdefault(str(candidate_id), candidate)

    candidate_options = []
    for candidate_id, candidate in candidate_users_by_id.items():
        if candidate_id in dat_admin_user_ids:
            continue
        candidate_options.append(
            {
                "id": candidate_id,
                "display": format_user_display(candidate),
            }
        )
    candidate_options.sort(key=lambda item: item["display"].lower())
    dat_admin_rows.sort(key=lambda item: item["display"].lower())
    return {
        "can_edit": can_edit,
        "admins": dat_admin_rows,
        "candidate_options": candidate_options,
        "has_candidates": bool(candidate_options),
        "has_admins": bool(dat_admin_rows),
        "add_url": reverse("dat:my_dat_admin_add", args=[dat.pk]),
    }


def build_dat_overview_context(dat: DAT, user):
    from workflows.graph_engine import graph_context
    return {
        "approval_graph": graph_context(dat, user),
        "dat": dat,
        "participant_overview": build_participant_overview(dat),
        "current_responsibles": get_current_responsibles(dat),
        "section_responsible_editor": build_section_responsible_editor(dat, user),
        "section_participant_editor": build_section_participant_editor(dat, user),
        "dat_admin_editor": build_dat_admin_editor(dat, user),
        "owner_can_edit": user_is_dat_admin_for_dat(dat, user),
        "can_create_dat": user_can_create_dat_entities(user),
        "next_status": None,
        "next_status_label": None,
        "can_progress_dat": user_can_progress_dat(dat, user),
        "can_review_dat": user_can_review_dat(dat, user),
        "dat_is_reviewable": workflow_has_capability(dat, "reviewable"),
        "dat_requires_corrections": workflow_has_capability(dat, "requires_corrections"),
        "dat_is_terminal": workflow_has_capability(dat, "terminal"),
    }


def _serialize_secure_export_state(dat: DAT, user) -> dict[str, object]:
    state = get_access_state(dat, user)
    active_request = state.active_request
    approvers = []
    for approval in state.approvers:
        approver = getattr(approval, "approved_by", None)
        approvers.append(
            {
                "id": str(getattr(approver, "pk", "")) if approver is not None else None,
                "display": format_user_display(approver),
                "approved_at": getattr(approval, "approved_at", None),
            }
        )
    return {
        "enabled": state.enabled,
        "request_id": str(getattr(active_request, "pk", "")) if active_request is not None else None,
        "status": getattr(active_request, "status", None),
        "required_approvals": getattr(active_request, "required_approvals", 2) if active_request else 2,
        "approval_count": state.approval_count,
        "approvers": approvers,
        "requested_by_display": (
            format_user_display(getattr(active_request, "requested_by", None)) if active_request is not None else ""
        ),
        "requested_at": getattr(active_request, "requested_at", None) if active_request else None,
        "approve_deadline_at": getattr(active_request, "approve_deadline_at", None) if active_request else None,
        "approved_at": getattr(active_request, "approved_at", None) if active_request else None,
        "access_valid_until": getattr(active_request, "access_valid_until", None) if active_request else None,
        "is_pending": state.is_pending,
        "is_approved": state.is_approved,
        "user_is_explicit_admin": state.user_is_explicit_admin,
        "user_has_approved": state.user_has_approved,
        "user_can_request": state.user_can_request,
        "user_can_approve": state.user_can_approve,
        "user_can_download_pdf": state.user_can_download,
        "user_can_download_json": state.user_can_download,
        "remaining_seconds": state.remaining_seconds,
    }


def _get_secure_export_history(dat: DAT):
    return list(
        DATExportAccessHistory.objects.select_related("actor", "request")
        .filter(dat=dat)
        .order_by("-created_at", "-id")[:50]
    )


def _find_section_status_part(dat: DAT, sections_list: list[DATSection] | None = None) -> DATPart | None:
    if sections_list:
        for section in sections_list:
            if getattr(section, "slug", None) != "validation":
                continue
            try:
                sub_sections = list(section.sub_sections.all())
            except Exception:
                sub_sections = []
            for sub_section in sub_sections:
                try:
                    parts = list(sub_section.parts.all())
                except Exception:
                    parts = []
                for part in parts:
                    if getattr(part, "key", None) == SECTION_STATUS_ENTRY_KEY:
                        return part
    try:
        return (
            DATPart.objects.select_related("sub_section__section")
            .filter(sub_section__section__dat=dat, key=SECTION_STATUS_ENTRY_KEY)
            .first()
        )
    except Exception:
        return None


def _status_choice_map(status_part: DATPart | None) -> dict[str, str]:
    config = status_part.config if isinstance(status_part, DATPart) else None
    if isinstance(config, dict):
        columns = config.get("columns")
        if isinstance(columns, list):
            for column in columns:
                if isinstance(column, dict) and column.get("key") == "statut":
                    choices = column.get("choices")
                    if isinstance(choices, list):
                        mapping: dict[str, str] = {}
                        for choice in choices:
                            if not isinstance(choice, dict):
                                continue
                            value = choice.get("value")
                            if value in (None, ""):
                                continue
                            mapping[str(value)] = choice.get("label", value)
                        if mapping:
                            return mapping
    return {
        SECTION_STATUS_DEFAULT: "En cours",
        SECTION_STATUS_BLOCKED_VALUE: "Bloqué",
        SECTION_STATUS_VALIDATED_VALUE: "Validé",
    }


def _default_status_value(choices: dict[str, str]) -> str:
    if SECTION_STATUS_DEFAULT in choices:
        return SECTION_STATUS_DEFAULT
    if choices:
        return next(iter(choices))
    return SECTION_STATUS_DEFAULT


def reset_section_statuses_to_default(
    dat: DAT,
    *,
    status_map: dict | None = None,
    status_choices: dict | None = None,
) -> None:
    """
    Revert all section statuses to the default value (used when placing a DAT in réserve).
    """
    if status_choices is None or not status_map:
        status_map, status_choices = build_section_status_map(dat)
    status_part = _find_section_status_part(dat)
    if status_part is None or status_choices is None:
        return
    default_status = _default_status_value(status_choices)
    sections = list(dat.sections.order_by("order", "id").select_related("metadata"))
    updated_rows = []
    for section in sections:
        if not section_has_status(section.slug):
            continue
        existing = status_map.get(section.slug, {}) if status_map else {}
        comment = existing.get("commentaire", "") if isinstance(existing, dict) else ""
        updated_rows.append(
            {
                "section": section.title,
                "section_slug": section.slug,
                "statut": default_status,
                "statut_responsable": default_status,
                "reserve_message": "",
                "reserve_by_id": None,
                "reserve_by_display": "",
                "commentaire": comment,
            }
        )
    if updated_rows:
        status_part.update_value(updated_rows)


def build_section_status_map(dat: DAT, sections_list: list[DATSection] | None = None):
    sections = sections_list or list(dat.sections.order_by("order", "id").select_related("metadata"))
    status_part = _find_section_status_part(dat, sections)
    choice_map = _status_choice_map(status_part)
    default_status = _default_status_value(choice_map)
    try:
        raw_rows = status_part.value if status_part else []
    except Exception:
        raw_rows = []
    existing_by_slug, existing_by_title, stale_rows = index_section_status_rows(raw_rows)
    status_map: dict[str, dict[str, object]] = {}
    updated_rows: list[dict[str, object]] = []
    dirty = stale_rows
    allowed_identifiers: set[str] = set()
    for section in sections:
        has_status = section_has_status(section.slug)
        if has_status:
            allowed_identifiers.add(section.slug)
            allowed_identifiers.add(section.title)
            current_row = existing_by_slug.get(section.slug) or existing_by_title.get(section.title)
            statut = None
            statut_responsable = None
            reserve_message = ""
            reserve_by_id = None
            reserve_by_display = ""
            comment = ""
            if isinstance(current_row, dict):
                statut = current_row.get("statut")
                statut_responsable = current_row.get("statut_responsable")
                reserve_message = str(current_row.get("reserve_message") or "").strip()
                reserve_by_id = current_row.get("reserve_by_id")
                reserve_by_display = str(current_row.get("reserve_by_display") or "").strip()
                comment = current_row.get("commentaire") or ""
            if not reserve_message:
                reserve_by_id = None
                reserve_by_display = ""
            if not statut:
                statut = default_status
            elif statut not in choice_map:
                statut = default_status
                dirty = True
            if not statut_responsable:
                statut_responsable = default_status
            elif statut_responsable not in choice_map:
                statut_responsable = default_status
                dirty = True
            normalised_row = {
                "section": section.title,
                "section_slug": section.slug,
                "statut": statut,
                "statut_responsable": statut_responsable,
                "reserve_message": reserve_message,
                "reserve_by_id": reserve_by_id,
                "reserve_by_display": reserve_by_display,
                "commentaire": comment,
            }
            updated_rows.append(normalised_row)
            if (
                current_row is None
                or current_row.get("section") != normalised_row["section"]
                or current_row.get("section_slug") != normalised_row["section_slug"]
                or current_row.get("statut") != normalised_row["statut"]
                or current_row.get("statut_responsable") != normalised_row["statut_responsable"]
                or str(current_row.get("reserve_message") or "").strip() != normalised_row["reserve_message"]
                or current_row.get("reserve_by_id") != normalised_row["reserve_by_id"]
                or str(current_row.get("reserve_by_display") or "").strip() != normalised_row["reserve_by_display"]
                or (current_row.get("commentaire") or "") != normalised_row["commentaire"]
            ):
                dirty = True
            status_map[section.slug] = {
                "has_status": True,
                "value": statut,
                "label": choice_map.get(statut, statut),
                "responsable_value": statut_responsable,
                "responsable_label": choice_map.get(statut_responsable, statut_responsable),
                "reserve_message": reserve_message,
                "reserve_by_id": reserve_by_id,
                "reserve_by_display": reserve_by_display,
                "commentaire": comment,
            }
        else:
            status_map[section.slug] = {
                "has_status": False,
                "value": None,
                "label": None,
                "responsable_value": None,
                "responsable_label": None,
                "commentaire": "",
            }
    for label in (*existing_by_slug.keys(), *existing_by_title.keys()):
        if label not in allowed_identifiers:
            dirty = True
            break
    if status_part and dirty:
        status_part.update_value(updated_rows)
    return status_map, choice_map


def build_workflow_node_statuses(
    dat: DAT,
    status_map: dict[str, dict] | None = None,
    workflow_template: dict | None = None,
) -> dict[str, dict[str, str]]:
    from workflows.services import ensure_workflow_instance
    if isinstance(dat, DAT):
        workflow_instance = ensure_workflow_instance(dat)
        if workflow_instance.definition_version.specification.get("schema_version") == 2:
            from workflows.graph_engine import reconcile_graph
            if workflow_instance.data.get("archived"):
                attempts = {item.node_id: item for item in workflow_instance.node_attempts.filter(is_current=True)}
            else:
                attempts = reconcile_graph(dat, instance=workflow_instance)
            tones = {"completed": ("validated", "check_circle"), "ready": ("review", "rate_review"), "rejected": ("blocked", "block")}
            return {node_id: {"scope": "workflow", "tone": tones.get(attempt.status, ("unknown", "pending"))[0], "icon": tones.get(attempt.status, ("unknown", "pending"))[1], "message": "", "message_kind": ""} for node_id, attempt in attempts.items()}
    if status_map is None:
        status_map, _ = build_section_status_map(dat)

    def _tone_from_section_status(value: str | None) -> tuple[str, str]:
        if value == SECTION_STATUS_VALIDATED_VALUE:
            return ("validated", "check_circle")
        if value == SECTION_STATUS_BLOCKED_VALUE:
            return ("blocked", "block")
        if value == SECTION_STATUS_DEFAULT:
            return ("in_progress", "pending")
        return ("unknown", "help_outline")

    node_statuses: dict[str, dict[str, str]] = {}
    nodes = (workflow_template or {}).get("nodes") or ()
    for node in nodes:
        if not isinstance(node, dict) or node.get("scope") != "section":
            continue
        node_id = str(node.get("id") or "").strip()
        section_slug = str(node.get("section") or "").strip()
        if not node_id or not section_slug:
            continue
        section_info = status_map.get(section_slug) or {}
        raw_value = section_info.get("value")
        value = str(raw_value) if raw_value not in (None, "") else None
        tone, icon = _tone_from_section_status(value)
        blocked_message = str(section_info.get("commentaire") or "").strip()
        reserve_message = str(section_info.get("reserve_message") or "").strip()
        message = ""
        message_kind = ""

        if value == SECTION_STATUS_BLOCKED_VALUE and blocked_message:
            message = blocked_message
            message_kind = "blocked"
        elif reserve_message:
            message = reserve_message
            message_kind = "reserve"

        node_statuses[node_id] = {
            "scope": "section",
            "tone": tone,
            "icon": icon,
            "message": message,
            "message_kind": message_kind,
        }

    validation_tone = "in_progress"
    validation_icon = "pending_actions"
    if workflow_has_capability(dat, "approved"):
        validation_tone = "validated"
        validation_icon = "task_alt"
    elif workflow_has_capability(dat, "rejected") or workflow_has_capability(
        dat, "requires_corrections"
    ):
        validation_tone = "blocked"
        validation_icon = "gpp_maybe"
    elif workflow_has_capability(dat, "reviewable"):
        validation_tone = "review"
        validation_icon = "rate_review"

    for node in nodes:
        if not isinstance(node, dict) or node.get("scope") != "workflow":
            continue
        node_id = str(node.get("id") or "").strip()
        if node_id:
            node_statuses[node_id] = {
                "scope": "workflow",
                "tone": validation_tone,
                "icon": validation_icon,
                "message": "",
                "message_kind": "",
            }
    return node_statuses


def section_lock_message(dat: DAT | None) -> str:
    """Explain why section content is read-only using the pinned workflow state."""
    if dat is None:
        return ""

    from workflows.graph_engine import is_graph

    try:
        instance = ensure_workflow_instance(dat)
    except AttributeError:
        return ""
    if not is_graph(instance):
        if instance.current_state == DATStatus.VALIDER:
            return "Le DAT est validé ; son ancienne version du workflow est archivée."
        if instance.current_state == DATStatus.REFUSE:
            return "Le DAT est refusé ; son ancienne version du workflow est archivée."
        return "Cette ancienne version du workflow est archivée ; ce DAT est en lecture seule."

    metadata = workflow_state_metadata(dat)
    capabilities = set(metadata.get("capabilities") or ())
    if "approved" in capabilities:
        return "Le DAT est validé et n'est plus modifiable."
    if "rejected" in capabilities:
        return "Le DAT est refusé et n'est plus modifiable."
    if "terminal" in capabilities:
        return "Le DAT est clôturé et n'est plus modifiable."
    if instance.data.get("archived"):
        return "Ce DAT est archivé et n'est plus modifiable."
    return ""


def section_is_locked(status_info: dict | None, *, dat: DAT | None = None) -> bool:
    if dat is None:
        return False
    return workflow_has_capability(dat, "terminal") or bool(section_lock_message(dat))


def build_section_payload(
    dat: DAT,
    user,
    section_slug: str | None = None,
    sub_section_slug: str | None = None,
    *,
    section_status_map: dict | None = None,
    section_status_choices: dict | None = None,
):
    def extract_lock_rule(part: DATPart) -> dict[str, object] | None:
        config = part.config if isinstance(part.config, dict) else None
        if not config:
            return None
        rule = config.get("locked_when")
        if not isinstance(rule, dict):
            return None
        controller = rule.get("field")
        raw_values = rule.get("values")
        if not controller or not raw_values:
            return None
        values = raw_values if isinstance(raw_values, (list, tuple)) else [raw_values]
        cleaned = [str(value) for value in values if value not in (None, "")]
        if not cleaned:
            return None
        payload: dict[str, object] = {"field": str(controller), "values": cleaned}
        message = rule.get("message")
        if message not in (None, ""):
            payload["message"] = str(message)
        return payload

    def should_lock_part(part: DATPart, value_map: dict[str, object]) -> bool:
        rule = extract_lock_rule(part)
        if not rule:
            return False
        controller = rule.get("field")
        expected_values = {str(value) for value in rule.get("values", []) if value not in (None, "")}
        if not controller or not expected_values:
            return False
        current_value = value_map.get(str(controller))
        if isinstance(current_value, (list, tuple)):
            return any(str(value) in expected_values for value in current_value if value not in (None, ""))
        if current_value in (None, ""):
            return False
        return str(current_value) in expected_values

    def part_has_drawio_table(entries) -> bool:
        if not entries:
            return False
        for entry in entries:
            if getattr(entry, "data_type", None) != "repeater":
                continue
            config = getattr(entry, "config", None)
            columns = config.get("columns") if isinstance(config, dict) else None
            if not columns:
                continue
            for column in columns:
                if not isinstance(column, dict):
                    continue
                if column.get("drawio") or column.get("render") in {"drawio_diagram", "drawio_actions"}:
                    return True
        return False

    sync_dat_sections_if_needed(dat)
    from workflows.graph_engine import is_graph
    from workflows.services import ensure_workflow_instance
    graph_approvals = is_graph(ensure_workflow_instance(dat))
    sections_payload = []
    entry_prefetch = Prefetch(
        "entries",
        queryset=DATPartEntry.objects.order_by("-updated_at", "-id"),
    )
    part_prefetch = Prefetch(
        "parts",
        queryset=DATPart.objects.order_by("order", "id").prefetch_related(entry_prefetch),
    )
    sub_section_prefetch = Prefetch(
        "sub_sections",
        queryset=DATSubSection.objects.order_by("order", "id")
        .prefetch_related("allowed_roles")
        .prefetch_related(part_prefetch),
    )
    attachment_prefetch = Prefetch(
        "attachments",
        queryset=DATSectionAttachment.objects.select_related("uploaded_by").order_by("-created_at", "-id"),
    )
    sections_qs = (
        dat.sections.order_by("order", "id")
        .select_related("metadata")
        .prefetch_related(sub_section_prefetch, attachment_prefetch)
    )
    if section_slug:
        sections_qs = sections_qs.filter(metadata__slug=section_slug)
    sections_list = list(sections_qs)
    if section_slug and not sections_list:
        return []
    if section_status_map is None or section_status_choices is None:
        status_map, status_choices = build_section_status_map(dat)
    else:
        status_map, status_choices = section_status_map, section_status_choices
    default_status_value = _default_status_value(status_choices)
    lock_message = section_lock_message(dat)
    entry_value_map: dict[str, object] = {}
    for section in sections_list:
        for sub_section in section.sub_sections.all():
            for entry in sub_section.parts.all():
                entry_value_map[entry.key] = entry.value
    try:
        participants = list(dat.participants.select_related("role", "user__business_group__responsible").all())
    except Exception:
        participants = []
    dat._participants_cache = participants  # type: ignore[attr-defined]
    section_responsibles_map: dict[str, list[dict[str, str]]] = {}
    try:
        section_responsibles = list(
            dat.section_responsibles.select_related("section__metadata", "user")
        )
    except Exception:
        section_responsibles = []
    for assignment in section_responsibles:
        assigned_section = getattr(assignment, "section", None)
        assigned_slug = getattr(assigned_section, "slug", None)
        assigned_user = getattr(assignment, "user", None)
        if not assigned_slug or assigned_user is None:
            continue
        if SECTION_FORCED_RESPONSIBLE_ROLE_SLUGS.get(str(assigned_slug)):
            continue
        section_responsibles_map.setdefault(str(assigned_slug), []).append(
            {
                "id": str(getattr(assigned_user, "id", "")),
                "display": format_user_display(assigned_user),
            }
        )
    if not section_responsibles:
        for section in sections_list:
            if section_responsibles_map.get(section.slug):
                continue
            inferred_user = _infer_section_responsible_user(section, participants)
            inferred_user_id = getattr(inferred_user, "id", None)
            if not inferred_user_id:
                continue
            section_responsibles_map[section.slug] = [
                {
                    "id": str(inferred_user_id),
                    "display": format_user_display(inferred_user),
                }
            ]
    validation_targets: list[DATSection] | None = None
    for section in sections_list:
        section_status = status_map.get(
            section.slug,
            {"has_status": False, "value": None, "label": None, "commentaire": ""},
        )
        is_locked = bool(lock_message)
        section_can_edit = False if section.slug == "validation" else section.can_user_edit(user)
        if is_locked:
            section_can_edit = False
        attachments_enabled = section_has_attachments(section.slug)
        attachments = list(section.attachments.all()) if attachments_enabled else []
        validation_allowed_sections: dict[str, bool] | None = None
        validation_reserve_allowed_sections: dict[str, bool] | None = None
        validation_reserve_clear_allowed_sections: dict[str, bool] | None = None
        if section.slug == "validation":
            if validation_targets is None:
                try:
                    validation_targets = list(
                        dat.sections.exclude(metadata__slug="validation")
                        .order_by("order", "id")
                        .prefetch_related("allowed_roles")
                    )
                except Exception:
                    validation_targets = []
            validation_allowed_sections = {}
            user_id = getattr(user, "id", None)
            for target in validation_targets:
                if not section_has_status(target.slug):
                    continue
                if is_locked:
                    continue
                if target.can_user_edit(user):
                    validation_allowed_sections[target.slug] = True
            if not validation_allowed_sections:
                validation_allowed_sections = None

            if validation_targets:
                validation_reserve_allowed_sections = {}
                validation_reserve_clear_allowed_sections = {}
                for target in validation_targets:
                    if not section_has_status(target.slug):
                        continue
                    if is_locked:
                        continue
                    if not target.can_user_edit(user):
                        continue
                    info = status_map.get(target.slug) or {}
                    reserve_message = str(info.get("reserve_message") or "").strip()
                    reserve_by_id = info.get("reserve_by_id")
                    if reserve_message and _user_ids_match(reserve_by_id, user_id):
                        validation_reserve_clear_allowed_sections[target.slug] = True
                    elif not reserve_message:
                        validation_reserve_allowed_sections[target.slug] = True
                if not validation_reserve_allowed_sections:
                    validation_reserve_allowed_sections = None
                if not validation_reserve_clear_allowed_sections:
                    validation_reserve_clear_allowed_sections = None
        parts_payload = []
        for sub_section in section.sub_sections.all():
            if sub_section_slug and sub_section.slug != sub_section_slug:
                continue
            entries = [entry for entry in sub_section.parts.all() if not should_lock_part(entry, entry_value_map)]
            if section.slug == "validation":
                for entry in entries:
                    if entry.key == "suivi_sections":
                        rows: list[dict[str, object]] = []
                        existing_row_map: dict[str, dict] = {}
                        try:
                            existing_rows = entry.value or []
                        except Exception:
                            existing_rows = []
                        if isinstance(existing_rows, list):
                            for existing in existing_rows:
                                if not isinstance(existing, dict):
                                    continue
                                slug = existing.get("section_slug")
                                if slug not in (None, ""):
                                    existing_row_map[str(slug)] = existing
                        if validation_targets is None:
                            validation_targets = []
                        for target in validation_targets:
                            if not section_has_status(target.slug):
                                continue
                            existing_row = existing_row_map.get(target.slug, {})
                            info = status_map.get(target.slug) or {}
                            rows.append(
                                {
                                    "section": target.title,
                                    "section_slug": target.slug,
                                    "statut": info.get("value") or default_status_value,
                                    "statut_responsable": existing_row.get("statut_responsable")
                                    or default_status_value,
                                    "reserve_message": str(existing_row.get("reserve_message") or "").strip(),
                                    "reserve_by_id": existing_row.get("reserve_by_id"),
                                    "reserve_by_display": str(existing_row.get("reserve_by_display") or "").strip(),
                                    "commentaire": info.get("commentaire") or "",
                                }
                            )
                        if existing_rows != rows:
                            entry.update_value(rows)
            parts_payload.append(
                {
                    "section_part": sub_section,
                    "entries": entries,
                    "has_drawio_table": part_has_drawio_table(entries),
                    "can_edit": False
                    if section.slug == "validation" or is_locked
                    else sub_section.can_user_edit(user),
                }
            )
        if sub_section_slug and not parts_payload:
            continue
        sections_payload.append(
            {
                "section": section,
                "parts": parts_payload,
                "section_responsibles": section_responsibles_map.get(section.slug, []),
                "can_edit": section_can_edit,
                "attachments_enabled": attachments_enabled,
                "attachments": attachments,
                "attachments_can_upload": bool(section_can_edit and attachments_enabled),
                "has_status": bool(section_status.get("has_status")) and not graph_approvals,
                "status": section_status,
                "status_locked": is_locked,
                "status_lock_message": lock_message,
                "can_update_status": bool(
                    not graph_approvals and section_status.get("has_status")
                    and user_can_update_section_status(dat, section, user)
                    and not is_locked
                ),
                "validation_allowed_sections": validation_allowed_sections,
                "validation_reserve_allowed_sections": validation_reserve_allowed_sections,
                "validation_reserve_clear_allowed_sections": validation_reserve_clear_allowed_sections,
                "status_choices": status_choices,
                "status_values": {
                    "default": default_status_value,
                    "blocked": SECTION_STATUS_BLOCKED_VALUE,
                    "validated": SECTION_STATUS_VALIDATED_VALUE,
                },
            }
        )
        if sub_section_slug:
            break
    return sections_payload


def build_validation_section_rows(
    dat: DAT,
    user,
    status_map: dict[str, dict],
    history_entries: list,
    reserve_history_entries: list,
    *,
    is_terminal: bool = False,
) -> list[dict[str, object]]:
    entry_prefetch = Prefetch(
        "entries",
        queryset=DATPartEntry.objects.select_related("payload").order_by("-updated_at", "-id"),
    )
    part_prefetch = Prefetch(
        "parts",
        queryset=DATPart.objects.order_by("order", "id").prefetch_related(entry_prefetch),
    )
    sub_section_prefetch = Prefetch(
        "sub_sections",
        queryset=DATSubSection.objects.order_by("order", "id").prefetch_related(part_prefetch),
    )
    sections = list(
        dat.sections.exclude(metadata__slug="validation")
        .select_related(
            "metadata",
            "responsible_assignment__user",
            "participant_assignment__user",
        )
        .prefetch_related("allowed_roles", sub_section_prefetch)
        .order_by("order", "id")
    )
    participants = list(
        dat.participants.select_related("role", "user__business_group__responsible")
    )
    for section in sections:
        section._allowed_role_ids_cache = {role.pk for role in section.allowed_roles.all()}
    responsible_users = _build_section_responsible_user_map(dat, sections, participants)

    latest_activity_by_section: dict[str, object] = {}
    for entry in history_entries:
        details = entry.details if isinstance(entry.details, dict) else {}
        section_details = details.get("section")
        slug = section_details.get("slug") if isinstance(section_details, dict) else None
        if slug:
            key = str(slug)
            current_activity = latest_activity_by_section.get(key)
            if current_activity is None or entry.performed_at > current_activity:
                latest_activity_by_section[key] = entry.performed_at
    for entry in reserve_history_entries:
        slug = getattr(entry, "section_slug", "")
        if slug:
            key = str(slug)
            current_activity = latest_activity_by_section.get(key)
            if current_activity is None or entry.reserved_at > current_activity:
                latest_activity_by_section[key] = entry.reserved_at

    rows = []
    user_id = getattr(user, "pk", None)
    for section in sections:
        if not section_has_status(section.slug):
            continue

        parts = [
            part
            for sub_section in section.sub_sections.all()
            for part in sub_section.parts.all()
        ]
        required_parts = [part for part in parts if part.required]
        measured_parts = required_parts or parts
        filled_count = sum(section_value_is_filled(part.value) for part in measured_parts)
        progress = round((filled_count / len(measured_parts)) * 100) if measured_parts else None
        progress_basis = "champs obligatoires" if required_parts else "champs renseignés"
        progress_detail = (
            f"{filled_count}/{len(measured_parts)} {progress_basis}"
            if measured_parts
            else "Aucun champ configuré"
        )

        info = status_map.get(section.slug) or {}
        status_value = info.get("value")
        if status_value == SECTION_STATUS_VALIDATED_VALUE:
            status_tone = "validated"
        elif status_value == SECTION_STATUS_BLOCKED_VALUE:
            status_tone = "blocked"
        elif info.get("has_status"):
            status_tone = "in-progress"
        else:
            status_tone = "neutral"

        section_responsible = responsible_users.get(section.slug)
        responsible_status_value = info.get("responsable_value")
        reserve_message = str(info.get("reserve_message") or "").strip()
        can_manage_section = bool(
            not is_terminal and not section_is_locked(None, dat=dat) and section.can_user_edit(user)
        )
        latest_candidates = [section.updated_at, latest_activity_by_section.get(section.slug)]
        for part in parts:
            latest_entry = part._get_current_entry()
            if latest_entry is not None:
                latest_candidates.append(latest_entry.updated_at)
        latest_activity = max((value for value in latest_candidates if value is not None), default=None)

        rows.append(
            {
                "slug": section.slug,
                "title": section.title or section.slug,
                "status_value": status_value,
                "status_label": info.get("label") or "Non renseigné",
                "status_tone": status_tone,
                "validated_value": SECTION_STATUS_VALIDATED_VALUE,
                "responsible_status_value": responsible_status_value,
                "responsible_status_label": info.get("responsable_label"),
                "responsible_display": format_user_display(section_responsible) or "Non affecté",
                "progress": progress,
                "progress_detail": progress_detail,
                "last_activity": latest_activity,
                "comment": str(info.get("commentaire") or "").strip(),
                "reserve_message": reserve_message,
                "reserve_by_display": str(info.get("reserve_by_display") or "").strip(),
                "can_validate_responsible": bool(
                    can_manage_section
                    and status_value == SECTION_STATUS_VALIDATED_VALUE
                    and responsible_status_value != SECTION_STATUS_VALIDATED_VALUE
                ),
                "can_create_reserve": bool(can_manage_section and not reserve_message),
                "can_clear_reserve": bool(
                    can_manage_section
                    and reserve_message
                    and user_id is not None
                    and str(info.get("reserve_by_id")) == str(user_id)
                ),
            }
        )
    return rows


def build_validation_workflow_steps(
    workflow_template: dict,
    workflow_node_statuses: dict[str, dict],
    section_status_map: dict[str, dict],
    *,
    dat_status_label: str = "",
) -> list[dict[str, object]]:
    steps = []
    for node in (workflow_template or {}).get("nodes") or ():
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("id") or "")
        scope = str(node.get("scope") or "display")
        status = workflow_node_statuses.get(node_id) or {}
        tone = str(status.get("tone") or "unknown")
        section_info = section_status_map.get(str(node.get("section") or "")) or {}

        if scope == "workflow":
            if tone == "validated":
                state_label = "Validé"
            elif tone == "blocked":
                state_label = dat_status_label or "Clôturé"
            elif tone == "review":
                state_label = "En attente de revue"
            else:
                state_label = "À venir"
        elif scope == "section":
            state_label = section_info.get("label") or {
                "validated": "Validée",
                "blocked": "Bloquée",
                "in_progress": "En cours",
            }.get(tone, "À venir")
        else:
            state_label = "Étape"

        steps.append(
            {
                "id": node_id,
                "title": str(node.get("title") or node_id),
                "description": str(status.get("message") or node.get("content") or ""),
                "scope": scope,
                "tone": tone,
                "state_label": state_label,
                "is_current": scope == "workflow" and tone == "review",
            }
        )
    return steps


def build_validation_traceability_entries(history_entries: list, reserve_history_entries: list):
    entries = [
        {
            "kind": "history",
            "entry": entry,
            "timestamp": entry.performed_at,
            "actor": entry.actor_name(),
        }
        for entry in history_entries
    ]
    entries.extend(
        {
            "kind": "reserve",
            "entry": entry,
            "timestamp": entry.reserved_at,
            "actor": entry.actor_name(),
        }
        for entry in reserve_history_entries
    )
    return sorted(entries, key=lambda item: (item["timestamp"], str(item["entry"].pk)), reverse=True)


def render_sub_section_snippet(dat: DAT, user, section_slug: str, sub_section_slug: str) -> str:
    payload = build_section_payload(dat, user, section_slug=section_slug, sub_section_slug=sub_section_slug)
    if not payload:
        return ""
    section_context = payload[0]
    parts = section_context.get("parts", [])
    if not parts:
        return ""
    part_context = parts[0]
    return render_to_string(
        "dat/partials/dat_sub_section_card.html",
        {
            "part": part_context,
            "container_section": section_context["section"],
            "dat": dat,
            "subsection_card": True,
        },
    )


def is_ajax_request(request) -> bool:
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def render_section_attachments_snippet(
    request,
    dat: DAT,
    section: DATSection,
    user,
    *,
    attachments_show_upload: bool,
) -> str:
    attachments_enabled = section_has_attachments(section.slug)
    attachments = []
    if attachments_enabled:
        attachments = list(
            DATSectionAttachment.objects.select_related("uploaded_by")
            .filter(section=section)
            .order_by("-created_at", "-id")
        )
    section_can_edit = False if section.slug == "validation" else section.can_user_edit(user)
    if section_is_locked(None, dat=dat):
        section_can_edit = False
    container = {
        "section": section,
        "attachments_enabled": attachments_enabled,
        "attachments": attachments,
        "attachments_can_upload": bool(section_can_edit and attachments_enabled),
    }
    context = {
        "container": container,
        "dat": dat,
        "attachments_show_upload": attachments_show_upload,
    }
    context.update(build_attachment_ui_context())
    return render_to_string("dat/partials/dat_section_attachments.html", context, request=request)


@login_required
@require_POST
def upload_section_attachment(request, dat_pk: int, section_slug: str):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    section = get_object_or_404(DATSection, dat=dat, metadata__slug=section_slug)
    if not section.can_user_edit(request.user):
        raise PermissionDenied
    is_ajax = is_ajax_request(request)
    redirect_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section={section.slug}#section-{section.slug}"
    if not section_has_attachments(section.slug):
        if is_ajax:
            return JsonResponse(
                {
                    "success": False,
                    "messages": ["Les pièces jointes sont désactivées pour cette section."],
                    "attachments_html": render_section_attachments_snippet(
                        request,
                        dat,
                        section,
                        request.user,
                        attachments_show_upload=True,
                    ),
                }
            )
        messages.error(request, "Les pièces jointes sont désactivées pour cette section.")
        return redirect(redirect_url)
    files = request.FILES.getlist("attachments")
    if not files:
        if is_ajax:
            return JsonResponse(
                {
                    "success": False,
                    "messages": ["Aucun fichier sélectionné."],
                    "attachments_html": render_section_attachments_snippet(
                        request,
                        dat,
                        section,
                        request.user,
                        attachments_show_upload=True,
                    ),
                }
            )
        messages.error(request, "Aucun fichier sélectionné.")
        return redirect(redirect_url)
    saved_count = 0
    message_list = []
    failure_states: list[dict[str, str]] = []
    for uploaded_file in files:
        try:
            create_section_attachment(section, uploaded_file, uploaded_by=request.user)
            saved_count += 1
        except AttachmentSecurityError as exc:
            state = str(getattr(exc, "failure_state", "") or "security_rejected")
            quarantine_path = str(getattr(exc, "quarantine_path", "") or "")
            error_msg = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
            if is_ajax:
                message_list.append(f"{uploaded_file.name}: {error_msg}")
                failure_payload = {"file": str(getattr(uploaded_file, "name", "") or ""), "state": state}
                if quarantine_path:
                    failure_payload["quarantine_path"] = quarantine_path
                failure_states.append(failure_payload)
            else:
                messages.error(request, f"{uploaded_file.name}: {error_msg}")
        except ValidationError as exc:
            error_msg = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
            if is_ajax:
                message_list.append(f"{uploaded_file.name}: {error_msg}")
            else:
                messages.error(request, f"{uploaded_file.name}: {error_msg}")
        except Exception:
            logger.exception("Erreur lors de l'upload de pièce jointe (dat=%s, section=%s).", dat.pk, section.slug)
            if is_ajax:
                message_list.append(f"{uploaded_file.name}: erreur lors de l'envoi du fichier.")
            else:
                messages.error(request, f"{uploaded_file.name}: erreur lors de l'envoi du fichier.")
    if saved_count:
        attachment_label = "pièce jointe ajoutée" if saved_count == 1 else "pièces jointes ajoutées"
        success_message = f"{saved_count} {attachment_label}."
        if is_ajax:
            message_list.append(success_message)
        else:
            messages.success(request, success_message)
    if is_ajax:
        return JsonResponse(
            {
                "success": bool(saved_count),
                "messages": message_list,
                "failure_states": failure_states,
                "attachments_html": render_section_attachments_snippet(
                    request,
                    dat,
                    section,
                    request.user,
                    attachments_show_upload=True,
                ),
            }
        )
    return redirect(redirect_url)


@login_required
def download_section_attachment(request, dat_pk: int, attachment_pk: int):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    attachment = get_object_or_404(
        DATSectionAttachment.objects.select_related("section__dat"),
        pk=attachment_pk,
        section__dat=dat,
    )
    storage = get_attachment_storage()
    try:
        file_handle = storage.open(attachment.storage_path, "rb")
    except FileNotFoundError:
        redirect_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section={attachment.section.slug}"
        messages.error(request, "Le fichier demandé est introuvable.")
        return redirect(redirect_url)
    download_name = build_download_filename(attachment.display_name, attachment.extension)
    response = FileResponse(
        file_handle,
        content_type=attachment.content_type or "application/octet-stream",
        as_attachment=True,
        filename=download_name,
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_POST
def remove_section_attachment(request, dat_pk: int, attachment_pk: int):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    attachment = get_object_or_404(
        DATSectionAttachment.objects.select_related("section__dat"),
        pk=attachment_pk,
        section__dat=dat,
    )
    if not attachment.section.can_user_edit(request.user):
        raise PermissionDenied
    is_ajax = is_ajax_request(request)
    redirect_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section={attachment.section.slug}#section-{attachment.section.slug}"
    try:
        delete_section_attachment_file(attachment)
    except Exception:
        logger.exception("Erreur lors de la suppression de piece jointe (id=%s).", attachment.pk)
        if is_ajax:
            return JsonResponse(
                {
                    "success": False,
                    "messages": ["Impossible de supprimer la pièce jointe."],
                    "attachments_html": render_section_attachments_snippet(
                        request,
                        dat,
                        attachment.section,
                        request.user,
                        attachments_show_upload=True,
                    ),
                }
            )
        messages.error(request, "Impossible de supprimer la pièce jointe.")
        return redirect(redirect_url)
    if is_ajax:
        return JsonResponse(
                {
                    "success": True,
                    "messages": ["Pièce jointe supprimée."],
                "attachments_html": render_section_attachments_snippet(
                    request,
                    dat,
                    attachment.section,
                    request.user,
                    attachments_show_upload=True,
                ),
            }
        )
    messages.success(request, "Pièce jointe supprimée.")
    return redirect(redirect_url)


@login_required
@require_POST
def update_overview_section_responsibles(request, pk: int):
    from workflows.graph_engine import content_mutation

    base_queryset = filter_dat_queryset_for_user(
        DAT.objects.prefetch_related(
            "participants__role",
            "participants__user",
            "sections__metadata",
            "sections__allowed_roles",
            "dat_admins",
        ),
        request.user,
    )
    dat = get_object_or_404(base_queryset, pk=pk)
    sync_dat_sections_if_needed(dat)
    if not can_edit_section_responsibles(dat, request.user):
        raise PermissionDenied

    editor_context = build_section_responsible_editor(dat, request.user)
    rows = editor_context.get("rows", [])
    if not rows:
        messages.info(request, "Aucun responsable de section n'est configurable pour ce DAT.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    UserModel = get_user_model()
    section_map = {row["section_slug"]: row for row in rows}
    cleaned_assignments: dict[str, object | None] = {}
    admin_assignments: dict[str, bool] = {}
    validation_errors: list[str] = []
    for row in rows:
        field_name = row["field_name"]
        admin_field_name = row.get("admin_field_name")
        section_slug = row["section_slug"]
        if not row.get("has_options"):
            continue
        raw_value = str(request.POST.get(field_name, "") or "").strip()
        if not raw_value:
            cleaned_assignments[section_slug] = None
            admin_assignments[section_slug] = False
            continue
        allowed_option_ids = {option["id"] for option in row.get("options", [])}
        if raw_value not in allowed_option_ids:
            validation_errors.append(
                f"Utilisateur invalide pour la section {row['section_title']}."
            )
            continue
        candidate = UserModel.objects.filter(pk=raw_value).first()
        if candidate is None:
            validation_errors.append(
                f"Utilisateur introuvable pour la section {row['section_title']}."
            )
            continue
        cleaned_assignments[section_slug] = candidate
        if admin_field_name:
            admin_assignments[section_slug] = request.POST.get(admin_field_name) == "1"

    if validation_errors:
        for error_message in validation_errors:
            messages.error(request, error_message)
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    try:
        with transaction.atomic(), content_mutation(dat.pk, require_referent_gate=True):
            existing_assignments = {
                assignment.section.slug: assignment
                for assignment in dat.section_responsibles.select_related("section__metadata", "user")
            }
            sections_by_slug = {
                section.slug: section
                for section in dat.sections.select_related("metadata").all()
            }
            dat_admin_user_ids = set(dat.dat_admins.values_list("user_id", flat=True))
            for section_slug, target_user in cleaned_assignments.items():
                row = section_map.get(section_slug)
                if row is None:
                    continue
                section = sections_by_slug.get(section_slug)
                if section is None:
                    continue
                existing = existing_assignments.get(section_slug)
                if target_user is None:
                    if existing is not None:
                        existing.delete()
                    admin_assignments[section_slug] = False
                    continue
                if existing is not None:
                    if existing.user_id != getattr(target_user, "id", None):
                        existing.user = target_user
                        existing.save(update_fields=["user", "updated_at"])
                else:
                    DATSectionResponsible.objects.create(
                        dat=dat,
                        section=section,
                        user=target_user,
                    )
                target_user_id = getattr(target_user, "id", None)
                if target_user_id is None:
                    continue
                if admin_assignments.get(section_slug):
                    DATAdmin.objects.get_or_create(dat=dat, user=target_user)
                    dat_admin_user_ids.add(int(target_user_id))
                elif (
                    int(target_user_id) in dat_admin_user_ids
                    and (not dat.owner_id or int(target_user_id) != int(dat.owner_id))
                ):
                    DATAdmin.objects.filter(dat=dat, user_id=target_user_id).delete()
                    dat_admin_user_ids.discard(int(target_user_id))
            selected_user_ids = {
                getattr(user, "id", None)
                for user in cleaned_assignments.values()
                if user is not None
            }
            selected_user_ids = {int(user_id) for user_id in selected_user_ids if user_id is not None}
            if selected_user_ids:
                dat.participants.filter(user_id__in=selected_user_ids).exclude(
                    participant_type=DATParticipantType.RESPONSABLE
                ).update(participant_type=DATParticipantType.RESPONSABLE)
    except IntegrityError:
        messages.error(request, "Impossible d'enregistrer les responsables (conflit d'affectation).")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    messages.success(request, "Responsables des sections mis à jour.")
    return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")


@login_required
@require_POST
def update_overview_section_participants(request, pk: int):
    base_queryset = filter_dat_queryset_for_user(
        DAT.objects.prefetch_related(
            "participants__role",
            "participants__user",
            "sections__metadata",
            "sections__allowed_roles",
            "section_responsibles__user",
            "section_participants__user",
            "dat_admins",
        ),
        request.user,
    )
    dat = get_object_or_404(base_queryset, pk=pk)
    sync_dat_sections_if_needed(dat)

    editor_context = build_section_participant_editor(dat, request.user)
    rows = editor_context.get("rows", [])
    if not rows:
        messages.info(request, "Aucun participant de section n'est configurable pour ce DAT.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    UserModel = get_user_model()
    cleaned_assignments: dict[str, object | None] = {}
    validation_errors: list[str] = []

    for row in rows:
        section_slug = row["section_slug"]
        if not row.get("can_edit"):
            continue
        field_name = row["field_name"]
        raw_value = str(request.POST.get(field_name, "") or "").strip()
        if not raw_value:
            cleaned_assignments[section_slug] = None
            continue
        allowed_option_ids = {option["id"] for option in row.get("options", [])}
        if raw_value not in allowed_option_ids:
            validation_errors.append(f"Utilisateur invalide pour la section {row['section_title']}.")
            continue
        candidate = UserModel.objects.filter(pk=raw_value).first()
        if candidate is None:
            validation_errors.append(f"Utilisateur introuvable pour la section {row['section_title']}.")
            continue
        cleaned_assignments[section_slug] = candidate

    if validation_errors:
        for error_message in validation_errors:
            messages.error(request, error_message)
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    existing_assignments = {
        assignment.section.slug: assignment
        for assignment in dat.section_participants.select_related("section", "user")
    }
    sections_by_slug = {
        section.slug: section
        for section in dat.sections.select_related("metadata").all()
    }

    try:
        with transaction.atomic():
            for section_slug, target_user in cleaned_assignments.items():
                section = sections_by_slug.get(section_slug)
                if section is None:
                    continue
                existing = existing_assignments.get(section_slug)
                if target_user is None:
                    if existing is not None:
                        existing.delete()
                    continue
                if existing is not None:
                    if existing.user_id != getattr(target_user, "id", None):
                        existing.user = target_user
                        existing.save(update_fields=["user", "updated_at"])
                else:
                    DATSectionParticipant.objects.create(
                        dat=dat,
                        section=section,
                        user=target_user,
                    )
    except IntegrityError:
        messages.error(request, "Impossible d'enregistrer les participants (conflit d'affectation).")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    messages.success(request, "Participants des sections mis à jour.")
    return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")


@login_required
@require_POST
def add_dat_admin_from_overview(request, pk: int):
    base_queryset = filter_dat_queryset_for_user(
        DAT.objects.prefetch_related(
            "participants__user",
            "section_responsibles__user",
            "dat_admins__user",
        ),
        request.user,
    )
    dat = get_object_or_404(base_queryset, pk=pk)
    if not can_edit_section_responsibles(dat, request.user):
        raise PermissionDenied

    raw_user_id = str(request.POST.get("user_id", "") or "").strip()
    if not raw_user_id:
        messages.error(request, "Sélectionnez un utilisateur à promouvoir en admin DAT.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    editor = build_dat_admin_editor(dat, request.user)
    allowed_user_ids = {option["id"] for option in editor.get("candidate_options", [])}
    if raw_user_id not in allowed_user_ids:
        messages.error(request, "Utilisateur invalide pour la promotion en admin DAT.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    UserModel = get_user_model()
    candidate = UserModel.objects.filter(pk=raw_user_id).first()
    if candidate is None:
        messages.error(request, "Utilisateur introuvable.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    DATAdmin.objects.get_or_create(dat=dat, user=candidate)
    messages.success(request, f"{format_user_display(candidate)} est désormais admin DAT.")
    return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")


@login_required
@require_POST
def remove_dat_admin_from_overview(request, pk: int, user_id: str):
    base_queryset = filter_dat_queryset_for_user(
        DAT.objects.prefetch_related("dat_admins__user"),
        request.user,
    )
    dat = get_object_or_404(base_queryset, pk=pk)
    if not can_edit_section_responsibles(dat, request.user):
        raise PermissionDenied

    UserModel = get_user_model()
    target_user = UserModel.objects.filter(pk=user_id).first()
    if target_user is None:
        messages.error(request, "Utilisateur introuvable.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    target_user_id = getattr(target_user, "id", None)
    if dat.owner_id and target_user_id and int(dat.owner_id) == int(target_user_id):
        messages.error(request, "Le propriétaire du DAT ne peut pas être retiré des admins DAT.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")

    deleted_count, _deleted = DATAdmin.objects.filter(dat=dat, user_id=target_user_id).delete()
    if deleted_count:
        messages.success(request, f"{format_user_display(target_user)} n'est plus admin DAT.")
    else:
        messages.info(request, "Cet utilisateur n'était pas admin DAT.")
    return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=informations-generales")


@login_required
@require_POST
def update_section_status(request, dat_pk: int, section_slug: str):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    section = get_object_or_404(DATSection, dat=dat, metadata__slug=section_slug)
    if sync_dat_sections_if_needed(dat):
        section = get_object_or_404(DATSection, dat=dat, metadata__slug=section_slug)
    if not section_has_status(section.slug):
        raise Http404("Section sans statut.")
    if not user_can_update_section_status(dat, section, request.user):
        raise PermissionDenied
    status_map, status_choices = build_section_status_map(dat)
    current_info = status_map.get(section.slug, {})
    new_status = request.POST.get("status")
    valid_statuses = set(status_choices.keys())
    submitted_comment = (request.POST.get("commentaire") or "").strip()
    redirect_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section={section.slug}#section-{section.slug}"
    if not new_status or new_status not in valid_statuses:
        messages.error(request, "Statut invalide pour cette section.")
        return redirect(redirect_url)
    if new_status == SECTION_STATUS_BLOCKED_VALUE and not submitted_comment:
        messages.error(request, "Un commentaire est obligatoire pour bloquer une section.")
        return redirect(redirect_url)
    if new_status == current_info.get("value"):
        messages.info(request, "Le statut de la section est déjà à jour.")
        return redirect(redirect_url)
    status_part = _find_section_status_part(dat)
    if status_part is None:
        messages.error(request, "Impossible de mettre à jour le statut de cette section.")
        return redirect(redirect_url)
    default_status = _default_status_value(status_choices)
    try:
        raw_rows = status_part.value or []
    except Exception:
        raw_rows = []
    existing_row_map: dict[str, dict] = {}
    if isinstance(raw_rows, list):
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            slug = row.get("section_slug")
            if slug not in (None, ""):
                existing_row_map[str(slug)] = row
    sections = list(dat.sections.order_by("order", "id").select_related("metadata"))
    updated_rows = []
    validated_value = SECTION_STATUS_VALIDATED_VALUE
    confirm_reset = request.POST.get("confirm_responsable_reset") == "1"
    current_row_for_section = existing_row_map.get(section.slug, {})
    current_responsable_value = current_row_for_section.get("statut_responsable") or default_status
    target_reserve_message = str(current_row_for_section.get("reserve_message") or "").strip()
    target_reserve_by_id = current_row_for_section.get("reserve_by_id")
    reserve_message = target_reserve_message
    reserve_by_id = target_reserve_by_id
    if (
        current_info.get("value") == validated_value
        and new_status != validated_value
        and current_responsable_value == validated_value
        and not confirm_reset
    ):
        messages.error(
            request,
            "Cette section a une validation responsable. Confirmez la dévalidation pour la réinitialiser.",
        )
        return redirect(redirect_url)
    for item in sections:
        if not section_has_status(item.slug):
            continue
        existing = status_map.get(item.slug, {})
        comment = existing.get("commentaire", "")
        status_value = existing.get("value") or default_status
        if item.slug == section.slug:
            status_value = new_status
            if new_status == SECTION_STATUS_BLOCKED_VALUE:
                comment = submitted_comment
            else:
                comment = ""
        existing_row = existing_row_map.get(item.slug, {})
        responsable_value = existing_row.get("statut_responsable") or default_status
        if item.slug == section.slug and current_responsable_value == validated_value and new_status != validated_value:
            responsable_value = default_status
        reserve_message = str(existing_row.get("reserve_message") or "").strip()
        reserve_by_id = existing_row.get("reserve_by_id")
        reserve_by_display = str(existing_row.get("reserve_by_display") or "").strip()
        if not reserve_message:
            reserve_by_id = None
            reserve_by_display = ""
        updated_rows.append(
            {
                "section": item.title,
                "section_slug": item.slug,
                "statut": status_value,
                "statut_responsable": responsable_value,
                "reserve_message": reserve_message,
                "reserve_by_id": reserve_by_id,
                "reserve_by_display": reserve_by_display,
                "commentaire": comment or "",
            }
        )
    status_part.update_value(updated_rows)
    target_label = status_choices.get(new_status, new_status)
    refresh_dat_status(dat, actor=request.user, force_in_progress=True)
    status_from_label = status_choices.get(current_info.get("value"), current_info.get("value"))
    status_to_label = status_choices.get(new_status, new_status)
    action_label = "Mise à jour"
    if new_status == SECTION_STATUS_VALIDATED_VALUE:
        action_label = "Validation"
    elif new_status == SECTION_STATUS_BLOCKED_VALUE:
        action_label = "Blocage"
    elif current_info.get("value") == SECTION_STATUS_VALIDATED_VALUE and new_status != SECTION_STATUS_VALIDATED_VALUE:
        action_label = "Dévalidation"
    _dispatch_section_status_notification(
        dat=dat,
        section=section,
        actor=request.user,
        status_from=status_from_label,
        status_to=status_to_label,
        status_kind="assignee",
        message=f"{action_label} du statut de section.",
        target_url=redirect_url,
    )
    if new_status == validated_value and target_reserve_message and target_reserve_by_id:
        if not _user_ids_match(target_reserve_by_id, getattr(request.user, "id", None)):
            reserve_user = get_user_model().objects.filter(pk=target_reserve_by_id).first()
            if reserve_user:
                validator_display = format_user_display(request.user)
                target_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section={section.slug}#section-{section.slug}"
                create_user_notification(
                    reserve_user,
                    title="Réserve à lever",
                    message=(
                        f"{validator_display} a validé la section « {section.title} ».\n\n"
                        f"Message de réserve : {target_reserve_message}\n\n"
                        "Vous pouvez lever la réserve si tout est conforme."
                    ),
                    level="info",
                    dat=dat,
                    target_url=target_url,
                    created_by=request.user,
                    created_by_display=validator_display,
                    extra_data={
                        "section_slug": section.slug,
                        "section_title": section.title,
                        "reserve_message": target_reserve_message,
                    },
                )
    messages.success(request, f"Statut mis à jour : {target_label}.")
    return redirect(redirect_url)


@login_required
@require_POST
def update_section_responsible_status(request, dat_pk: int, section_slug: str):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    section = get_object_or_404(DATSection, dat=dat, metadata__slug=section_slug)
    sync_dat_sections_if_needed(dat)
    if not section_has_status(section.slug):
        raise Http404("Section sans statut.")
    try:
        participants = list(dat.participants.select_related("user__business_group__responsible").all())
    except Exception:
        participants = []
    dat._participants_cache = participants  # type: ignore[attr-defined]
    if not section.can_user_edit(request.user):
        raise PermissionDenied

    status_map, status_choices = build_section_status_map(dat)
    section_info = status_map.get(section.slug) or {}
    if section_info.get("value") != SECTION_STATUS_VALIDATED_VALUE:
        messages.error(request, "La section doit être validée avant validation responsable.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section={section.slug}#section-{section.slug}")
    new_status = request.POST.get("status")
    valid_statuses = set(status_choices.keys())
    redirect_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation"
    if not new_status or new_status not in valid_statuses:
        messages.error(request, "Statut invalide pour cette section.")
        return redirect(redirect_url)

    status_part = _find_section_status_part(dat)
    if status_part is None:
        messages.error(request, "Impossible de mettre à jour le statut de cette section.")
        return redirect(redirect_url)
    default_status = _default_status_value(status_choices)
    try:
        raw_rows = status_part.value or []
    except Exception:
        raw_rows = []
    existing_row_map: dict[str, dict] = {}
    if isinstance(raw_rows, list):
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            slug = row.get("section_slug")
            if slug not in (None, ""):
                existing_row_map[str(slug)] = row
            label = row.get("section")
            if label not in (None, "") and str(label) not in existing_row_map:
                existing_row_map[str(label)] = row
    current_row = existing_row_map.get(section.slug) or existing_row_map.get(section.title) or {}
    current_value = current_row.get("statut_responsable") or default_status
    if current_value == SECTION_STATUS_VALIDATED_VALUE and new_status != current_value:
        messages.error(request, "Cette validation est déjà faite et ne peut plus changer de statut.")
        return redirect(redirect_url)
    if new_status == current_value:
        messages.info(request, "Le statut de validation est déjà à jour.")
        return redirect(redirect_url)

    sections = list(dat.sections.order_by("order", "id").select_related("metadata"))
    updated_rows: list[dict[str, object]] = []
    for item in sections:
        if not section_has_status(item.slug):
            continue
        existing = existing_row_map.get(item.slug) or existing_row_map.get(item.title) or {}
        assignee_value = existing.get("statut") or (status_map.get(item.slug) or {}).get("value") or default_status
        comment = existing.get("commentaire") or (status_map.get(item.slug) or {}).get("commentaire") or ""
        manager_value = existing.get("statut_responsable") or default_status
        if item.slug == section.slug:
            manager_value = new_status
        reserve_message = str(existing.get("reserve_message") or "").strip()
        reserve_by_id = existing.get("reserve_by_id")
        reserve_by_display = str(existing.get("reserve_by_display") or "").strip()
        if not reserve_message:
            reserve_by_id = None
            reserve_by_display = ""
        updated_rows.append(
            {
                "section": item.title,
                "section_slug": item.slug,
                "statut": assignee_value,
                "statut_responsable": manager_value,
                "reserve_message": reserve_message,
                "reserve_by_id": reserve_by_id,
                "reserve_by_display": reserve_by_display,
                "commentaire": comment,
            }
        )
    status_part.update_value(updated_rows)
    actor = request.user if getattr(request.user, "is_authenticated", False) else None
    DATHistory.objects.create(
        dat=dat,
        action=DATHistoryAction.RESPONSIBLE_VALIDATION,
        performed_by=actor,
        performed_by_display=format_user_display(actor),
        details={
            "section": {"slug": section.slug, "title": section.title},
            "from": status_choices.get(current_value, current_value),
            "to": status_choices.get(new_status, new_status),
        },
    )
    refresh_dat_status(dat, actor=request.user)
    _dispatch_section_status_notification(
        dat=dat,
        section=section,
        actor=request.user,
        status_from=status_choices.get(current_value, current_value),
        status_to=status_choices.get(new_status, new_status),
        status_kind="responsible",
        message="Validation responsable mise à jour.",
        target_url=f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation",
    )
    target_label = status_choices.get(new_status, new_status)
    messages.success(request, f"Validation responsable mise à jour : {target_label}.")
    return redirect(redirect_url)


@login_required
@require_POST
def update_section_reserve(request, dat_pk: int, section_slug: str):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    section = get_object_or_404(DATSection, dat=dat, metadata__slug=section_slug)
    sync_dat_sections_if_needed(dat)
    if section.slug == "validation" or not section_has_status(section.slug):
        raise Http404("Section sans statut.")
    reserve_message = (request.POST.get("reserve_message") or "").strip()
    if not reserve_message:
        messages.error(request, "Un message est obligatoire pour mettre une réserve.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation")

    if not section.can_user_edit(request.user):
        raise PermissionDenied
    try:
        participants = list(dat.participants.select_related("role", "user__business_group__responsible").all())
    except Exception:
        participants = []
    user_id = getattr(request.user, "id", None)

    status_map, status_choices = build_section_status_map(dat)
    status_part = _find_section_status_part(dat)
    if status_part is None:
        messages.error(request, "Impossible de mettre une réserve sur cette section.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation")
    default_status = _default_status_value(status_choices)
    try:
        raw_rows = status_part.value or []
    except Exception:
        raw_rows = []
    existing_row_map: dict[str, dict] = {}
    if isinstance(raw_rows, list):
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            slug = row.get("section_slug")
            if slug not in (None, ""):
                existing_row_map[str(slug)] = row
            label = row.get("section")
            if label not in (None, "") and str(label) not in existing_row_map:
                existing_row_map[str(label)] = row
    current_row = existing_row_map.get(section.slug) or existing_row_map.get(section.title) or {}
    existing_reserve_message = str(current_row.get("reserve_message") or "").strip()
    existing_reserve_by_id = current_row.get("reserve_by_id")
    if existing_reserve_message and not _user_ids_match(existing_reserve_by_id, user_id):
        raise PermissionDenied

    reserve_by_display = format_user_display(request.user)
    sections = list(dat.sections.order_by("order", "id").select_related("metadata"))
    updated_rows: list[dict[str, object]] = []
    for item in sections:
        if not section_has_status(item.slug):
            continue
        existing = existing_row_map.get(item.slug) or existing_row_map.get(item.title) or {}
        info = status_map.get(item.slug) or {}
        assignee_value = existing.get("statut") or info.get("value") or default_status
        responsable_value = existing.get("statut_responsable") or info.get("responsable_value") or default_status
        comment = existing.get("commentaire") or info.get("commentaire") or ""
        reserve_msg = str(existing.get("reserve_message") or "").strip()
        reserve_by_id = existing.get("reserve_by_id")
        reserve_by_display_existing = str(existing.get("reserve_by_display") or "").strip()
        if item.slug == section.slug:
            assignee_value = default_status
            responsable_value = default_status
            reserve_msg = reserve_message
            reserve_by_id = user_id
            reserve_by_display_existing = reserve_by_display
        if not reserve_msg:
            reserve_by_id = None
            reserve_by_display_existing = ""
        updated_rows.append(
            {
                "section": item.title,
                "section_slug": item.slug,
                "statut": assignee_value,
                "statut_responsable": responsable_value,
                "reserve_message": reserve_msg,
                "reserve_by_id": reserve_by_id,
                "reserve_by_display": reserve_by_display_existing,
                "commentaire": comment,
            }
        )
    status_part.update_value(updated_rows)
    refresh_dat_status(dat, actor=request.user, force_in_progress=True)
    _dispatch_section_status_notification(
        dat=dat,
        section=section,
        actor=request.user,
        status_from=None,
        status_to="Réserve",
        status_kind="reserve",
        message=f"Réserve posée : {reserve_message}",
        target_url=f"{reverse('dat:my_detail', args=[dat.pk])}?section={section.slug}#section-{section.slug}",
    )
    DATReserveHistory.objects.create(
        dat=dat,
        section_slug=section.slug,
        section_title=section.title,
        action=DATReserveHistoryAction.SET,
        reserve_message=reserve_message,
        reserved_by=request.user if getattr(request.user, "is_authenticated", False) else None,
        reserved_by_display=reserve_by_display,
    )

    try:
        allowed_role_ids = set(section.allowed_roles.values_list("pk", flat=True))
    except Exception:
        allowed_role_ids = set()
    recipients = []
    seen_user_ids: set[int] = set()
    for participant in participants:
        if getattr(participant, "role_id", None) not in allowed_role_ids:
            continue
        recipient = getattr(participant, "user", None)
        recipient_id = getattr(recipient, "id", None)
        if recipient_id and recipient_id not in seen_user_ids:
            seen_user_ids.add(int(recipient_id))
            recipients.append(recipient)
        group = getattr(recipient, "business_group", None) if recipient is not None else None
        responsible = getattr(group, "responsible", None) if group is not None else None
        responsible_id = getattr(responsible, "id", None)
        if responsible_id and responsible_id not in seen_user_ids:
            seen_user_ids.add(int(responsible_id))
            recipients.append(responsible)
    target_url = f"{reverse('dat:my_detail', args=[dat.pk])}?section={section.slug}#section-{section.slug}"
    for recipient in recipients:
        if getattr(recipient, "id", None) == getattr(request.user, "id", None):
            continue
        create_user_notification(
            recipient,
            title="Réserve sur votre section",
            message=(
                f"{reserve_by_display} a mis une réserve sur la section « {section.title} ».\n\n"
                f"Message : {reserve_message}\n\n"
                "Votre section attend des modifications."
            ),
            level="warning",
            dat=dat,
            target_url=target_url,
            created_by=request.user,
            created_by_display=reserve_by_display,
            extra_data={"section_slug": section.slug, "section_title": section.title, "reserve_message": reserve_message},
        )
    messages.success(request, "Réserve enregistrée et notification envoyée.")
    return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation")


@login_required
@require_POST
def clear_section_reserve(request, dat_pk: int, section_slug: str):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    section = get_object_or_404(DATSection, dat=dat, metadata__slug=section_slug)
    sync_dat_sections_if_needed(dat)
    if section.slug == "validation" or not section_has_status(section.slug):
        raise Http404("Section sans statut.")

    status_part = _find_section_status_part(dat)
    if status_part is None:
        messages.error(request, "Impossible de lever la réserve sur cette section.")
        return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation")
    status_map, status_choices = build_section_status_map(dat)
    default_status = _default_status_value(status_choices)
    try:
        raw_rows = status_part.value or []
    except Exception:
        raw_rows = []
    existing_row_map: dict[str, dict] = {}
    if isinstance(raw_rows, list):
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            slug = row.get("section_slug")
            if slug not in (None, ""):
                existing_row_map[str(slug)] = row
            label = row.get("section")
            if label not in (None, "") and str(label) not in existing_row_map:
                existing_row_map[str(label)] = row
    current_row = existing_row_map.get(section.slug) or existing_row_map.get(section.title) or {}
    reserve_by_id = current_row.get("reserve_by_id")
    current_reserve_message = str(current_row.get("reserve_message") or "").strip()
    if not section.can_user_edit(request.user):
        raise PermissionDenied
    if not _user_ids_match(reserve_by_id, getattr(request.user, "id", None)):
        raise PermissionDenied

    sections = list(dat.sections.order_by("order", "id").select_related("metadata"))
    updated_rows: list[dict[str, object]] = []
    for item in sections:
        if not section_has_status(item.slug):
            continue
        existing = existing_row_map.get(item.slug) or existing_row_map.get(item.title) or {}
        info = status_map.get(item.slug) or {}
        assignee_value = existing.get("statut") or info.get("value") or default_status
        responsable_value = existing.get("statut_responsable") or info.get("responsable_value") or default_status
        comment = existing.get("commentaire") or info.get("commentaire") or ""
        reserve_msg = str(existing.get("reserve_message") or "").strip()
        reserve_by_id_existing = existing.get("reserve_by_id")
        reserve_by_display_existing = str(existing.get("reserve_by_display") or "").strip()
        if item.slug == section.slug:
            reserve_msg = ""
            reserve_by_id_existing = None
            reserve_by_display_existing = ""
        if not reserve_msg:
            reserve_by_id_existing = None
            reserve_by_display_existing = ""
        updated_rows.append(
            {
                "section": item.title,
                "section_slug": item.slug,
                "statut": assignee_value,
                "statut_responsable": responsable_value,
                "reserve_message": reserve_msg,
                "reserve_by_id": reserve_by_id_existing,
                "reserve_by_display": reserve_by_display_existing,
                "commentaire": comment,
            }
        )
    status_part.update_value(updated_rows)
    DATReserveHistory.objects.create(
        dat=dat,
        section_slug=section.slug,
        section_title=section.title,
        action=DATReserveHistoryAction.CLEARED,
        reserve_message=current_reserve_message,
        reserved_by=request.user if getattr(request.user, "is_authenticated", False) else None,
        reserved_by_display=format_user_display(request.user),
    )
    messages.success(request, "Réserve levée.")
    return redirect(f"{reverse('dat:my_detail', args=[dat.pk])}?section=validation#section-validation")


@login_required
@require_POST
def submit_validation_decision(request, pk: int):
    base_queryset = filter_dat_queryset_for_user(
        DAT.objects.select_related("application", "owner").prefetch_related("participants__role"),
        request.user,
    )
    dat = get_object_or_404(base_queryset, pk=pk)
    if not workflow_has_capability(dat, "reviewable"):
        messages.error(request, "Ce DAT n'est pas en attente de revue.")
        return redirect(reverse("dat:my_detail", args=[dat.pk]))

    decision_value = request.POST.get("decision")
    event_by_decision = {
        DATStatus.VALIDER: "approve",
        DATStatus.REFUSE: "reject",
        DATStatus.RESERVE: "request_changes",
    }
    allowed_events = {"approve", "reject", "request_changes"}
    event = decision_value if decision_value in allowed_events else event_by_decision.get(decision_value)
    if event is None:
        messages.error(request, "Décision de validation invalide.")
        return redirect(reverse("dat:my_detail", args=[dat.pk]))

    status_map, status_choices = build_section_status_map(dat)
    try:
        transition_workflow(
            dat,
            event,
            request.user,
            context={"status_map": status_map, "status_choices": status_choices},
            metadata={"decision": decision_value},
        )
    except WorkflowPermissionDenied as exc:
        raise PermissionDenied from exc
    except WorkflowTransitionUnavailable:
        messages.error(request, "Cette décision n'est plus disponible pour ce DAT.")
        return redirect(reverse("dat:my_detail", args=[dat.pk]))

    label = workflow_state_label(dat)
    if workflow_has_capability(dat, "terminal"):
        messages.success(request, f"Le DAT est maintenant clôturé ({label}).")
    else:
        messages.success(request, f"Le DAT est placé en réserve ({label}). Les sections sont à nouveau éditables.")

    return redirect(reverse("dat:my_detail", args=[dat.pk]))


def user_can_progress_dat(dat: DAT, user) -> bool:
    # Manual progression is disabled; status changes are automatic or handled via the validation section.
    return False


class BaseSecuredViewSet(LoginRequiredMixin, ModelViewSet):
    list_view_class = ModuleAwareListView
    delete_view_class = FrenchDeleteView
    def has_view_permission(self, request, obj=None):
        return request.user.is_authenticated

    def _can_mutate(self, request):
        return user_can_manage_dat(request.user)

    def _can_add(self, request):
        return self._can_mutate(request)

    def has_add_permission(self, request):
        return self._can_add(request)

    def has_change_permission(self, request, obj=None):
        return self._can_mutate(request)

    def has_delete_permission(self, request, obj=None):
        return self._can_mutate(request)


class DATFormViewMixin:
    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        try:
            return super().form_valid(form)
        except DATReferenceError as exc:
            form.add_error("reference", exc)
            return self.form_invalid(form)


class DATCreateView(DATFormViewMixin, ModuleContextMixin, CreateModelView):
    template_name = "dat/dat_form.html"
    success_url = reverse_lazy("dat:my_list")

    def dispatch(self, request, *args, **kwargs):
        if not user_can_create_dat_entities(request.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def message_user(self):
        messages.success(self.request, "Le DAT a été créé avec succès.")

    def form_invalid(self, form):
        # Turbo may stay active after a visit from a Viewflow page, without its
        # X-Request-Framework header. Validation errors must not return HTTP 200.
        response = super().form_invalid(form)
        response.status_code = 422
        return response

    def get_success_url(self):
        if user_can_manage_dat(self.request.user):
            return reverse("dat:admin_list")
        return super().get_success_url()


class DATUpdateView(DATFormViewMixin, FrenchUpdateMessageMixin, ModuleContextMixin, UpdateModelView):
    template_name = "dat/dat_form.html"


class DATDetailView(LoginRequiredMixin, ModuleContextMixin, DetailModelView):
    model = DAT
    template_name = "dat/dat_detail.html"

    def has_view_permission(self, request, obj=None):
        return bool(getattr(request.user, "is_authenticated", False))

    def get_queryset(self):
        base_queryset = (
            DAT.objects.select_related(
                "application",
                "application__business_direction",
                "business_direction",
                "owner",
            )
            .prefetch_related(
                HISTORY_ENTRIES_PREFETCH,
                RESERVE_HISTORY_ENTRIES_PREFETCH,
                "participants__role",
                "participants__user",
            )
        )
        return filter_dat_queryset_for_user(base_queryset, self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        section_status_map, section_status_choices = build_section_status_map(self.object)
        try:
            from dat_viewflow.services import ensure_dat_viewflow_process
            from dat_viewflow.config import build_dat_viewflow_template

            context["viewflow_process"] = ensure_dat_viewflow_process(self.object)
            context["viewflow_workflow_template"] = build_dat_viewflow_template(
                self.object,
                context["viewflow_process"],
            )
        except Exception:
            context["viewflow_process"] = None
            context["viewflow_workflow_template"] = {"layout": {"height": 300, "padding": 36}, "nodes": []}
        context["history_entries"] = get_dat_history_entries(self.object)
        context["history_actions"] = DATHistoryAction
        context["reserve_history_entries"] = get_dat_reserve_history_entries(self.object)
        context["reserve_validation_history_entries"] = build_dat_reserve_validation_history(self.object)
        context["dat_history_user_choices"] = build_dat_history_user_choices(self.object)
        context["participant_overview"] = build_participant_overview(self.object)
        context["current_responsibles"] = get_current_responsibles(self.object)
        context["sections_payload"] = build_section_payload(
            self.object,
            self.request.user,
            section_status_map=section_status_map,
            section_status_choices=section_status_choices,
        )
        context["section_status_map"] = section_status_map
        context["section_status_choices"] = section_status_choices
        context["workflow_node_statuses"] = build_workflow_node_statuses(
            self.object,
            section_status_map,
            context["viewflow_workflow_template"],
        )
        context["section_nav"] = list(
            self.object.sections.order_by("order", "id").values(
                slug=F("metadata__slug"),
                title=F("metadata__title"),
            )
        )
        context["can_review_dat"] = user_can_review_dat(self.object, self.request.user)
        context["secure_export"] = _serialize_secure_export_state(self.object, self.request.user)
        context["secure_export_history_entries"] = _get_secure_export_history(self.object)
        context.update(build_attachment_ui_context())
        context["attachments_show_upload"] = False
        return context


@require_safe
def dat_crud_detail_unavailable(request, pk):
    return DATDetailView.as_view()(request, pk=pk)


class DATViewSet(BaseSecuredViewSet):
    model = DAT
    queryset = None
    paginate_by = None
    form_class = DATForm
    create_view_class = DATCreateView
    update_view_class = DATUpdateView
    detail_view_class = DATDetailView

    def _can_add(self, request):
        return user_can_create_dat_entities(request.user)

    def has_change_permission(self, request, obj=None):
        return user_can_change_dat(obj, request.user)

    list_display = ("display_reference", "title", "application", "business_direction", "status", "owner", "created_at")
    list_display_links = ("display_reference",)
    ordering = ("-created_at",)
    search_fields = ("reference", "title", "description", "application__name", "application__code", "business_direction__name")

    layout = Layout(
        Fieldset("Identité", Row("application"), Row("reference", "title")),
        Fieldset(
            "Participants",
            Row("participant_porteur_demande"),
            Row("participant_architecte_referent", "participant_architecte_technique"),
            Row("participant_urbaniste", "participant_analyste_secu"),
            Row("participant_rssi", "participant_comite_validation"),
            Row("participant_infra_exploitation"),
        ),
        Fieldset("Contenu", Row("description"), Row("secure_export_requires_dual_admin_approval")),
    )

    def get_queryset(self, request):
        base_queryset = (
            DAT.objects.select_related("application", "application__business_direction", "business_direction", "owner")
            .order_by("-created_at")
        )
        return filter_dat_queryset_for_user(base_queryset, request.user)


class ApplicationCreateView(FrenchCreateMessageMixin, ModuleContextMixin, CreateModelView):
    def dispatch(self, request, *args, **kwargs):
        if not user_can_create_dat_entities(request.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        return super().form_valid(form)


class ApplicationUpdateView(FrenchUpdateMessageMixin, ModuleContextMixin, UpdateModelView):
    pass


class ApplicationDetailView(ModuleContextMixin, DetailModelView):
    pass


class ApplicationViewSet(PaginatedModelViewSetMixin, BaseSecuredViewSet):
    model = Application
    queryset = Application.objects.select_related("business_direction")
    list_view_class = ApplicationListView
    create_view_class = ApplicationCreateView
    update_view_class = ApplicationUpdateView
    detail_view_class = ApplicationDetailView

    def _can_add(self, request):
        return user_can_create_dat_entities(request.user)

    list_display = ("code", "name", "business_direction", "formatted_created_at", "formatted_updated_at")
    list_display_links = ("code",)
    ordering = ("name",)
    search_fields = ("code", "name", "description", "business_direction__name")

    form_fields = ["code", "name", "business_direction", "description"]
    layout = Layout(
        Fieldset("Identité", Row("code", "name"), Row("business_direction")),
        Fieldset("Description", Row("description")),
    )


def visible_application_queryset(user, *, query=""):
    visible_application_ids = (
        filter_dat_queryset_for_user(DAT.objects.all(), user)
        .order_by()
        .values("application_id")
    )
    visible_applications = Q(pk__in=visible_application_ids)
    if getattr(user, "is_authenticated", False):
        visible_applications |= Q(created_by_id=user.pk)
    applications = Application.objects.filter(visible_applications)
    if query:
        applications = applications.filter(Q(code__icontains=query) | Q(name__icontains=query))
    return applications


class DatList(ModuleContextMixin, LoginRequiredMixin, ListView):
    model = DAT
    template_name = "dat/dat_list.html"
    context_object_name = "object_list"
    paginate_by = 10

    def get_queryset(self):
        self.raw_search_query, self.search_query, self.search_too_short = get_list_search_query(self.request)
        self.application_filter = self.request.GET.get("application", "").strip()
        try:
            self.application_filter_id = uuid.UUID(self.application_filter) if self.application_filter else None
        except (TypeError, ValueError, AttributeError):
            self.application_filter_id = None
        base_queryset = (
            DAT.objects.select_related("application", "application__business_direction", "business_direction", "owner")
            .order_by("-created_at")
        )
        self.base_queryset_for_filters = filter_dat_queryset_for_user(base_queryset, self.request.user)
        queryset = self.base_queryset_for_filters
        if self.search_query:
            queryset = queryset.filter(
                Q(reference__icontains=self.search_query)
                | Q(title__icontains=self.search_query)
            )
        if self.application_filter_id:
            queryset = queryset.filter(application_id=self.application_filter_id)
        self.show_technical_architect_assignment = self.request.user.is_role("architecte-referent")
        if self.show_technical_architect_assignment:
            queryset = queryset.annotate(
                has_technical_architect=Exists(
                    DATParticipant.objects.filter(dat_id=OuterRef("pk"), role__slug="architecte-technique")
                ) | Exists(
                    DATSectionParticipant.objects.filter(
                        dat_id=OuterRef("pk"),
                        section__metadata__slug="architecture",
                        user__role__slug="architecte-technique",
                    )
                )
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["show_technical_architect_assignment"] = self.show_technical_architect_assignment
        dats = list(context["object_list"])
        section_statuses = build_dat_list_section_statuses(dats)
        for dat in dats:
            dat.can_change = user_can_change_dat(dat, self.request.user)  # type: ignore[attr-defined]
            dat.section_statuses = section_statuses.get(dat.pk, ())  # type: ignore[attr-defined]
        user = self.request.user
        context["owner_can_edit"] = user_is_dat_admin(user)
        context["can_create_dat"] = user_can_create_dat_entities(user)
        search_query = getattr(self, "search_query", "")
        context["search_query"] = getattr(self, "raw_search_query", "")
        context["search_too_short"] = getattr(self, "search_too_short", False)
        context["application_filter"] = getattr(self, "application_filter", "")
        selected_application = None
        if getattr(self, "application_filter_id", None):
            selected_application = (
                visible_application_queryset(self.request.user)
                .filter(pk=self.application_filter_id)
                .only("pk", "code", "name")
                .first()
            )
        context["selected_application"] = selected_application
        base_params = {}
        if search_query:
            base_params["q"] = search_query
        if getattr(self, "application_filter_id", None):
            base_params["application"] = self.application_filter_id
        context["base_querystring"] = urlencode(base_params)
        return context


class DatSearchPageView(ModuleContextMixin, LoginRequiredMixin, TemplateView):
    template_name = "dat/search_page.html"
    per_page = 20

    def _extract_filters(self) -> tuple[bool, bool]:
        has_explicit_filters = "applications" in self.request.GET or "dats" in self.request.GET
        if not has_explicit_filters:
            return True, True
        return (
            _to_bool(self.request.GET.get("applications"), default=False),
            _to_bool(self.request.GET.get("dats"), default=False),
        )

    def _extract_page(self) -> int:
        raw_page = self.request.GET.get("page", "1")
        try:
            return max(int(raw_page), 1)
        except (TypeError, ValueError):
            return 1

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        include_applications, include_dats = self._extract_filters()
        requested_page = self._extract_page()
        filter_form = SearchPageFilterForm(
            self.request.GET, user=self.request.user, include_dats=include_dats,
        )
        filters_valid = filter_form.is_valid()
        advanced_filters = filter_form.search_filters() if filters_valid else None
        service = TopbarSearchService(self.request.user, page_filters=advanced_filters)
        options = TopbarSearchOptions(
            query=self.request.GET.get("q", ""),
            include_applications=include_applications,
            include_dats=include_dats,
            min_length=TOPBAR_SEARCH_MIN_QUERY_LENGTH,
        )

        payload = service.search_page(
            options=options,
            page=requested_page,
            per_page=self.per_page,
        ) if filters_valid else {
            "query": options.query.strip(), "total_count": 0, "results": [], "too_short": False,
            "min_length": TOPBAR_SEARCH_MIN_QUERY_LENGTH, "page": 1,
        }
        paginator = Paginator(range(payload["total_count"]), self.per_page)
        page_obj = paginator.get_page(payload["page"])

        base_params = filter_form.data.copy()
        for name in list(base_params):
            if name not in filter_form.fields or not any(base_params.getlist(name)):
                base_params.pop(name)
        if payload["query"]:
            base_params["q"] = payload["query"]
        base_params["applications"] = "1" if include_applications else "0"
        base_params["dats"] = "1" if include_dats else "0"
        active_filters = []
        for name, field in filter_form.fields.items():
            value = filter_form.cleaned_data.get(name)
            if not value:
                continue
            values = value if name == "status" else [value]
            for selected in values:
                params = base_params.copy()
                if name == "status":
                    params.setlist(name, [item for item in params.getlist(name) if item != selected])
                    label = dict(DATStatus.choices)[selected]
                else:
                    params.pop(name, None)
                    label = field.label_from_instance(selected) if hasattr(field, "label_from_instance") else str(selected)
                active_filters.append({
                    "label": field.label if name == "mine" else f"{field.label} : {label}",
                    "url": f"{reverse('dat:search_page')}?{params.urlencode()}",
                })
        has_advanced_filters = bool(advanced_filters and advanced_filters.has_filters())
        filter_form.limit_rendered_choices()

        context.update(
            {
                "search_query": self.request.GET.get("q", ""),
                "include_applications": include_applications,
                "include_dats": include_dats,
                "search_results": payload["results"],
                "search_too_short": payload["too_short"],
                "search_min_length": payload["min_length"],
                "filters_empty": not include_applications and not include_dats,
                "filter_form": filter_form,
                "common_filter_fields": [filter_form[name] for name in ("application", "business_direction")],
                "date_filter_fields": [filter_form[name] for name in ("created_from", "created_to", "updated_from", "updated_to")],
                "status_choices": DATStatus.choices,
                "active_filters": active_filters,
                "advanced_filters_open": bool(active_filters or filter_form.errors or not include_applications or not include_dats),
                "has_search": bool(payload["query"] or has_advanced_filters),
                "can_reset": bool(self.request.GET),
                "total_count": payload["total_count"],
                "is_paginated": paginator.num_pages > 1,
                "paginator": paginator,
                "page_obj": page_obj,
                "base_querystring": base_params.urlencode(),
            }
        )
        return context


@login_required
@require_safe
@never_cache
def search_filter_options(request, field):
    search_fields = {
        "application": ("code", "name"),
        "business_direction": ("name",),
        "owner": ("username", "first_name", "last_name"),
    }
    if field not in search_fields:
        raise Http404
    form_field = SearchPageFilterForm(user=request.user).fields[field]
    queryset = form_field.queryset
    query = normalize_remote_select_query(request.GET.get("q"))
    if query:
        condition = Q()
        for name in search_fields[field]:
            condition |= Q(**{f"{name}__icontains": query})
        queryset = queryset.filter(condition)
    objects = list(queryset[:SEARCH_FILTER_OPTIONS_LIMIT + 1])
    return JsonResponse({
        "options": [{"value": obj.pk, "label": form_field.label_from_instance(obj)}
                    for obj in objects[:SEARCH_FILTER_OPTIONS_LIMIT]],
        "has_more": len(objects) > SEARCH_FILTER_OPTIONS_LIMIT,
        "max_results": SEARCH_FILTER_OPTIONS_LIMIT,
    })


class DatDetail(ModuleContextMixin, LoginRequiredMixin, DetailView):
    model = DAT
    template_name = "dat/my_dat_detail.html"
    context_object_name = "dat"

    def get_queryset(self):
        base_queryset = (
            DAT.objects.select_related("application", "owner")
            .prefetch_related(
                HISTORY_ENTRIES_PREFETCH,
                RESERVE_HISTORY_ENTRIES_PREFETCH,
                "participants__role",
                "participants__user",
            )
        )
        return filter_dat_queryset_for_user(base_queryset, self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        section_status_map, section_status_choices = build_section_status_map(self.object)
        try:
            from dat_viewflow.services import ensure_dat_viewflow_process
            from dat_viewflow.config import build_dat_viewflow_template

            context["viewflow_process"] = ensure_dat_viewflow_process(self.object)
            context["viewflow_workflow_template"] = build_dat_viewflow_template(
                self.object,
                context["viewflow_process"],
            )
        except Exception:
            context["viewflow_process"] = None
            context["viewflow_workflow_template"] = {"layout": {"height": 300, "padding": 36}, "nodes": []}
        context["history_entries"] = get_dat_history_entries(self.object)
        context["history_actions"] = DATHistoryAction
        context["reserve_history_entries"] = get_dat_reserve_history_entries(self.object)
        context["reserve_validation_history_entries"] = build_dat_reserve_validation_history(self.object)
        context["dat_history_user_choices"] = build_dat_history_user_choices(self.object)
        context["owner_can_edit"] = user_is_dat_admin_for_dat(self.object, self.request.user)
        context["can_create_dat"] = user_can_create_dat_entities(self.request.user)
        context["next_status"] = None
        context["next_status_label"] = None
        context["can_progress_dat"] = user_can_progress_dat(self.object, self.request.user)
        context["export_urls"] = {
            "pdf_trigger": reverse("dat:my_export_pdf_trigger", args=[self.object.pk]),
            "pdf_download": reverse("dat:my_export_pdf_download", args=[self.object.pk]),
            "json": reverse("dat:my_export_json", args=[self.object.pk]),
            "status": reverse("dat:my_export_pdf_status", args=[self.object.pk]),
            "secure_request": reverse("dat:my_export_secure_request", args=[self.object.pk]),
            "secure_approve": reverse("dat:my_export_secure_approve", args=[self.object.pk]),
        }
        context["pdf_export_available"] = dat_pdf_export_exists(self.object)
        context["pdf_export_generated_at"] = dat_pdf_export_modified_at(self.object)
        context["pdf_export_in_progress"] = self.object.pdf_export_in_progress
        context["pdf_export_requested_at"] = self.object.pdf_export_requested_at
        context["pdf_export_requested_by_display"] = self.object.pdf_export_requested_by_display
        context["secure_export"] = _serialize_secure_export_state(self.object, self.request.user)
        context["secure_export_history_entries"] = _get_secure_export_history(self.object)
        sync_dat_sections_if_needed(self.object)
        context.update(build_dat_overview_context(self.object, self.request.user))
        context.update(build_attachment_ui_context())
        context["attachments_show_upload"] = True
        section_nav = list(
            self.object.sections.order_by("order", "id").values(
                slug=F("metadata__slug"),
                title=F("metadata__title"),
            )
        )
        context["section_status_map"] = section_status_map
        context["section_status_choices"] = section_status_choices
        context["workflow_node_statuses"] = build_workflow_node_statuses(
            self.object,
            section_status_map,
            context["viewflow_workflow_template"],
        )
        valid_slugs = {entry["slug"] for entry in section_nav}
        default_slug = (
            "informations-generales"
            if "informations-generales" in valid_slugs
            else (section_nav[0]["slug"] if section_nav else None)
        )
        requested_slug = self.request.GET.get("section")
        selected_slug = requested_slug or default_slug
        invalid_section = False
        if requested_slug:
            if requested_slug == "overview" and "informations-generales" in valid_slugs:
                selected_slug = "informations-generales"
            elif requested_slug not in valid_slugs:
                selected_slug = default_slug
                invalid_section = True
        if selected_slug not in valid_slugs:
            selected_slug = default_slug
        if invalid_section:
            messages.warning(
                self.request,
                "La section demandée est introuvable.",
            )
        context["section_nav"] = section_nav
        context["selected_section_slug"] = selected_slug
        selected_sections = (
            build_section_payload(
                self.object,
                self.request.user,
                section_slug=selected_slug,
                section_status_map=section_status_map,
                section_status_choices=section_status_choices,
            )
            if selected_slug and selected_slug != "validation"
            else []
        )
        context["selected_sections"] = selected_sections
        context["sub_section_nav"] = [
            {
                "slug": part["section_part"].slug,
                "title": part["section_part"].title,
            }
            for container in selected_sections
            for part in container["parts"]
        ]
        context["sub_section_nav_user_id"] = self.request.user.pk
        if selected_slug == "validation":
            from workflows.review_diagram import review_diagram
            context["validation_section_rows"] = build_validation_section_rows(
                self.object,
                self.request.user,
                section_status_map,
                context["history_entries"],
                context["reserve_history_entries"],
                is_terminal=context["dat_is_terminal"],
            )
            context["validation_workflow_steps"] = build_validation_workflow_steps(
                context["viewflow_workflow_template"],
                context["workflow_node_statuses"],
                section_status_map,
                dat_status_label=self.object.get_status_display(),
            )
            context["review_diagram"] = review_diagram(
                self.object, context["approval_graph"],
                legacy_template=context["viewflow_workflow_template"],
                statuses=context["validation_workflow_steps"], sections=context["validation_section_rows"],
            )
            context["validation_traceability_entries"] = build_validation_traceability_entries(
                context["history_entries"],
                context["reserve_history_entries"],
            )
        return context


class DatExportBaseView(LoginRequiredMixin, View):
    http_method_names = ["get"]
    template_name = "dat/exports/dat_export_pdf.html"

    def get_queryset(self):
        base_queryset = (
            DAT.objects.select_related("application", "owner")
            .prefetch_related("participants__role", "participants__user")
        )
        return filter_dat_queryset_for_user(base_queryset, self.request.user)

    def get_object(self):
        queryset = self.get_queryset()
        return get_object_or_404(queryset, pk=self.kwargs.get("pk"))

    def build_filename(self, dat: DAT, extension: str) -> str:
        base = slugify(dat.reference or dat.title or "") or f"dat-{dat.pk}"
        return f"{base}.{extension}"

    def build_pdf_document(self, dat: DAT):
        base_url = self.request.build_absolute_uri("/")
        return generate_dat_pdf(dat, base_url=base_url)


class DatExportJSONView(DatExportBaseView):
    def get(self, request, *args, **kwargs):
        dat = self.get_object()
        if not can_download_export(dat, request.user, "json"):
            messages.error(
                request,
                "Export JSON verrouillé : 2 administrateurs DAT doivent approuver la demande.",
            )
            return redirect("dat:my_detail", pk=dat.pk)
        builder = get_dat_export_model_builder()
        payload = builder.build(dat)
        record_export_download(dat, request.user, "json")
        response = JsonResponse(
            payload,
            json_dumps_params={"ensure_ascii": False, "indent": 2},
        )
        response["Content-Disposition"] = f'attachment; filename="{self.build_filename(dat, "json")}"'
        return response


class DatGeneratePDFExportView(DatExportBaseView):
    def get(self, request, *args, **kwargs):
        dat = self.get_object()
        if not can_download_export(dat, request.user, "pdf"):
            messages.error(
                request,
                "Export PDF verrouillé : 2 administrateurs DAT doivent approuver la demande.",
            )
            return redirect("dat:my_detail", pk=dat.pk)
        pdf_content, _payload = self.build_pdf_document(dat)
        try:
            store_dat_pdf_export(dat, pdf_content)
        except Exception as exc:  # pragma: no cover - storage failure should be surfaced
            logger.warning("Impossible d'enregistrer l'export PDF du DAT %s: %s", dat.pk, exc)
        record_export_download(dat, request.user, "pdf")
        response = HttpResponse(pdf_content, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{self.build_filename(dat, "pdf")}"'
        return response


class DatTriggerPDFExportView(DatExportBaseView):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        dat = self.get_object()
        if not can_download_export(dat, request.user, "pdf"):
            accepts_json = request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in (
                request.headers.get("Accept", "")
            )
            if accepts_json:
                return JsonResponse({"ok": False, "error": "export_locked"}, status=403)
            messages.error(
                request,
                "Export PDF verrouillé : 2 administrateurs DAT doivent approuver la demande.",
            )
            return redirect("dat:my_detail", pk=dat.pk)
        base_url = request.build_absolute_uri("/")
        job = schedule_dat_pdf_generation(dat, request.user, base_url=base_url)
        accepts_json = request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in (
            request.headers.get("Accept", "")
        )
        if job:
            status_url = request.build_absolute_uri(reverse("api:async-job-detail", args=[job.id]))
            if accepts_json:
                return JsonResponse(
                    {
                        "ok": True,
                        "job_id": str(job.id),
                        "status": job.status,
                        "status_url": status_url,
                    }
                )
            requester = format_user_display(request.user) if request.user.is_authenticated else "Système"
            messages.success(
                request,
                f"Une génération PDF a été lancée par {requester}. Vous serez informé lorsque le document sera prêt.",
            )
        else:
            if accepts_json:
                return JsonResponse({"ok": False, "error": "already_in_progress"}, status=409)
            messages.warning(
                request,
                "Une génération PDF est déjà en cours pour ce DAT.",
            )
        return redirect("dat:my_detail", pk=dat.pk)


class DatRequestSecureExportAccessView(DatExportBaseView):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        dat = self.get_object()
        try:
            create_export_access_request(dat, request.user)
        except ExportAccessPermissionDenied:
            raise PermissionDenied
        except ExportAccessConflict:
            messages.warning(
                request,
                "Une demande est déjà en cours ou un accès est déjà actif.",
            )
        else:
            messages.success(request, "Demande d'accès export créée. 2 approbations admin DAT sont requises.")
        return redirect("dat:my_detail", pk=dat.pk)


class DatApproveSecureExportAccessView(DatExportBaseView):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        dat = self.get_object()
        try:
            updated_request = approve_export_access_request(dat, request.user)
        except ExportAccessPermissionDenied:
            raise PermissionDenied
        except ExportAccessConflict:
            messages.warning(request, "Aucune demande en attente à approuver.")
        else:
            if updated_request.status == "approved":
                messages.success(request, "Accès export approuvé pour 1 heure.")
            else:
                messages.success(request, "Approbation enregistrée.")
        return redirect("dat:my_detail", pk=dat.pk)


class DatDownloadCachedPDFView(DatExportBaseView):
    def get(self, request, *args, **kwargs):
        dat = self.get_object()
        if not can_download_export(dat, request.user, "pdf"):
            messages.error(
                request,
                "Téléchargement PDF verrouillé : 2 administrateurs DAT doivent approuver la demande.",
            )
            return redirect("dat:my_detail", pk=dat.pk)
        file_handle = open_dat_pdf_export(dat)
        if file_handle is None:
            messages.warning(
                request,
                "Aucun export PDF n'est disponible pour ce DAT. Veuillez en générer un nouveau.",
            )
            return redirect("dat:my_detail", pk=dat.pk)
        record_export_download(dat, request.user, "pdf")
        response = FileResponse(file_handle, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{self.build_filename(dat, "pdf")}"'
        return response


class DatExportStatusView(DatExportBaseView):
    def get(self, request, *args, **kwargs):
        dat = self.get_object()
        generated_at = dat_pdf_export_modified_at(dat)
        secure_export = _serialize_secure_export_state(dat, request.user)
        payload = {
            "in_progress": dat.pdf_export_in_progress,
            "requested_at": isoformat_datetime(dat.pdf_export_requested_at),
            "requested_at_display": localize_datetime(dat.pdf_export_requested_at)
            if dat.pdf_export_requested_at
            else None,
            "requested_by": dat.pdf_export_requested_by_display,
            "available": dat_pdf_export_exists(dat),
            "generated_at": isoformat_datetime(generated_at),
            "generated_at_display": localize_datetime(generated_at) if generated_at else None,
            "secure_export": {
                "enabled": secure_export["enabled"],
                "status": secure_export["status"],
                "required_approvals": secure_export["required_approvals"],
                "approval_count": secure_export["approval_count"],
                "approvers": [
                    {
                        "id": item["id"],
                        "display": item["display"],
                        "approved_at": isoformat_datetime(item["approved_at"]),
                        "approved_at_display": localize_datetime(item["approved_at"]) if item["approved_at"] else None,
                    }
                    for item in secure_export["approvers"]
                ],
                "requested_by_display": secure_export["requested_by_display"],
                "requested_at": isoformat_datetime(secure_export["requested_at"]),
                "requested_at_display": localize_datetime(secure_export["requested_at"])
                if secure_export["requested_at"]
                else None,
                "approve_deadline_at": isoformat_datetime(secure_export["approve_deadline_at"]),
                "approve_deadline_at_display": localize_datetime(secure_export["approve_deadline_at"])
                if secure_export["approve_deadline_at"]
                else None,
                "approved_at": isoformat_datetime(secure_export["approved_at"]),
                "approved_at_display": localize_datetime(secure_export["approved_at"])
                if secure_export["approved_at"]
                else None,
                "access_valid_until": isoformat_datetime(secure_export["access_valid_until"]),
                "access_valid_until_display": localize_datetime(secure_export["access_valid_until"])
                if secure_export["access_valid_until"]
                else None,
                "is_pending": secure_export["is_pending"],
                "is_approved": secure_export["is_approved"],
                "user_is_explicit_admin": secure_export["user_is_explicit_admin"],
                "user_has_approved": secure_export["user_has_approved"],
                "user_can_request": secure_export["user_can_request"],
                "user_can_approve": secure_export["user_can_approve"],
                "user_can_download_pdf": secure_export["user_can_download_pdf"],
                "user_can_download_json": secure_export["user_can_download_json"],
                "remaining_seconds": secure_export["remaining_seconds"],
            },
        }
        return JsonResponse(payload)


def record_subsection_changes(subsection, actor, changes, *, history_id=None):
    section = subsection.section
    dat = section.dat
    if changes or history_id is not None:
        DATHistory.objects.create(
            **({"id": history_id} if history_id is not None else {}),
            dat=dat,
            action=DATHistoryAction.SECTION_UPDATED,
            performed_by=actor,
            performed_by_display=format_user_display(actor) if actor else "",
            details={
                "section": {"slug": section.slug, "title": section.title},
                "sub_section": {"slug": subsection.slug, "title": subsection.title},
                "changes": changes,
            },
        )
    refresh_dat_status(dat, actor=actor, force_in_progress=bool(changes))


class DatSubSectionUpdateView(ModuleContextMixin, LoginRequiredMixin, FormView):
    template_name = "dat/dat_sub_section_form.html"
    form_class = DATSubSectionForm

    def dispatch(self, request, *args, **kwargs):
        dat_pk = kwargs.get("dat_pk")
        section_slug = kwargs.get("section_slug")
        sub_section_slug = kwargs.get("sub_section_slug")
        try:
            base_queryset = DATSubSection.objects.select_related("section__dat").prefetch_related("allowed_roles")
            self.sub_section = get_object_or_404(
                base_queryset,
                section__dat_id=dat_pk,
                section__metadata__slug=section_slug,
                slug=sub_section_slug,
            )
            self.section = self.sub_section.section
            dat = self.section.dat
            if section_is_locked(None, dat=dat):
                raise PermissionDenied
            if sync_dat_sections_if_needed(self.section.dat):
                self.sub_section = get_object_or_404(
                    base_queryset,
                    section__dat_id=dat_pk,
                    section__metadata__slug=section_slug,
                    slug=sub_section_slug,
                )
                self.section = self.sub_section.section
            if not self.sub_section.can_user_edit(request.user):
                raise PermissionDenied
            status_map, _choices = build_section_status_map(self.section.dat)
            if section_is_locked(status_map.get(self.section.slug), dat=self.section.dat):
                raise PermissionDenied
            self.proposal = None
            if "proposal" in request.GET:
                from cintafactory import doai, doai_proposals

                if not doai.enabled() or not request.user.is_authenticated:
                    raise Http404
                try:
                    self.proposal_id = uuid.UUID(request.GET["proposal"])
                    self.proposal, _fields = doai_proposals.editor_state(request, self.sub_section, self.proposal_id)
                except ValueError as exc:
                    raise Http404 from exc
                except doai_proposals.ProposalError as exc:
                    return doai._error(exc.code, exc.status)
        except (Http404, PermissionDenied):
            raise
        except Exception:
            logger.exception(
                "Failed to load DAT sub-section edit form",
                extra={
                    "dat_id": dat_pk,
                    "section_slug": section_slug,
                    "sub_section_slug": sub_section_slug,
                    "user_id": getattr(request.user, "id", None),
                },
            )
            raise
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["sub_section"] = self.sub_section
        kwargs["user"] = self.request.user
        if self.proposal:
            kwargs["proposed_values"] = {field["id"]: field["value"] for field in self.proposal["fields"]}
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["sub_section"] = self.sub_section
        context["section"] = self.section
        context["dat"] = self.section.dat
        context["form_action"] = self.request.path
        if self.proposal:
            context["is_proposal"] = True
            context["proposal_revision"] = self.proposal["revision"]
            context["form_action"] = f"{self.request.path}?{self.request.GET.urlencode()}"
        return context

    def is_ajax(self) -> bool:
        return self.request.headers.get("x-requested-with") == "XMLHttpRequest"

    def form_valid(self, form):
        if self.proposal:
            from cintafactory.doai_proposals import ProposalError, edit_proposal

            try:
                edit_proposal(self.request, self.sub_section, self.proposal_id, form)
            except ProposalError:
                form.add_error(None, "La proposition a changé ou n’est plus disponible. Fermez puis rouvrez le formulaire.")
                return self.form_invalid(form)
            except ValidationError as exc:
                form.add_error(None, exc)
                return self.form_invalid(form)
            if self.is_ajax():
                return JsonResponse({"success": True, "message": "Brouillon DoAI enregistré."})
            return super().form_valid(form)
        changes = form.save()
        dat = self.section.dat
        actor = self.request.user if self.request.user.is_authenticated else None
        record_subsection_changes(self.sub_section, actor, changes)
        if changes:
            message = f"La sous-section « {self.sub_section.title} » a été mise à jour."
            if not self.is_ajax():
                messages.success(self.request, message)
        else:
            message = "Aucune modification détectée sur cette sous-section."
            if not self.is_ajax():
                messages.info(self.request, message)
        if self.is_ajax():
            html = render_sub_section_snippet(
                dat,
                self.request.user,
                self.section.slug,
                self.sub_section.slug,
            )
            return JsonResponse(
                {
                    "success": True,
                    "message": message,
                    "sub_section_slug": self.sub_section.slug,
                    "sub_section_html": html,
                }
            )
        return super().form_valid(form)

    def form_invalid(self, form):
        if self.is_ajax():
            html = render_to_string(
                "dat/dat_sub_section_form.html",
                self.get_context_data(form=form, form_action=self.request.path),
                request=self.request,
            )
            return JsonResponse({"success": False, "form_html": html}, status=400)
        return super().form_invalid(form)

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        if self.is_ajax():
            html = render_to_string(
                "dat/dat_sub_section_form.html",
                self.get_context_data(form=response.context_data["form"], form_action=request.path),
                request=request,
            )
            return JsonResponse({"form_html": html, "title": self.sub_section.title})
        return response

    def get_success_url(self):
        anchor = f"#sub-section-{self.sub_section.slug}"
        return f"{reverse('dat:my_detail', args=[self.section.dat_id])}{anchor}"


class DatManagerAccessMixin(LoginRequiredMixin):
    """Ensure only management users can reach admin utilities."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not (user.is_authenticated and user_can_manage_dat(user)):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class DatAdminList(ModuleContextMixin, DatManagerAccessMixin, ListView):
    model = DAT
    template_name = "dat/dat_admin_list.html"
    context_object_name = "object_list"
    paginate_by = None

    def get_queryset(self):
        return DAT.objects.select_related("application", "owner").order_by("-created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["total_dats"] = context["object_list"].count()
        return context


class DatImportView(ModuleContextMixin, DatManagerAccessMixin, FormView):
    template_name = "dat/dat_import.html"
    form_class = DATImportForm
    success_url = reverse_lazy("dat:import")

    def _deduplicate_messages(self):
        """
        Ensure the outgoing response only carries unique messages to avoid
        repeated toasts when the storage unexpectedly accumulates duplicates.
        """
        storage = messages.get_messages(self.request)
        unique = []
        seen = set()

        for msg in storage:
            key = (msg.level, msg.message, msg.extra_tags)
            if key in seen:
                continue
            seen.add(key)
            unique.append(msg)

        for msg in unique:
            messages.add_message(self.request, msg.level, msg.message, extra_tags=msg.extra_tags)

    def form_valid(self, form):
        importer = DATImportService(actor=self.request.user if self.request.user.is_authenticated else None)
        payload = form.payload or {}
        reference_override = form.cleaned_data.get("reference_override") or None
        try:
            result = importer.import_from_payload(payload, reference_override=reference_override)
        except DATImportError as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)

        dat = result.dat
        messages.success(
            self.request,
            f"Le DAT « {dat} » a été importé avec succès.",
        )
        detail_url = reverse("dat:my_detail", args=[dat.pk])
        messages.info(
            self.request,
            format_html('Consulter le <a href="{}">DAT importé</a>.', detail_url),
        )
        for warning in result.warnings:
            messages.warning(self.request, warning)
        self._deduplicate_messages()
        return super().form_valid(form)


class DatDashboardView(ModuleContextMixin, DatManagerAccessMixin, TemplateView):
    template_name = "dat/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        total = DAT.objects.count()
        status_counts = DAT.objects.values("status").annotate(count=Count("id"))
        state_definitions = workflow_states()
        status_labels = {
            state["status"]: state.get("name") or state["status"]
            for state in state_definitions
        }
        status_order = {
            state["status"]: index for index, state in enumerate(state_definitions)
        }
        status_summary = {
            key: {
                "status": key,
                "label": label,
                "count": 0,
                "percentage": 0,
            }
            for key, label in status_labels.items()
        }
        for entry in status_counts:
            status = entry["status"]
            count = entry["count"]
            bucket = status_summary.get(status)
            if bucket is None:
                bucket = {
                    "status": status,
                    "label": status,
                    "count": 0,
                    "percentage": 0,
                }
                status_summary[status] = bucket
            bucket["count"] = count
        if total:
            for bucket in status_summary.values():
                bucket["percentage"] = round(bucket["count"] / total * 100, 1)
        status_summary = sorted(status_summary.values(), key=lambda item: status_order.get(item["status"], len(status_order)))

        now = timezone.now()
        months = OrderedDict()
        base_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        def shift_month(start, delta):
            year = start.year + (start.month - 1 + delta) // 12
            month = (start.month - 1 + delta) % 12 + 1
            return start.replace(year=year, month=month, day=1)

        for offset in range(-5, 1):
            month_start = shift_month(base_month, offset)
            key = month_start.strftime("%Y-%m")
            label = month_start.strftime("%m/%Y")
            months[key] = {"label": label, "count": 0, "date": month_start}

        month_stats = (
            DAT.objects.filter(created_at__gte=list(months.values())[0]["date"])
            .annotate(month=TruncMonth("created_at"))
            .values("month")
            .annotate(count=Count("id"))
            .order_by("month")
        )
        for stat in month_stats:
            month = stat["month"]
            if month is None:
                continue
            key = month.strftime("%Y-%m")
            if key in months:
                months[key]["count"] = stat["count"]

        monthly_data = list(months.values())
        max_count = max((item["count"] for item in monthly_data), default=0)
        max_count = max_count or 1
        if len(monthly_data) > 1:
            step = 100 / (len(monthly_data) - 1)
        else:
            step = 100
        points = []
        for index, item in enumerate(monthly_data):
            x = index * step
            y = 100 - (item["count"] / max_count * 90) - 5  # keep within viewbox
            points.append(f"{x:.2f},{y:.2f}")
        line_points = " ".join(points)
        if line_points:
            area_points = f"0,100 {line_points} 100,100"
        else:
            area_points = "0,100 100,100"

        top_owners = (
            DAT.objects.values("owner__username")
            .annotate(total=Count("id"))
            .exclude(owner__username__isnull=True)
            .order_by("-total")[:5]
        )

        context.update(
            {
                "total_dats": total,
                "current_month_count": monthly_data[-1]["count"] if monthly_data else 0,
                "status_summary": status_summary,
                "monthly_activity": monthly_data,
                "monthly_chart_points": line_points,
                "monthly_chart_area_points": area_points,
                "top_owners": top_owners,
            }
        )

        return context


@login_required
@require_safe
def my_application_options(request):
    query = normalize_remote_select_query(request.GET.get("q"))
    applications = list(
        visible_application_queryset(request.user, query=query)
        .order_by("name", "pk")
        .values("id", "code", "name")[: MY_APPLICATION_OPTIONS_LIMIT + 1]
    )
    has_more = len(applications) > MY_APPLICATION_OPTIONS_LIMIT
    options = [
        {
            "value": application["id"],
            "label": f'{application["code"]} — {application["name"]}',
        }
        for application in applications[:MY_APPLICATION_OPTIONS_LIMIT]
    ]
    return JsonResponse(
        {
            "options": options,
            "has_more": has_more,
            "max_results": MY_APPLICATION_OPTIONS_LIMIT,
        }
    )


@login_required
@require_safe
@never_cache
def application_options(request):
    if not (user_can_manage_dat(request.user) or user_can_create_dat_entities(request.user)):
        raise PermissionDenied
    query = normalize_remote_select_query(request.GET.get("q"))
    applications = Application.objects.all()
    if query:
        applications = applications.filter(Q(code__icontains=query) | Q(name__icontains=query))
    applications = list(
        applications.order_by("name", "code", "pk")
        .only("id", "name", "code")[: MAX_REMOTE_SELECT_RESULTS + 1]
    )
    has_more = len(applications) > MAX_REMOTE_SELECT_RESULTS
    options = [
        {"value": application.pk, "label": application.name_with_code()}
        for application in applications[:MAX_REMOTE_SELECT_RESULTS]
    ]
    return JsonResponse(
        {
            "options": options,
            "has_more": has_more,
            "max_results": MAX_REMOTE_SELECT_RESULTS,
        }
    )


@login_required
@require_safe
def topbar_search(request):
    service = TopbarSearchService(request.user)
    options = TopbarSearchOptions(
        query=request.GET.get("q", ""),
        include_applications=_to_bool(request.GET.get("applications"), default=True),
        include_dats=_to_bool(request.GET.get("dats"), default=True),
        limit=TOPBAR_SEARCH_MAX_RESULTS,
        min_length=TOPBAR_SEARCH_MIN_QUERY_LENGTH,
    )
    payload = service.search(options)
    return JsonResponse(payload)


def _sub_section_has_drawio_repeater(sub_section: DATSubSection) -> bool:
    for part in sub_section.parts.all():
        if part.data_type != DATPartEntryType.REPEATER:
            continue
        config = part.config if isinstance(part.config, dict) else {}
        columns = config.get("columns")
        if not isinstance(columns, list):
            continue
        if any(isinstance(column, dict) and column.get("drawio") for column in columns):
            return True
    return False


@login_required
@require_POST
def create_schema_diagram(request, dat_pk: int):
    dat = get_object_or_404(
        filter_dat_queryset_for_user(DAT.objects.prefetch_related("sections__allowed_roles"), request.user),
        pk=dat_pk,
    )
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    target_section = None

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {}
    section_slug = (payload.get("section_slug") or "").strip()
    sub_section_slug = (payload.get("sub_section_slug") or "").strip()
    if not section_slug:
        referer = request.headers.get("Referer") or ""
        try:
            section_slug = (parse_qs(urlparse(referer).query).get("section") or [""])[0].strip()
        except (TypeError, ValueError):
            section_slug = ""
    if section_slug and sub_section_slug:
        sub_section = get_object_or_404(
            DATSubSection.objects.select_related("section", "section__dat", "section__metadata").prefetch_related("parts"),
            section__dat=dat,
            section__metadata__slug=section_slug,
            slug=sub_section_slug,
        )
        if not _sub_section_has_drawio_repeater(sub_section):
            raise PermissionDenied
        status_map, _choices = build_section_status_map(dat)
        if section_is_locked(status_map.get(sub_section.section.slug), dat=dat):
            raise PermissionDenied
        if not sub_section.can_user_edit(request.user):
            logger.warning(
                "create_schema_diagram denied: sub-section not editable dat_id=%s user_id=%s section=%s sub_section=%s",
                dat_pk,
                request.user.id,
                section_slug,
                sub_section_slug,
            )
            raise PermissionDenied
        target_section = sub_section.section
    elif section_slug:
        sync_dat_sections_if_needed(dat)
        sub_sections = list(
            DATSubSection.objects.filter(
                section__dat=dat,
                section__metadata__slug=section_slug,
                parts__data_type=DATPartEntryType.REPEATER,
            )
            .select_related("section", "section__dat", "section__metadata")
            .prefetch_related("parts")
            .distinct()
        )
        allowed = False
        status_map, _choices = build_section_status_map(dat)
        for sub_section in sub_sections:
            if not sub_section.can_user_edit(request.user):
                continue
            if not _sub_section_has_drawio_repeater(sub_section):
                continue
            if section_is_locked(status_map.get(sub_section.section.slug), dat=dat):
                continue
            allowed = True
            target_section = sub_section.section
            break
        if not allowed:
            logger.warning(
                "create_schema_diagram denied: no editable drawio sub-section dat_id=%s user_id=%s section=%s",
                dat_pk,
                request.user.id,
                section_slug,
            )
            raise PermissionDenied
    else:
        architecture_sections = list(dat.sections.filter(metadata__slug="architecture"))
        if not architecture_sections:
            sync_dat_sections_if_needed(dat)
            architecture_sections = list(dat.sections.filter(metadata__slug="architecture"))
        if not architecture_sections:
            logger.warning("create_schema_diagram denied: no architecture section dat_id=%s user_id=%s", dat_pk, request.user.id)
            raise PermissionDenied
        target_section = architecture_sections[0]

        schema_sub_sections = list(
            DATSubSection.objects.filter(
                section__dat=dat,
                section__metadata__slug="architecture",
                slug="schemas",
            ).select_related("section", "section__dat")
        )
        if schema_sub_sections:
            editable_sub_sections = [sub_section for sub_section in schema_sub_sections if sub_section.can_user_edit(request.user)]
            allowed = bool(editable_sub_sections)
            if not allowed:
                logger.warning(
                    "create_schema_diagram denied: no editable schemas sub-section dat_id=%s user_id=%s sub_section_count=%s",
                    dat_pk,
                    request.user.id,
                    len(schema_sub_sections),
                )
                raise PermissionDenied
            target_section = editable_sub_sections[0].section
        else:
            editable_sections = [section for section in architecture_sections if section.can_user_edit(request.user)]
            allowed = bool(editable_sections)
            if not allowed:
                logger.warning(
                    "create_schema_diagram denied: no editable architecture section dat_id=%s user_id=%s section_count=%s",
                    dat_pk,
                    request.user.id,
                    len(architecture_sections),
                )
                raise PermissionDenied
            target_section = editable_sections[0]
    raw_title = (payload.get("title") or "").strip()
    if raw_title:
        try:
            title = sanitize_diagram_title(raw_title)
        except ValidationError as exc:
            message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
            return JsonResponse(
                {"ok": False, "error": "invalid_title", "message": message},
                status=400,
            )
    else:
        suffix = " - Schéma"
        max_length = DrawIODiagram._meta.get_field("title").max_length - len(suffix)
        fallback_title = dat.display_reference(max_length=max_length) + suffix
        try:
            title = sanitize_diagram_title(fallback_title)
        except ValidationError:
            title = sanitize_diagram_title("Diagramme")

    diagram = DrawIODiagram.objects.create(title=title, owner=request.user, dat=dat)
    if target_section is not None:
        diagram.sections.add(target_section)
    response_payload = {
        "ok": True,
        "diagram": {
            "id": diagram.pk,
            "title": diagram.title,
            "detail_url": reverse("diagrams:detail", args=[diagram.pk]),
            "edit_url": reverse("diagrams:edit", args=[diagram.pk]),
        },
    }
    return JsonResponse(response_payload, status=201)


def _normalize_diagram_ids(raw_ids) -> list[uuid.UUID]:
    if not isinstance(raw_ids, (list, tuple)):
        return []
    cleaned: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for raw in raw_ids:
        try:
            value = raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw).strip())
        except (TypeError, ValueError, AttributeError):
            continue
        if value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    return cleaned


LIKEC4_PROTOCOLS = {
    "amqp",
    "ftp",
    "grpc",
    "http",
    "https",
    "imap",
    "jdbc",
    "ldap",
    "ldaps",
    "mqtt",
    "nfs",
    "odbc",
    "pop3",
    "sftp",
    "smb",
    "smtp",
    "ssh",
    "tcp",
    "udp",
}


def _normalize_likec4_path(raw_path) -> str:
    if not isinstance(raw_path, str) or not raw_path or raw_path != raw_path.strip():
        return ""
    cleaned = raw_path
    if (
        not cleaned.lower().endswith(".c4")
        or cleaned.startswith("/")
        or "\\" in cleaned
        or any(ord(character) < 32 or character in ":%?#" for character in cleaned)
    ):
        return ""
    parts = Path(cleaned).parts
    if any(part in (".", "..") for part in parts):
        return ""
    return cleaned


def _normalize_likec4_paths(raw_paths) -> list[str]:
    if not isinstance(raw_paths, (list, tuple)):
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        normalized = _normalize_likec4_path(raw)
        if not normalized:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
    return cleaned


def _extract_schema_likec4_paths(sub_section: DATSubSection) -> list[str]:
    if sub_section is None:
        return []
    part = sub_section.parts.filter(key="schemas").first()
    if part is None:
        return []
    rows = part.value or []
    if not isinstance(rows, list):
        return []
    paths = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        tool = (row.get("schema_systeme") or "").strip().lower()
        if tool != "likec4":
            continue
        paths.append(row.get("schema_reference"))
    return _normalize_likec4_paths(paths)


def _guess_likec4_protocol(label: str) -> tuple[str, str]:
    if not label:
        return "", ""
    cleaned = re.sub(r"\s+", " ", str(label).strip())
    if not cleaned:
        return "", ""
    tokens = [token for token in re.split(r"[\s/,:;()\[\]-]+", cleaned) if token]
    protocol = ""
    port = ""
    for idx, token in enumerate(tokens):
        lower = token.lower()
        if lower in LIKEC4_PROTOCOLS:
            protocol = lower
            if idx + 1 < len(tokens) and str(tokens[idx + 1]).isdigit():
                port = str(tokens[idx + 1])
            break
    return protocol, port


def _fetch_likec4_flow_matrix(diagram: LikeC4Diagram) -> dict | None:
    base_url = getattr(settings, "LIKEC4_EDITOR_URL", "").strip()
    if not base_url:
        return None
    if not is_http_url(base_url):
        logger.warning("LikeC4 flow-matrix blocked: LIKEC4_EDITOR_URL must be http(s).")
        return None
    try:
        query = urlencode({"file": diagram.storage_path})
    except Exception:
        query = ""
    url = f"{base_url.rstrip('/')}/flow-matrix"
    if query:
        url = f"{url}?{query}"
    try:
        revision = refresh_revision(diagram)
        headers = scope_headers(diagram, "read", revision=revision)
    except (OSError, ValidationError, ValueError):
        logger.warning("LikeC4 flow-matrix source unavailable for diagram %s", diagram.pk)
        return None
    try:
        request = Request(url, headers=headers, method="GET")
        with urlopen(request, timeout=15) as response:
            status = getattr(response, "status", 200)
            if status < 200 or status >= 300:
                logger.warning("LikeC4 flow-matrix failed for diagram %s: status=%s", diagram.pk, status)
                return None
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                return {"error": "graph_too_large"}
            payload = json.loads(raw.decode("utf-8", errors="strict") or "{}")
            return payload if isinstance(payload, dict) else None
    except HTTPError as exc:
        if exc.code == 413:
            return {"error": "graph_too_large"}
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            body = ""
        logger.warning(
            "LikeC4 flow-matrix failed for %s: status=%s body=%s",
            diagram.pk,
            exc.code,
            body[:200],
        )
        return None
    except Exception as exc:  # pragma: no cover - best effort parsing
        logger.warning("LikeC4 flow-matrix failed for diagram %s: %s", diagram.pk, type(exc).__name__)
        return None


def _likec4_rows_from_flow_matrix(payload: dict) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    if not isinstance(payload, dict):
        return [], []
    flows_raw = payload.get("flows")
    components_raw = payload.get("components")
    flows = flows_raw if isinstance(flows_raw, list) else []
    components = components_raw if isinstance(components_raw, list) else []

    briques: list[dict[str, str]] = []
    fluxes: list[dict[str, str]] = []
    component_titles: dict[str, str] = {}
    component_names: set[str] = set()

    for component in components:
        if not isinstance(component, dict):
            continue
        name = str(component.get("name") or "").strip()
        title = str(component.get("title") or "").strip()
        if not name and not title:
            continue
        display = title or name
        if name:
            component_titles[name] = display
            component_names.add(name.lower())
        row = {key: "" for key in BRIQUE_COLUMNS}
        row["brique_id"] = name or display
        row["nom"] = display
        props = component.get("props") if isinstance(component.get("props"), dict) else {}
        metadata = component.get("metadata") if isinstance(component.get("metadata"), dict) else {}
        description = ""
        for key in ("description", "commentaire", "details", "notes", "note"):
            description = (props.get(key) or metadata.get(key) or "").strip()
            if description:
                break
        row["description"] = description
        briques.append(row)

    def ensure_component_row(raw_name: str) -> None:
        name = str(raw_name or "").strip()
        if not name or name.lower() in component_names:
            return
        component_names.add(name.lower())
        row = {key: "" for key in BRIQUE_COLUMNS}
        row["brique_id"] = name
        row["nom"] = name
        row["description"] = ""
        briques.append(row)

    for flow in flows:
        if not isinstance(flow, dict):
            continue
        source_raw = str(flow.get("from") or "").strip()
        target_raw = str(flow.get("to") or "").strip()
        if not source_raw or not target_raw:
            continue
        label = str(flow.get("label") or "").strip()
        protocol, port = _guess_likec4_protocol(label)
        row = {key: "" for key in FLUX_COLUMNS}
        row["source"] = component_titles.get(source_raw, source_raw)
        row["cible"] = component_titles.get(target_raw, target_raw)
        if label:
            if protocol:
                row["protocole"] = protocol
                if port:
                    row["port"] = port
                if label.lower() != protocol:
                    row["flux_id"] = label
            else:
                row["flux_id"] = label
        if protocol == "https":
            row["chiffrement"] = "oui"
        elif protocol == "http":
            row["chiffrement"] = "non"
        fluxes.append(row)
        ensure_component_row(source_raw)
        ensure_component_row(target_raw)

    return briques, fluxes


def _extract_schema_diagram_ids(sub_section: DATSubSection) -> list[int]:
    if sub_section is None:
        return []
    part = sub_section.parts.filter(key="schemas").first()
    if part is None:
        return []
    rows = part.value or []
    if not isinstance(rows, list):
        return []
    ids = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ids.append(row.get("diagramme_id"))
    return _normalize_diagram_ids(ids)


def _update_repeater_part(part: DATPart, rows: list[dict[str, str]]) -> tuple[bool, dict[str, dict[str, str]]]:
    if part is None:
        return False, {}
    prepared = part.prepare_value(rows)
    if prepared == part.value:
        return False, {}
    before_display = part.render_value(part.value)
    part.update_value(prepared)
    after_display = part.render_value(part.value)
    if part.data_type == DATPartEntryType.REPEATER:
        before_display = json.dumps(before_display or [], ensure_ascii=False)
        after_display = json.dumps(after_display or [], ensure_ascii=False)
    return True, {
        part.key: {
            "label": part.label,
            "part": part.sub_section.title,
            "from": before_display,
            "to": after_display,
        }
    }


@login_required
@require_POST
def parse_schema_diagram(request, dat_pk: int):
    base_queryset = filter_dat_queryset_for_user(DAT.objects.all(), request.user)
    dat = get_object_or_404(base_queryset, pk=dat_pk)
    if section_is_locked(None, dat=dat):
        raise PermissionDenied
    architecture_section = dat.sections.select_related("metadata").filter(metadata__slug="architecture").first()
    if architecture_section is None:
        sync_dat_sections_if_needed(dat)
        architecture_section = dat.sections.select_related("metadata").filter(metadata__slug="architecture").first()
    if architecture_section is None or not architecture_section.can_user_edit(request.user):
        raise PermissionDenied
    schema_sub_section = architecture_section.sub_sections.filter(slug="schemas").first()
    if schema_sub_section is None or not schema_sub_section.can_user_edit(request.user):
        raise PermissionDenied

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {}

    diagram_ids = []
    likec4_paths = []
    if "diagram_ids" in payload or "likec4_paths" in payload:
        raw_ids = payload.get("diagram_ids", [])
        raw_paths = payload.get("likec4_paths", [])
        if not isinstance(raw_ids, (list, tuple)) or not isinstance(raw_paths, (list, tuple)):
            raise Http404("Diagram not found.")
        try:
            diagram_ids = [uuid.UUID(str(raw).strip()) for raw in raw_ids]
        except (TypeError, ValueError, AttributeError):
            raise Http404("Diagram not found.") from None
        likec4_paths = [_normalize_likec4_path(raw) for raw in raw_paths]
        if any(not path for path in likec4_paths):
            raise Http404("Diagram not found.")
        diagram_ids = list(dict.fromkeys(diagram_ids))
        likec4_paths = list(dict.fromkeys(likec4_paths))
    else:
        schemas_part = schema_sub_section.parts.filter(key="schemas").first()
        if schemas_part is not None:
            try:
                references = list(iter_diagram_references(schemas_part.config, schemas_part.value or []))
            except ValidationError:
                raise Http404("Diagram not found.") from None
            diagram_ids = list(dict.fromkeys(
                identifier for kind, _index, _key, identifier in references if kind == "drawio"
            ))
            likec4_paths = list(dict.fromkeys(
                identifier for kind, _index, _key, identifier in references if kind == "likec4"
            ))
    if not diagram_ids and not likec4_paths:
        return JsonResponse(
            {"ok": False, "error": "missing_diagrams", "message": "Aucun diagramme à analyser."},
            status=400,
        )

    try:
        # Resolve every reference inside this DAT before the first source read or
        # renderer request. Mixed authorized and unauthorized lists fail closed.
        diagrams = [get_dat_diagram(DrawIODiagram, dat, pk=identifier) for identifier in diagram_ids]
        likec4_diagrams = [
            get_dat_diagram(LikeC4Diagram, dat, storage_path=storage_path)
            for storage_path in likec4_paths
        ]
    except Http404:
        raise Http404("Diagram not found.") from None

    briques_rows: list[dict[str, str]] = []
    flux_rows: list[dict[str, str]] = []
    try:
        for diagram in diagrams:
            diagram_xml = diagram.read_xml() or ""
            briques, fluxes = parse_architecture_diagram(diagram_xml, deduplicate=False)
            if briques:
                briques_rows.extend(briques)
            if fluxes:
                flux_rows.extend(fluxes)
    except MultifluxExpansionLimitExceeded:
        return JsonResponse({"ok": False, "error": "graph_too_large"}, status=413)
    if likec4_diagrams:
        for diagram in likec4_diagrams:
            likec4_payload = _fetch_likec4_flow_matrix(diagram)
            if likec4_payload and likec4_payload.get("error") == "graph_too_large":
                return JsonResponse({"ok": False, "error": "graph_too_large"}, status=413)
            if not likec4_payload:
                continue
            briques, fluxes = _likec4_rows_from_flow_matrix(likec4_payload)
            if briques:
                briques_rows.extend(briques)
            if fluxes:
                flux_rows.extend(fluxes)
    briques_rows, flux_rows = dedupe_architecture_rows(briques_rows, flux_rows)

    briques_sub_section = architecture_section.sub_sections.filter(slug="briques-techniques").first()
    flux_sub_section = architecture_section.sub_sections.filter(slug="flux").first()
    if briques_sub_section is None or flux_sub_section is None:
        return JsonResponse(
            {"ok": False, "error": "missing_sections", "message": "Sous-section introuvable."},
            status=400,
        )
    if not briques_sub_section.can_user_edit(request.user) or not flux_sub_section.can_user_edit(request.user):
        raise PermissionDenied

    briques_part = briques_sub_section.parts.filter(key="briques").first()
    flux_part = flux_sub_section.parts.filter(key="flux").first()
    if briques_part is None or flux_part is None:
        return JsonResponse(
            {"ok": False, "error": "missing_parts", "message": "Configuration du tableau introuvable."},
            status=400,
        )

    changes_by_sub_section: dict[str, dict[str, dict[str, str]]] = {}
    updated_briques, briques_changes = _update_repeater_part(briques_part, briques_rows)
    updated_flux, flux_changes = _update_repeater_part(flux_part, flux_rows)
    if updated_briques:
        changes_by_sub_section[briques_sub_section.slug] = briques_changes
    if updated_flux:
        changes_by_sub_section[flux_sub_section.slug] = flux_changes

    if changes_by_sub_section:
        actor_display = format_user_display(request.user)
        for sub_section_slug, changes in changes_by_sub_section.items():
            sub_section = briques_sub_section if sub_section_slug == briques_sub_section.slug else flux_sub_section
            DATHistory.objects.create(
                dat=dat,
                action=DATHistoryAction.SECTION_UPDATED,
                performed_by=request.user,
                performed_by_display=actor_display,
                details={
                    "section": {"slug": architecture_section.slug, "title": architecture_section.title},
                    "sub_section": {"slug": sub_section.slug, "title": sub_section.title},
                    "changes": changes,
                },
            )
        refresh_dat_status(dat, actor=request.user, force_in_progress=True)

    sub_sections_html: dict[str, str] = {}
    if updated_briques:
        sub_sections_html[briques_sub_section.slug] = render_sub_section_snippet(
            dat, request.user, architecture_section.slug, briques_sub_section.slug
        )
    if updated_flux:
        sub_sections_html[flux_sub_section.slug] = render_sub_section_snippet(
            dat, request.user, architecture_section.slug, flux_sub_section.slug
        )

    total_flux = len(flux_rows)
    total_briques = len(briques_rows)
    if total_flux or total_briques:
        message = f"Analyse terminée : {total_flux} flux, {total_briques} brique(s) détectée(s)."
    else:
        message = "Analyse terminée : aucun flux ou brique détecté."

    return JsonResponse(
        {
            "ok": True,
            "message": message,
            "parsed": {"flux": total_flux, "briques": total_briques},
            "updated": {"flux": updated_flux, "briques": updated_briques},
            "sub_sections": sub_sections_html,
        }
    )

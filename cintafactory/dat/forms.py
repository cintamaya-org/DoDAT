# SPDX-FileCopyrightText: 2026 Cintamaya <contact@cintamaya.com>
# SPDX-FileCopyrightText: 2026 Baptiste COQUELET <github.com/BaptisteCoquelet>
# SPDX-License-Identifier: AGPL-3.0-only

from __future__ import annotations

import json
import uuid
from typing import Dict, List, Optional, Set

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils.safestring import mark_safe

from cintafactory.select_options import MAX_REMOTE_SELECT_RESULTS

from users.models import Role
from diagrams.references import prepare_diagram_references

from .constants import (
    DAT_PORTEUR_ROLE_SLUG,
    DAT_REQUIRED_PARTICIPANT_ROLE_LABELS,
    DAT_REQUIRED_PARTICIPANT_ROLE_SLUGS,
)
from .models import Application, DAT, DATParticipant, DATPart, DATPartEntryType, DATSubSection
from .versioning import DATReferenceError, validate_reference
from workflows.services import workflow_initial_state, workflow_permission_roles_for_state


class RepeatableTableWidget(forms.Widget):
    template_name = "dat/widgets/repeater.html"

    def __init__(
        self,
        *,
        columns: list[dict],
        min_rows: int | None = None,
        max_rows: int | None = None,
        allow_row_addition: bool = True,
        allow_row_removal: bool = True,
        attrs: Optional[dict] = None,
    ):
        super().__init__(attrs)
        self.columns = columns or []
        self.min_rows = min_rows
        self.max_rows = max_rows
        self.allow_row_addition = allow_row_addition
        self.allow_row_removal = allow_row_removal

    def format_value(self, value):
        if value in (None, "", []):
            return []
        return value

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        serialised_value = value
        if isinstance(serialised_value, str):
            try:
                serialised_value = json.loads(serialised_value)
            except json.JSONDecodeError:
                serialised_value = []
        if not serialised_value:
            serialised_value = []
        context["widget"]["columns"] = self.columns
        context["widget"]["columns_json"] = json.dumps(self.columns, ensure_ascii=False)
        context["widget"]["value"] = serialised_value
        context["widget"]["value_json"] = json.dumps(serialised_value, ensure_ascii=False)
        context["widget"]["min_rows"] = self.min_rows
        context["widget"]["max_rows"] = self.max_rows
        context["widget"]["allow_row_addition"] = self.allow_row_addition
        context["widget"]["allow_row_removal"] = self.allow_row_removal
        return context


class MaterialCheckboxSelectMultiple(forms.CheckboxSelectMultiple):
    """
    Custom checkbox group aligned with Material Design markup.
    """

    template_name = "dat/widgets/material_checkbox_select.html"
    option_template_name = "dat/widgets/material_checkbox_option.html"


class MaterialRadioSelect(forms.RadioSelect):
    """
    Custom radio group aligned with Material Design markup.
    """

    template_name = "dat/widgets/material_radio_select.html"
    option_template_name = "dat/widgets/material_radio_option.html"


def _attach_drawio_support(entry: DATPart, widget: RepeatableTableWidget) -> None:
    sub_section = getattr(entry, "sub_section", None)
    section = getattr(sub_section, "section", None)
    dat = getattr(section, "dat", None)
    if not (sub_section and section and dat):
        return
    columns = widget.columns or []
    has_drawio_column = any(isinstance(col, dict) and col.get("drawio") for col in columns)
    if not has_drawio_column:
        return
    attrs = widget.attrs or {}
    attrs["data_drawio_create_url"] = reverse("dat:schema_create_diagram", args=[dat.pk])
    attrs["data_dat_id"] = str(dat.pk)
    attrs["data_diagram_section_id"] = str(section.pk)
    attrs["data_likec4_create_url"] = reverse("diagrams:likec4_create")
    archforge_enabled = bool(
        getattr(settings, "ARCHFORGE_INTERNAL_URL", "")
        and getattr(settings, "ARCHFORGE_CONNECTOR_SECRET", "")
    )
    attrs["data_archforge_enabled"] = archforge_enabled
    if archforge_enabled:
        attrs["data_archforge_embed_url"] = reverse("archforge_proxy_root")
    else:
        attrs.pop("data_archforge_embed_url", None)
    attrs["data_drawio_section_slug"] = section.slug
    attrs["data_drawio_sub_section_slug"] = sub_section.slug
    placeholder_uuid = uuid.UUID(int=0)
    placeholder_segment = f"/{placeholder_uuid}/"
    edit_template = reverse("diagrams:edit", kwargs={"pk": placeholder_uuid}).replace(
        placeholder_segment, "/{id}/"
    )
    detail_template = reverse("diagrams:detail", kwargs={"pk": placeholder_uuid}).replace(
        placeholder_segment, "/{id}/"
    )
    attrs["data_drawio_edit_template"] = edit_template
    attrs["data_drawio_detail_template"] = detail_template
    import_template = reverse("diagrams:import_xml", kwargs={"pk": placeholder_uuid}).replace(
        placeholder_segment, "/{id}/"
    )
    export_template = reverse("diagrams:export_xml", kwargs={"pk": placeholder_uuid}).replace(
        placeholder_segment, "/{id}/"
    )
    attrs["data_drawio_import_template"] = import_template
    attrs["data_drawio_export_template"] = export_template
    attrs["data_likec4_export_template"] = reverse("diagrams:likec4_export")
    attrs["data_likec4_views_template"] = reverse("diagrams:likec4_views")
    attrs["data_likec4_import_url"] = reverse("diagrams:likec4_import")
    attrs["data_likec4_png_public_prefix"] = reverse("diagrams:likec4_png")
    # Mark every Draw.io-enabled repeater so the bulk import UI can attach to it.
    attrs["data_schema_repeater"] = "true"
    widget.attrs = attrs


class DATReferenceForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "application" in self.fields:
            self.fields["application"].label_from_instance = Application.name_with_code
        field = self.fields.get("reference")
        if field is not None:
            field.strip = False  # Keep the exact spelling of an unchanged legacy reference.
            field.required = not self.instance._state.adding and bool(self.instance.reference)
            field.help_text = (
                "Laissez vide pour attribuer la prochaine version de cette application (001, 002…)."
                if self.instance._state.adding else "Cette référence change uniquement sur saisie manuelle."
            )

    def clean(self):
        cleaned = super().clean()
        application = cleaned.get("application")
        if application is None or "reference" not in cleaned:
            return cleaned
        value = cleaned["reference"]
        original = None if self.instance._state.adding else self.instance
        try:
            cleaned["reference"] = validate_reference(application.pk, value, original=original)
        except DATReferenceError as exc:
            self.add_error("reference", exc)
        return cleaned

    def _get_validation_exclusions(self):
        excluded = super()._get_validation_exclusions()
        if self.instance._state.adding and not self.cleaned_data.get("reference"):
            # The final reference only exists once the application counter is locked.
            excluded.add("reference")
        return excluded

    class Meta:
        model = DAT
        fields = "__all__"


class DATForm(DATReferenceForm):
    participant_field_prefix = "participant_"

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)

        self._participant_roles: Dict[str, Role] = {}
        self._participant_field_names: Dict[str, str] = {}
        self._participant_labels: Dict[str, str] = {}
        self._participant_field_order: List[str] = []
        self._pending_participant_assignments: Optional[Dict[str, object]] = None
        self._roles_without_users: List[str] = []
        self._approval_role_slugs = None
        self._required_roles: Set[str] = self._determine_required_roles()

        if "application" in self.fields:
            application_field = self.fields["application"]
            application_field.widget.attrs.update(
                {
                    "class": "browser-default",
                    "data-application-picker": "true",
                    "data-remote-select-url": reverse("dat:application_options"),
                    "data-remote-select-limit": str(MAX_REMOTE_SELECT_RESULTS),
                    "data-remote-select-placeholder": "Rechercher une application (code ou nom)",
                    "data-remote-select-lazy": "true",
                }
            )

            raw_application = (
                self.data.get(self.add_prefix("application"))
                if self.is_bound
                else self.initial.get("application", getattr(self.instance, "application_id", None))
            )
            if hasattr(raw_application, "pk"):
                raw_application = raw_application.pk
            selected_application = None
            if raw_application:
                try:
                    selected_application = application_field.queryset.filter(pk=raw_application).first()
                except (TypeError, ValueError, ValidationError):
                    selected_application = None

            application_choices = []
            if application_field.empty_label is not None:
                application_choices.append(("", application_field.empty_label))
            if selected_application is not None:
                application_choices.append(
                    (selected_application.pk, application_field.label_from_instance(selected_application))
                )
            application_field.choices = application_choices
            self.fields["application"].help_text = mark_safe(
                '<div class="application-field-actions">'
                '<a class="btn waves-effect waves-light cinta-btn-primary" '
                'href="/dat/manage/applications/crud/add/" target="_blank" rel="noopener">'
                '<i class="material-icons left" aria-hidden="true">add_circle</i>Créer une application</a>'
                "</div>"
            )

        self._initialise_participant_fields()

        if "owner" in self.fields:
            self.fields["owner"].required = False
            self.fields["owner"].disabled = True
            self.fields["owner"].help_text = (
                "(TMP) Le porteur de la demande determine automatiquement le responsable."
            )
            porteur_initial = None
            porteur_field_name = self._participant_field_names.get(DAT_PORTEUR_ROLE_SLUG)
            if porteur_field_name and porteur_field_name in self.initial:
                porteur_initial = self.initial[porteur_field_name]
            elif self.instance.pk and self.instance.owner_id:
                porteur_initial = self.instance.owner
            elif self.user is not None:
                porteur_initial = self.user
            if porteur_initial is not None:
                self.initial.setdefault("owner", porteur_initial)
        if "status" in self.fields:
            self.fields["status"].disabled = True
            self.fields["status"].help_text = "(TMP) Le statut est defini automatiquement en fonction de l'avancement."
        if "secure_export_requires_dual_admin_approval" in self.fields:
            self.fields["secure_export_requires_dual_admin_approval"].label = (
                "Sécurité double approbation pour l'export du DAT"
            )
            self.fields["secure_export_requires_dual_admin_approval"].help_text = (
                "Si activé, 2 administrateurs DAT doivent approuver avant export JSON/PDF."
            )

    @classmethod
    def participant_field_name(cls, role_slug: str) -> str:
        safe_slug = role_slug.replace("-", "_")
        return f"{cls.participant_field_prefix}{safe_slug}"

    def _determine_required_roles(self) -> Set[str]:
        from workflows.graph_config import participant_role_slugs
        self._approval_role_slugs = participant_role_slugs(self.instance)
        if self._approval_role_slugs is not None:
            return {DAT_PORTEUR_ROLE_SLUG}
        current_status = getattr(self.instance, "status", None)
        if not current_status:
            current_status = workflow_initial_state()
        required = set(workflow_permission_roles_for_state(current_status))
        required.add(DAT_PORTEUR_ROLE_SLUG)
        return required

    def _initialise_participant_fields(self) -> None:
        UserModel = get_user_model()
        role_slugs = tuple(dict.fromkeys((*DAT_REQUIRED_PARTICIPANT_ROLE_SLUGS, *(self._approval_role_slugs or ()))))
        roles = Role.objects.filter(slug__in=role_slugs)
        role_map = {role.slug: role for role in roles}

        existing_participants: Dict[str, DATParticipant] = {}
        if self.instance.pk:
            for participant in self.instance.participants.select_related("role", "user"):
                role = participant.role
                if role and role.slug in role_slugs:
                    existing_participants.setdefault(role.slug, participant)

        for slug in role_slugs:
            field_name = self.participant_field_name(slug)
            role = role_map.get(slug)
            label = role.name if role else DAT_REQUIRED_PARTICIPANT_ROLE_LABELS.get(slug, slug)
            queryset = UserModel.objects.filter(role__slug=slug).order_by("username")
            extra_user_ids = set()
            if slug == DAT_PORTEUR_ROLE_SLUG and self.user is not None:
                extra_user_ids.add(self.user.pk)
            existing = existing_participants.get(slug)
            if existing and existing.user_id:
                extra_user_ids.add(existing.user_id)
            if slug == DAT_PORTEUR_ROLE_SLUG and self.instance.pk and self.instance.owner_id:
                extra_user_ids.add(self.instance.owner_id)
            if extra_user_ids:
                queryset = queryset | UserModel.objects.filter(pk__in=extra_user_ids)
                queryset = queryset.distinct()
            is_required = slug in self._required_roles

            field = forms.ModelChoiceField(
                queryset=queryset,
                required=is_required,
                label=label,
                help_text="Selectionnez l'utilisateur responsable pour ce role.",
            )
            if not is_required:
                field.empty_label = "---------"
            else:
                field.empty_label = None

            if not queryset.exists():
                if is_required:
                    self._roles_without_users.append(slug)
                    field.help_text = "Aucun utilisateur disponible pour ce role."
                field.required = False

            if slug == DAT_PORTEUR_ROLE_SLUG:
                field.required = False
                field.empty_label = None
                field.disabled = True
                field.help_text = "Le porteur de la demande correspond automatiquement au createur du DAT."

            self.fields[field_name] = field
            self._participant_field_names[slug] = field_name
            self._participant_labels[slug] = label
            self._participant_field_order.append(field_name)
            if role:
                self._participant_roles[slug] = role

            participant = existing_participants.get(slug)
            if participant:
                self.initial[field_name] = participant.user
            elif slug == DAT_PORTEUR_ROLE_SLUG:
                if self.instance.pk and self.instance.owner_id:
                    self.initial[field_name] = self.instance.owner
                elif self.user is not None:
                    self.initial[field_name] = self.user

    def participant_field_names(self) -> List[str]:
        return list(self._participant_field_order)

    def clean(self):
        cleaned_data = super().clean()

        porteur_field_name = self._participant_field_names.get(DAT_PORTEUR_ROLE_SLUG)
        if porteur_field_name and DAT_PORTEUR_ROLE_SLUG not in self._roles_without_users:
            porteur_value = cleaned_data.get(porteur_field_name)
            if porteur_field_name in self.data:
                raw_value = self.data.get(porteur_field_name)
                if raw_value not in (None, ""):
                    try:
                        selected = self.fields[porteur_field_name].queryset.get(pk=raw_value)
                        if porteur_value is None or getattr(porteur_value, "pk", None) != selected.pk:
                            porteur_value = selected
                            cleaned_data[porteur_field_name] = selected
                    except Exception:
                        pass
            if porteur_value is None:
                if self.instance.pk and self.instance.owner_id:
                    cleaned_data[porteur_field_name] = self.instance.owner
                elif self.user is not None:
                    cleaned_data[porteur_field_name] = self.user

        missing_roles: List[str] = []
        for slug, field_name in self._participant_field_names.items():
            if slug not in self._required_roles:
                continue
            if slug in self._roles_without_users:
                continue
            if field_name in self.errors:
                continue
            if cleaned_data.get(field_name) is None:
                missing_roles.append(slug)

        for slug in missing_roles:
            field_name = self._participant_field_names[slug]
            label = self._participant_labels.get(slug, slug)
            self.add_error(
                field_name,
                f"Selectionnez un utilisateur pour le role {label}.",
            )

        if self._roles_without_users:
            labels = [self._participant_labels.get(slug, slug) for slug in self._roles_without_users]
            self.add_error(
                None,
                "Aucun utilisateur n'est disponible pour les roles suivants : "
                + ", ".join(labels),
            )

        return cleaned_data

    def _collect_participant_assignments(self) -> Dict[str, object]:
        assignments: Dict[str, object] = {}
        for slug, field_name in self._participant_field_names.items():
            user = self.cleaned_data.get(field_name)
            if user is not None:
                assignments[slug] = user
        return assignments

    @transaction.atomic
    def save(self, commit=True):
        instance = super().save(commit=False)
        assignments = self._collect_participant_assignments()

        porteur_user = assignments.get(DAT_PORTEUR_ROLE_SLUG)

        if self.user is not None:
            instance._history_actor = self.user  # type: ignore[attr-defined]
        if not instance.pk:
            if self.user is not None and not getattr(instance, "created_by_id", None):
                instance.created_by = self.user
            if porteur_user is not None:
                instance.owner = porteur_user
            elif self.user is not None:
                instance.owner = self.user
            instance.status = workflow_initial_state()
            instance._workflow_initial_state = instance.status  # type: ignore[attr-defined]
        else:
            if porteur_user is not None and porteur_user != instance.owner:
                instance.owner = porteur_user

        if commit:
            instance.save()
            self._save_participants(instance, assignments)
        else:
            self._pending_participant_assignments = assignments
        return instance

    def save_m2m(self):
        super().save_m2m()
        if self._pending_participant_assignments is not None:
            self._save_participants(self.instance, self._pending_participant_assignments)
            self._pending_participant_assignments = None

    def _save_participants(self, instance: DAT, assignments: Dict[str, object]) -> None:
        from workflows.graph_engine import content_mutation
        with content_mutation(instance.pk, allow_terminal_metadata=True):
            self._save_dat_roles(instance, assignments)

    def _save_dat_roles(self, instance: DAT, assignments: Dict[str, object]) -> None:
        if not assignments:
            return

        existing_participants = {
            participant.role.slug: participant
            for participant in instance.participants.select_related("role")
            if participant.role and participant.role.slug in self._participant_field_names
        }

        for slug, user in assignments.items():
            role = self._participant_roles.get(slug)
            if role is None:
                continue
            participant = existing_participants.get(slug)
            user_id = getattr(user, "id", None)
            if participant:
                if participant.user_id != user_id:
                    participant.user = user
                    participant.save(update_fields=["user"])
            else:
                DATParticipant.objects.create(dat=instance, role=role, user=user)

        removable_slugs = set(existing_participants) - set(assignments)
        if removable_slugs:
            for participant in instance.participants.filter(role__slug__in=removable_slugs):
                participant.delete()

    class Meta:
        model = DAT
        fields = [
            "application",
            "reference",
            "title",
            "description",
            "status",
            "owner",
            "secure_export_requires_dual_admin_approval",
        ]
        labels = {
            "reference": "Référence",
            "title": "Titre",
        }


def build_dat_part_field(entry: DATPart) -> forms.Field:
    """
    Construct a Django form field matching the DAT part configuration.
    """
    config = entry.config or {}
    help_text = config.get("help_text")
    required = entry.required
    field_kwargs = {"label": entry.label, "required": required, "help_text": help_text}

    choices = None
    widget_type = None
    multiple_choices = False
    if isinstance(config, dict):
        choices = config.get("choices")
        widget_type = config.get("widget")
        multiple_choices = bool(config.get("multiple"))
    if choices:
        choice_list = [
            (item.get("value"), item.get("label", item.get("value")))
            for item in choices
        ]
        if multiple_choices:
            widget = MaterialCheckboxSelectMultiple() if widget_type in ("checkbox", "checkboxes") else None
            return forms.MultipleChoiceField(choices=choice_list, widget=widget, **field_kwargs)
        widget = MaterialRadioSelect() if widget_type == "radio" else None
        return forms.ChoiceField(choices=choice_list, widget=widget, **field_kwargs)

    if entry.data_type == DATPartEntryType.TEXT:
        max_length = config.get("max_length") if isinstance(config, dict) else None
        if max_length:
            field_kwargs["max_length"] = max_length
        pattern = config.get("pattern") if isinstance(config, dict) else None
        pattern_message = config.get("pattern_message") if isinstance(config, dict) else None
        if pattern:
            validator = RegexValidator(regex=pattern, message=pattern_message or "Format invalide.")
            field_kwargs.setdefault("validators", []).append(validator)
            attrs = {"pattern": pattern, "title": pattern_message or "Format attendu."}
            field_kwargs.setdefault("widget", forms.TextInput(attrs=attrs))
        return forms.CharField(**field_kwargs)
    if entry.data_type == DATPartEntryType.LONG_TEXT:
        rows = config.get("rows") if isinstance(config, dict) else None
        attrs = {"rows": rows} if rows else {"style": "height:160px;"}
        existing_class = attrs.get("class", "").strip()
        extra_class = "materialize-textarea"
        attrs["class"] = f"{existing_class} {extra_class}".strip() if existing_class else extra_class
        field_kwargs["widget"] = forms.Textarea(attrs=attrs)
        return forms.CharField(**field_kwargs)
    if entry.data_type == DATPartEntryType.INTEGER:
        return forms.IntegerField(**field_kwargs)
    if entry.data_type == DATPartEntryType.DECIMAL:
        max_digits = 12
        decimal_places = 2
        if isinstance(config, dict):
            max_digits = config.get("max_digits", max_digits)
            decimal_places = config.get("decimal_places", decimal_places)
        return forms.DecimalField(
            max_digits=max_digits,
            decimal_places=decimal_places,
            **field_kwargs,
        )
    if entry.data_type == DATPartEntryType.DATE:
        field_kwargs["widget"] = forms.DateInput(attrs={"type": "date"})
        return forms.DateField(**field_kwargs)
    if entry.data_type == DATPartEntryType.BOOLEAN:
        field_kwargs["required"] = False
        return forms.BooleanField(**field_kwargs)
    if entry.data_type == DATPartEntryType.JSON:
        return forms.JSONField(**field_kwargs)
    if entry.data_type == DATPartEntryType.URL:
        return forms.URLField(**field_kwargs)
    if entry.data_type == DATPartEntryType.REPEATER:
        columns = config.get("columns", []) if isinstance(config, dict) else []
        min_rows = config.get("min_rows") if isinstance(config, dict) else None
        max_rows = config.get("max_rows") if isinstance(config, dict) else None
        allow_row_addition = config.get("allow_row_addition", True) if isinstance(config, dict) else True
        allow_row_removal = config.get("allow_row_removal", True) if isinstance(config, dict) else True
        widget = RepeatableTableWidget(
            columns=columns,
            min_rows=min_rows,
            max_rows=max_rows,
            allow_row_addition=allow_row_addition,
            allow_row_removal=allow_row_removal,
        )
        _attach_drawio_support(entry, widget)
        return forms.JSONField(
            required=False,
            widget=widget,
            label=entry.label,
            help_text=help_text,
        )
    return forms.CharField(**field_kwargs)


class DATSubSectionForm(forms.Form):
    """
    Form that exposes entries for a single DAT sub-section.
    """

    def __init__(self, sub_section: DATSubSection, *args, user=None, proposed_values=None, **kwargs):
        self.sub_section = sub_section
        self.user = user
        self.entries: list[dict[str, object]] = []
        super().__init__(*args, **kwargs)
        parts = sub_section.parts.order_by("order", "id")
        if proposed_values is not None:
            parts = parts.filter(pk__in=proposed_values)
        for part in parts:
            field_name = part.form_field_name()
            field = build_dat_part_field(part)
            self.fields[field_name] = field
            initial_value = part.initial_value() if proposed_values is None else proposed_values[str(part.pk)]
            if initial_value is not None:
                self.initial[field_name] = initial_value
            self.entries.append(
                {
                    "entry": part,
                    "field_name": field_name,
                }
            )

    def iter_entries(self):
        for item in self.entries:
            field_name = item["field_name"]
            yield {
                "entry": item["entry"],
                "field": self[field_name],
                "field_name": field_name,
            }

    def clean(self):
        cleaned = super().clean()
        for entry_info in self.entries:
            name = entry_info["field_name"]
            if name not in cleaned:
                continue
            entry = entry_info["entry"]
            try:
                prepare_diagram_references(entry, entry.prepare_value(cleaned[name]), self.user)
            except forms.ValidationError as exc:
                self.add_error(name, exc)
        return cleaned

    def save(self):
        from workflows.graph_engine import content_mutation
        with content_mutation(self.sub_section.section.dat_id):
            return self._save_entries()

    @transaction.atomic
    def _save_entries(self):
        if not self.is_valid():
            raise ValueError("Cannot save an invalid form.")
        changes: dict[str, dict[str, str]] = {}
        # Revalidate the entire submission before attaching or reading any source.
        pending = []
        for entry_info in self.entries:
            entry = entry_info["entry"]
            name = entry_info["field_name"]
            if name in self.cleaned_data:
                prepared = entry.prepare_value(self.cleaned_data[name])
                prepare_diagram_references(entry, prepared, self.user)
                pending.append((entry, prepared))
        copies = {}
        for entry, prepared in pending:
            prepared = prepare_diagram_references(entry, prepared, self.user, attach=True, copies=copies)
            if prepared == entry.value:
                continue
            before_display = entry.render_value(entry.value)
            entry.update_value(prepared)
            after_display = entry.render_value(entry.value)
            if entry.data_type == DATPartEntryType.REPEATER:
                before_display = json.dumps(before_display or [], ensure_ascii=False)
                after_display = json.dumps(after_display or [], ensure_ascii=False)
            changes[entry.key] = {
                "label": entry.label,
                "part": self.sub_section.title,
                "from": before_display,
                "to": after_display,
            }
        return changes


class DATImportForm(forms.Form):
    data_file = forms.FileField(label="Fichier JSON du DAT")
    reference_override = forms.CharField(
        label="Référence du DAT",
        help_text="Laissez vide pour utiliser la référence du fichier. Si elle est absente, la version est attribuée automatiquement.",
        max_length=DAT._meta.get_field("reference").max_length,
        required=False,
        widget=forms.TextInput(attrs={"class": "validate"}),
    )

    def clean_data_file(self):
        uploaded = self.cleaned_data.get("data_file")
        if not uploaded:
            return uploaded
        try:
            content = uploaded.read().decode("utf-8")
        except UnicodeDecodeError:
            raise forms.ValidationError("Le fichier doit être encodé en UTF-8.")
        try:
            payload = json.loads(content or "{}")
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Le contenu du fichier n'est pas un JSON valide: {exc}") from exc
        if not isinstance(payload, dict):
            raise forms.ValidationError("Le fichier importé doit contenir un objet JSON.")
        self.cleaned_data["payload"] = payload
        uploaded.seek(0)
        return uploaded

    @property
    def payload(self):
        return self.cleaned_data.get("payload")

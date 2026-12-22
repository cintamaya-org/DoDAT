# SPDX-License-Identifier: AGPL-3.0-only

import hashlib
import hmac
import json
import uuid
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import Client, TestCase, override_settings

from dat.models import (
    Application,
    DAT,
    DATAdmin,
    DATParticipant,
    DATSection,
    DATSectionMetadata,
    DATSectionParticipant,
    DATSectionResponsible,
    DATSubSection,
    DATPart,
    DATPartEntryType,
)
from diagrams.access import (
    bind_diagram,
    diagram_queryset_for_user,
    get_diagram_for_user,
    require_diagram_write,
)
from diagrams.models import DrawIODiagram, LikeC4Diagram
from diagrams.references import backfill_legacy_diagrams, prepare_diagram_references
from users.models import BusinessDirection, Role


class DiagramAuthorizationSecurityTests(TestCase):
    def setUp(self):
        self.workflow_check = mock.patch("diagrams.access.workflow_has_capability", return_value=False)
        self.workflow_check.start()
        self.addCleanup(self.workflow_check.stop)
        User = get_user_model()
        roles = {
            name: Role.objects.create(name=f"Diagram {name} role", slug=f"diagram-{name}-role")
            for name in ("owner", "viewer", "assignee", "dat-admin", "unrelated", "global-admin")
        }
        self.owner = User.objects.create_user(username="diagram-owner", role=roles["owner"])
        self.viewer = User.objects.create_user(username="diagram-viewer", role=roles["viewer"])
        self.assignee = User.objects.create_user(username="diagram-assignee", role=roles["assignee"])
        self.dat_admin = User.objects.create_user(username="diagram-dat-admin", role=roles["dat-admin"])
        self.unrelated = User.objects.create_user(username="diagram-unrelated", role=roles["unrelated"])
        self.global_admin = User.objects.create_superuser(
            username="diagram-global-admin", email="diagram-global@example.test", password="pwd",
            role=roles["global-admin"],
        )
        direction = BusinessDirection.objects.create(name="Diagram Direction", slug="diagram-direction")
        application = Application.objects.create(
            code="diagram-access-test", name="Diagram Access Test", business_direction=direction,
        )
        self.source_dat = DAT.objects.create(
            reference="DIAGRAM-SOURCE-DAT", title="Source DAT", application=application, owner=self.owner,
        )
        self.target_dat = DAT.objects.create(
            reference="DIAGRAM-TARGET-DAT", title="Target DAT", application=application, owner=self.assignee,
        )
        self.source_section = self._section(self.source_dat, "Source")
        self.target_section = self._section(self.target_dat, "Target")
        DATParticipant.objects.create(dat=self.source_dat, user=self.viewer, role=roles["viewer"])
        DATParticipant.objects.create(dat=self.source_dat, user=self.assignee, role=roles["assignee"])
        DATParticipant.objects.create(dat=self.target_dat, user=self.viewer, role=roles["viewer"])
        DATSectionResponsible.objects.create(dat=self.source_dat, section=self.source_section, user=self.assignee)
        DATSectionResponsible.objects.create(dat=self.target_dat, section=self.target_section, user=self.viewer)
        DATSectionParticipant.objects.create(dat=self.target_dat, section=self.target_section, user=self.viewer)
        DATAdmin.objects.create(dat=self.source_dat, user=self.dat_admin)
        self.linked = LikeC4Diagram.objects.create(
            title="Linked diagram", owner=self.owner, dat=self.source_dat,
            storage_path=f"diagrams/likec4/{uuid.uuid4()}/source.c4",
        )
        self.linked.sections.add(self.source_section)
        self.private = LikeC4Diagram.objects.create(
            title="Private diagram", owner=self.owner,
            storage_path=f"diagrams/likec4/{uuid.uuid4()}/source.c4",
        )

    def _section(self, dat, title):
        metadata = DATSectionMetadata.objects.create(
            title=title, slug=title.lower().replace(" ", "-"),
        )
        return DATSection.objects.create(dat=dat, metadata=metadata)

    def test_unlinked_c4_and_drawio_sources_are_owner_private(self):
        drawio = DrawIODiagram.objects.create(title="Private Draw.io", owner=self.owner)
        self.assertEqual(get_diagram_for_user(LikeC4Diagram, self.owner, pk=self.private.pk), self.private)
        self.assertEqual(get_diagram_for_user(DrawIODiagram, self.owner, pk=drawio.pk), drawio)
        for model, diagram in ((LikeC4Diagram, self.private), (DrawIODiagram, drawio)):
            with self.subTest(model=model.__name__):
                with self.assertRaises(Http404):
                    get_diagram_for_user(model, self.viewer, pk=diagram.pk)

    def test_dat_viewer_can_read_linked_diagram_but_cannot_edit_or_attach_it(self):
        self.assertTrue(diagram_queryset_for_user(LikeC4Diagram, self.viewer).filter(pk=self.linked.pk).exists())
        self.assertEqual(get_diagram_for_user(LikeC4Diagram, self.viewer, pk=self.linked.pk), self.linked)
        with self.assertRaises(PermissionDenied):
            require_diagram_write(self.linked, self.viewer)
        with self.assertRaises(PermissionDenied):
            bind_diagram(self.linked, self.target_section, self.viewer)

    def test_section_assignee_dat_admin_and_global_admin_can_edit(self):
        for user in (self.assignee, self.dat_admin, self.global_admin):
            with self.subTest(user=user.username):
                require_diagram_write(self.linked, user)

    def test_revoked_section_assignment_removes_write_access(self):
        require_diagram_write(self.linked, self.assignee)
        DATSectionResponsible.objects.filter(section=self.source_section).delete()
        with self.assertRaises(PermissionDenied):
            require_diagram_write(self.linked, self.assignee)

    @override_settings(ARCHFORGE_INTERNAL_URL="http://frontend-dodat", ARCHFORGE_CONNECTOR_SECRET="test-secret")
    @mock.patch("diagrams.archforge_connector._upstream.open")
    def test_archforge_checks_current_edit_access_for_embed_chat_and_history(self, upstream):
        diagram = DrawIODiagram.objects.create(title="Draw.io", owner=self.owner, dat=self.source_dat)
        diagram.sections.add(self.source_section)
        root = "/integrations/archforge/"
        query = {"diagram_id": diagram.pk, "mode": "dodat"}
        upstream.return_value.status = 200
        upstream.return_value.headers = {"Content-Type": "application/json", "Cache-Control": "public"}
        upstream.return_value.read.return_value = b"{}"

        self.assertEqual(self.client.get(root, query).status_code, 302)
        for user in (self.viewer, self.unrelated):
            self.client.force_login(user)
            for path in ("", "api/chats/chat/messages", "api/diagrams/workspace/versions"):
                with self.subTest(user=user.username, path=path):
                    self.assertEqual(self.client.get(root + path, query).status_code, 404)
        upstream.assert_not_called()

        self.client.force_login(self.assignee)
        self.assertEqual(self.client.get(root, query).status_code, 200)
        response = self.client.get(root + "api/chats/chat/messages", query)
        self.assertEqual(response.status_code, 200)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            upstream.call_args.args[0].get_header("X-dodat-diagram-id"), str(diagram.pk)
        )
        self.assertEqual(self.client.get(root + "index.html", query).status_code, 404)

        DATSectionResponsible.objects.filter(section=self.source_section).delete()
        upstream.reset_mock()
        self.assertEqual(self.client.get(root + "api/chats/chat/messages", query).status_code, 404)
        upstream.assert_not_called()

    @override_settings(ARCHFORGE_INTERNAL_URL="http://frontend-dodat", ARCHFORGE_CONNECTOR_SECRET="test-secret")
    @mock.patch("diagrams.archforge_connector._upstream.open")
    def test_archforge_settings_require_do_dat_superuser_and_csrf(self, upstream):
        client = Client(enforce_csrf_checks=True)
        settings_url = "/integrations/archforge/settings"
        prompts_url = settings_url + "/api/config/prompts"
        chat_providers_url = settings_url + "/api/config/chat-providers"
        endpoints_url = settings_url + "/api/config/providers/openrouter/endpoints"
        csrf_url = settings_url + "/api/csrf-token"
        staff = get_user_model().objects.create_user(username="settings-staff", is_staff=True, role=self.owner.role)

        for path in (settings_url, prompts_url, chat_providers_url, endpoints_url, csrf_url):
            self.assertEqual(client.get(path).status_code, 302)
        for user in (self.assignee, self.dat_admin, staff):
            client.force_login(user)
            for path in (settings_url, prompts_url, chat_providers_url, endpoints_url, csrf_url):
                with self.subTest(user=user.username, path=path):
                    self.assertEqual(client.get(path).status_code, 403)
        upstream.assert_not_called()

        client.force_login(self.global_admin)
        upstream.return_value.status = 200
        upstream.return_value.headers = {"Content-Type": "text/html"}
        upstream.return_value.read.return_value = b"<html>ArchForge app</html>"
        response = client.get(settings_url, {"tab": "advanced"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(upstream.call_args.args[0].full_url, "http://frontend-dodat/")
        upstream.reset_mock()

        payload = b'{"settings": []}'
        provider_payload = b'{"provider":"openai-api","enabled":true}'
        self.assertEqual(client.put(prompts_url, payload, content_type="application/json").status_code, 403)
        self.assertEqual(client.put(chat_providers_url, provider_payload, content_type="application/json").status_code, 403)
        token = client.get(csrf_url).json()["csrf_token"]
        self.assertEqual(client.delete(settings_url + "/api/diagrams", HTTP_X_CSRFTOKEN=token).status_code, 404)
        self.assertEqual(client.post(prompts_url, HTTP_X_CSRFTOKEN=token).status_code, 404)
        self.assertEqual(client.put(endpoints_url, "{}", content_type="application/json", HTTP_X_CSRFTOKEN=token).status_code, 404)
        upstream.assert_not_called()

        upstream.return_value.headers = {"Content-Type": "application/json"}
        upstream.return_value.read.return_value = b"[]"
        response = client.put(prompts_url, payload, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        forwarded = upstream.call_args.args[0]
        scope = "archforge-settings-v1"
        self.assertEqual(forwarded.full_url, "http://frontend-dodat/api/config/prompts")
        self.assertEqual(forwarded.data, payload)
        self.assertEqual(forwarded.get_header("X-dodat-diagram-id"), scope)
        signature_payload = "\n".join((
            forwarded.get_header("X-dodat-timestamp"), "PUT", "/api/config/prompts", str(self.global_admin.pk),
            scope, "application/json", hashlib.sha256(payload).hexdigest(),
        ))
        key = hmac.new(b"test-secret", scope.encode(), hashlib.sha256).hexdigest().encode()
        signature = hmac.new(key, signature_payload.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(forwarded.get_header("X-dodat-signature"), signature)

        self.assertEqual(client.get(chat_providers_url).status_code, 200)
        self.assertEqual(upstream.call_args.args[0].full_url, "http://frontend-dodat/api/config/chat-providers")
        self.assertEqual(client.get(endpoints_url, {"model": "deepseek/deepseek-v3"}).status_code, 200)
        forwarded = upstream.call_args.args[0]
        target = "/api/config/providers/openrouter/endpoints?model=deepseek%2Fdeepseek-v3"
        self.assertEqual(forwarded.full_url, "http://frontend-dodat" + target)
        self.assertEqual(forwarded.get_header("X-dodat-diagram-id"), scope)
        signature_payload = "\n".join((
            forwarded.get_header("X-dodat-timestamp"), "GET", target, str(self.global_admin.pk),
            scope, "", hashlib.sha256(b"").hexdigest(),
        ))
        signature = hmac.new(key, signature_payload.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(forwarded.get_header("X-dodat-signature"), signature)
        upstream.return_value.status = 204
        upstream.return_value.read.return_value = b""
        response = client.put(chat_providers_url, provider_payload, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 204)
        forwarded = upstream.call_args.args[0]
        self.assertEqual(forwarded.full_url, "http://frontend-dodat/api/config/chat-providers")
        self.assertEqual(forwarded.get_header("X-dodat-diagram-id"), scope)
        self.assertEqual(forwarded.data, provider_payload)

    @override_settings(
        ARCHFORGE_INTERNAL_URL="http://frontend-dodat",
        ARCHFORGE_CONNECTOR_SECRET="test-secret",
        DRAWIO_PUBLIC_URL="/diagrams/drawio/proxy/",
    )
    @mock.patch("diagrams.archforge_connector._upstream.open")
    def test_archforge_trusted_editor_config_and_csrf(self, upstream):
        diagram = DrawIODiagram.objects.create(title="Draw.io", owner=self.owner)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        root = "/integrations/archforge/api/"
        query = {"diagram_id": diagram.pk}
        config = client.get(
            root + "integrations/dodat/editor-config",
            {**query, "drawio_url": "https://other.example/editor"},
        )
        self.assertEqual(config.status_code, 200)
        drawio_url = config.json()["drawioUrl"]
        self.assertTrue(drawio_url.startswith("http://testserver/diagrams/drawio/proxy/?"))
        self.assertEqual(parse_qs(urlsplit(drawio_url).query)["archforgeBridge"], ["1"])
        session = parse_qs(urlsplit(drawio_url).query)["archforgeSession"]
        self.assertRegex(session[0], r"^[0-9a-f]{32}$")
        next_config = client.get(root + "integrations/dodat/editor-config", query)
        self.assertNotEqual(parse_qs(urlsplit(next_config.json()["drawioUrl"]).query)["archforgeSession"], session)
        url = root + f"chats/chat?diagram_id={diagram.pk}"
        self.assertEqual(client.put(url, "{}", content_type="application/json").status_code, 403)
        workspace = root + f"integrations/dodat/workspace?diagram_id={diagram.pk}"
        self.assertEqual(client.get(workspace).status_code, 405)
        self.assertEqual(client.post(workspace, "{}", content_type="application/json").status_code, 403)
        upstream.assert_not_called()
        token = client.get(root + "integrations/dodat/csrf-token", query).json()["csrf_token"]
        upstream.return_value.status = 200
        upstream.return_value.headers = {"Content-Type": "application/json"}
        upstream.return_value.read.return_value = b"{}"
        blank_graph = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>'
        populated_graph = blank_graph.replace("</root>", '<mxCell id="2" parent="1" value="Existing"/></root>')
        for stored_xml, expected_xml in (
            ("", blank_graph),
            ("<mxGraphModel/>", blank_graph),
            (populated_graph, populated_graph),
        ):
            with self.subTest(stored_xml=stored_xml):
                with mock.patch.object(DrawIODiagram, "read_xml", return_value=stored_xml):
                    result = client.post(
                        workspace, '{"name":"Other title","xml":"other"}',
                        content_type="application/json", headers={"X-CSRFToken": token},
                    )
                self.assertEqual(result.status_code, 200)
                self.assertEqual(
                    json.loads(upstream.call_args.args[0].data),
                    {"name": diagram.title, "xml": expected_xml},
                )

        diagram.xml_file.name = f"diagrams/{diagram.pk}/diagram.drawio"
        diagram.save(update_fields=["xml_file"])
        upstream.reset_mock()
        with mock.patch.object(DrawIODiagram, "read_xml", return_value=""):
            result = client.post(workspace, "{}", content_type="application/json", headers={"X-CSRFToken": token})
        self.assertEqual(result.status_code, 503)
        upstream.assert_not_called()

    @override_settings(ARCHFORGE_INTERNAL_URL="http://frontend-dodat", ARCHFORGE_CONNECTOR_SECRET="test-secret")
    @mock.patch("diagrams.archforge_connector._upstream.open")
    def test_archforge_event_stream_stops_when_edit_access_is_revoked(self, upstream):
        diagram = DrawIODiagram.objects.create(title="Draw.io", owner=self.owner, dat=self.source_dat)
        diagram.sections.add(self.source_section)
        self.client.force_login(self.assignee)
        upstream.return_value.status = 200
        upstream.return_value.headers = {"Content-Type": "text/event-stream"}
        upstream.return_value.read1.side_effect = [b"data: first\n\n", b"data: second\n\n", b""]
        response = self.client.get(
            "/integrations/archforge/api/diagrams/workspace/events", {"diagram_id": diagram.pk}
        )
        self.assertEqual(response.status_code, 200)
        stream = iter(response.streaming_content)
        self.assertEqual(next(stream), b"data: first\n\n")
        DATSectionResponsible.objects.filter(section=self.source_section).delete()
        self.assertEqual(list(stream), [])
        upstream.return_value.close.assert_called_once()

    def test_terminal_dat_blocks_edits_even_for_global_admin(self):
        with mock.patch("diagrams.access.workflow_has_capability", return_value=True):
            with self.assertRaises(PermissionDenied):
                require_diagram_write(self.linked, self.global_admin)

    def test_reading_from_another_dat_does_not_authorize_cross_dat_copy(self):
        sub_section = DATSubSection.objects.create(
            section=self.target_section, title="Schemas", slug="schemas",
        )
        part = DATPart.objects.create(
            sub_section=sub_section, key="schemas", label="Schemas",
            data_type=DATPartEntryType.REPEATER,
            config={
                "columns": [
                    {"key": "schema_systeme", "diagram_tool_key": "schema_systeme"},
                    {"key": "schema_reference", "diagram_reference_key": "schema_reference"},
                ],
            },
        )
        value = [{"schema_systeme": "LikeC4", "schema_reference": self.linked.storage_path}]
        with self.assertRaises(ValidationError):
            prepare_diagram_references(part, value, self.viewer, attach=True)


class DiagramAccessBackfillTests(TestCase):
    def test_dry_run_reports_unique_legacy_bindings_before_idempotent_apply(self):
        user = get_user_model().objects.create_user(username="backfill-owner")
        direction = BusinessDirection.objects.create(name="Backfill Direction", slug="backfill-direction")
        application = Application.objects.create(
            code="backfill-app", name="Backfill App", business_direction=direction,
        )
        dat = DAT.objects.create(
            reference="DIAGRAM-BACKFILL", title="Backfill", application=application, owner=user,
        )
        metadata = DATSectionMetadata.objects.create(
            title="Backfill Architecture", slug="backfill-architecture",
        )
        section = DATSection.objects.create(dat=dat, metadata=metadata)
        sub_section = DATSubSection.objects.create(section=section, title="Schemas", slug="schemas")
        drawio = DrawIODiagram.objects.create(title="Legacy Draw.io", owner=user)
        likec4_id = uuid.uuid4()
        likec4_path = f"diagrams/likec4/{likec4_id}/source.c4"
        likec4 = LikeC4Diagram.objects.create(
            id=likec4_id, title="Legacy C4", storage_path=likec4_path,
        )
        part = DATPart.objects.create(
            sub_section=sub_section,
            key="schemas",
            label="Schemas",
            data_type=DATPartEntryType.REPEATER,
            config={
                "columns": [
                    {"key": "diagram_id", "drawio": True},
                    {"diagram_tool_key": "engine", "diagram_reference_key": "path"},
                ],
            },
        )
        part.update_value([{
            "diagram_id": str(drawio.pk),
            "engine": "likec4",
            "path": likec4_path,
        }])

        report = backfill_legacy_diagrams(dry_run=True)

        self.assertEqual(report["bound"], 2)
        self.assertEqual(report["section_bindings"], 2)
        self.assertEqual(report["unresolved"], 0)
        drawio.refresh_from_db()
        likec4.refresh_from_db()
        self.assertIsNone(drawio.dat_id)
        self.assertFalse(drawio.sections.exists())
        self.assertIsNone(likec4.dat_id)
        self.assertFalse(likec4.sections.exists())

        applied = backfill_legacy_diagrams()
        self.assertEqual(applied["bound"], 2)
        self.assertEqual(applied["section_bindings"], 2)
        self.assertEqual(applied["unresolved"], 0)
        drawio.refresh_from_db()
        likec4.refresh_from_db()
        self.assertEqual(drawio.dat_id, dat.pk)
        self.assertEqual(likec4.dat_id, dat.pk)
        self.assertEqual(list(drawio.sections.values_list("pk", flat=True)), [section.pk])
        self.assertEqual(list(likec4.sections.values_list("pk", flat=True)), [section.pk])
        self.assertEqual(backfill_legacy_diagrams()["bound"], 0)

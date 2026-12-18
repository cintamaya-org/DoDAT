# SPDX-License-Identifier: AGPL-3.0-only

import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from django.contrib.auth import get_user_model
from django.http import Http404, JsonResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from dat.exporters import DATExportModelBuilder
from dat.models import DAT, Application, DATPart, DATPartEntryType
from dat.views import DatSubSectionUpdateView
from users.models import BusinessDirection
from workflows.graph_targets import TargetFacts

from . import doai, doai_proposals
from .middleware import RateLimitMiddleware


class DoAIGatewayTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = SimpleNamespace(pk=uuid4(), is_authenticated=True)
        self.dat = SimpleNamespace(pk=uuid4(), secure_export_requires_dual_admin_approval=False)
        self.conversation_id = uuid4()
        self.message = {"message": "Résumé", "request_id": str(uuid4())}

    def request(self, data=None):
        request = self.factory.post(f"/?dat={self.dat.pk}", self.message if data is None else data,
                                    content_type="application/json")
        request.user = self.user
        return request

    @override_settings(DOAI_INTERNAL_URL="", DOAI_CONNECTOR_SECRET="")
    def test_feature_flag_defaults_off(self):
        self.assertEqual(doai.template_context(None), {"doai_enabled": False})

    @override_settings(DOAI_CONNECTOR_SECRET="doai-contract-test-secret")
    def test_signature_matches_rust_contract(self):
        request = self.factory.post("/", {}, content_type="application/json")
        request.user = SimpleNamespace(pk=UUID(int=1))
        with patch.object(doai.time, "time", return_value=1234567890):
            headers = doai._signed_headers(request, "/api/conversations/", "general", b"{}")
        self.assertEqual(headers["X-DoAI-Signature"], "f913f268b8f9182476cd2bc86f90fb52ccc855e02fe7408ea1397a2c450df454")

    def test_protected_dat_never_calls_upstream(self):
        self.dat.secure_export_requires_dual_admin_approval = True
        with patch.object(doai, "_dat_from_request", return_value=self.dat), patch.object(doai, "_forward") as forward:
            response = doai.send_turn(self.request(), self.conversation_id)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(json.loads(response.content), {"error": "protected_dat"})
        forward.assert_not_called()

    def test_forward_uses_only_server_context(self):
        saved = {"sections": [{"title": "Architecture"}, {"title": "Exploitation"}]}
        with (
            patch.object(doai, "_dat_from_request", return_value=self.dat),
            patch.object(doai, "_dat_context", return_value=saved),
            patch.object(doai, "_forward", return_value=JsonResponse({})) as forward,
        ):
            self.assertEqual(doai.send_turn(self.request({**self.message, "context": {}}), self.conversation_id).status_code, 400)
            forward.assert_not_called()
            doai.send_turn(self.request(), self.conversation_id)
        self.assertEqual(forward.call_args.kwargs["scope"], str(self.dat.pk))
        self.assertEqual(forward.call_args.kwargs["payload"], {**self.message, "context": saved})

    @override_settings(DOAI_CONTEXT_MAX_BYTES=1024)
    def test_oversized_context_never_calls_upstream(self):
        with (
            patch.object(doai, "_dat_from_request", return_value=self.dat),
            patch.object(doai, "_dat_context", return_value={"description": "a" * 1024}),
            patch.object(doai, "_forward") as forward,
        ):
            self.assertEqual(doai.send_turn(self.request(), self.conversation_id).status_code, 413)
        forward.assert_not_called()

    def test_repeater_excludes_diagram_and_unrendered_columns(self):
        part = SimpleNamespace(
            data_type=DATPartEntryType.REPEATER,
            config={"columns": [
                {"key": "component", "label": "Brique"},
                {"key": "diagram", "render": "drawio_diagram"},
            ]},
            doai_latest_entries=[SimpleNamespace(resolved_value=[
                {"component": "<b>API</b>", "diagram": "private.xml", "internal": "hidden"},
            ])],
            render_value=lambda value: value,
        )
        self.assertEqual(doai._field_value(part), [{"Brique": "API"}])

    def test_asset_gateway_only_allows_expected_build_files(self):
        request = self.factory.get("/")
        request.user = self.user
        for path in ("../keys.js", "immutable/chunk.js.map", "immutable/.secret.js", "another%2Ffile.js"):
            with self.subTest(path=path), self.assertRaises(Http404):
                doai.app_asset(request, path)

    def test_asset_fetch_does_not_consume_user_chat_quota(self):
        config = {"is_static_exluded": True, "app": {"limit_per_ip_per_minute": 500, "limit_per_user_per_minute": 50}}
        middleware = RateLimitMiddleware(lambda request: JsonResponse({}))
        with patch("cintafactory.middleware.load_limit_config", return_value=config), patch.object(
            middleware, "_is_over_limit", return_value=False,
        ) as over_limit:
            asset = self.factory.get("/integrations/doai/_app/immutable/chunk.js")
            asset.user = self.user
            middleware(asset)
            self.assertEqual([call.args[1] for call in over_limit.call_args_list], ["ip"])
            over_limit.reset_mock()
            chat = self.factory.get("/integrations/doai/api/conversations/")
            chat.user = self.user
            middleware(chat)
            self.assertEqual([call.args[1] for call in over_limit.call_args_list], ["ip", "user"])


class DoAIAccessTests(TestCase):
    def test_existing_dat_history_is_blocked_after_access_is_revoked(self):
        owner = get_user_model().objects.create_user(username="doai-owner")
        direction = BusinessDirection.objects.create(name="DoAI test", slug="doai-test")
        application = Application.objects.create(code="DOAI", name="DoAI test", business_direction=direction)
        dat = DAT.objects.create(
            owner=owner, application=application, title="DoAI test",
            secure_export_requires_dual_admin_approval=False,
        )
        request = RequestFactory().get(f"/?dat={dat.pk}")
        request.user = owner
        conversation_id = uuid4()

        with patch.object(doai, "_forward", return_value=JsonResponse({})) as forward:
            self.assertEqual(doai.conversation(request, conversation_id).status_code, 200)
            DAT.objects.filter(pk=dat.pk).update(owner=None)
            with self.assertRaises(Http404):
                doai.conversation(request, conversation_id)
            self.assertEqual(forward.call_count, 1)


@override_settings(DOAI_INTERNAL_URL="http://doai.test", DOAI_CONNECTOR_SECRET="doai-proposals-test-secret")
class DoAIProposalTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="proposal-owner")
        direction = BusinessDirection.objects.create(name="Proposals", slug="proposals")
        application = Application.objects.create(code="DRAFT", name="Proposals", business_direction=direction)
        self.dat = DAT.objects.create(owner=self.owner, application=application, title="Draft DAT",
                                      secure_export_requires_dual_admin_approval=False)
        self.part = DATPart.objects.get(sub_section__section__dat=self.dat, key="nom_projet")
        self.part.update_value("Version enregistrée")
        self.id = uuid4()
        self.factory = RequestFactory()
        self.draft = {
            "id": str(self.id),
            "subsection_id": str(self.part.sub_section_id),
            "revision": 0,
            "fields": [{"id": str(self.part.pk), "version": doai_proposals.field_descriptor(self.part)["version"],
                        "value": "Version proposée"}],
        }

    def request(self, method="get", path="/", data=None):
        request = getattr(self.factory, method)(f"{path}?dat={self.dat.pk}", data=data or {})
        request.user = self.owner
        return request

    def test_edit_then_approve_exposes_content_to_exports_and_review_only_after_approval(self):
        def upstream(_request, _dat, _proposal_id=None, *, method="GET", payload=None):
            if method == "PATCH":
                self.assertEqual(payload["revision"], 0)
                self.draft.update(revision=1, fields=payload["fields"])
                return None
            return self.draft if _proposal_id else [self.draft]

        before = TargetFacts(self.dat).fingerprint({"dat": True})
        subsection = self.part.sub_section
        route = reverse("dat:sub_section_edit", args=[self.dat.pk, subsection.section.slug, subsection.slug])
        edit_query = f"{route}?proposal={self.id}"
        with patch.object(doai_proposals, "_upstream", side_effect=upstream):
            view = DatSubSectionUpdateView.as_view()
            kwargs = {"dat_pk": self.dat.pk, "section_slug": subsection.section.slug,
                      "sub_section_slug": subsection.slug}
            opening = self.factory.get(edit_query, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            opening.user = self.owner
            response = view(opening, **kwargs)
            self.assertEqual(response.status_code, 200)
            html = json.loads(response.content)["form_html"]
            self.assertIn("Version proposée", html)
            self.assertIn("Enregistrer le brouillon", html)
            editing = self.factory.post(edit_query, {self.part.form_field_name(): "Version corrigée",
                                                      "proposal_revision": "0"},
                                        HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            editing.user = self.owner
            response = view(editing, **kwargs)
            self.assertEqual(json.loads(response.content), {"success": True, "message": "Brouillon DoAI enregistré."})

            listing = doai_proposals.proposals(self.request())
            self.assertEqual(json.loads(listing.content)["proposals"][0]["fields"][0]["value"], "Version corrigée")
            self.assertEqual(DATPart.objects.get(pk=self.part.pk).value, "Version enregistrée")
            self.assertFalse(self.dat.history_entries.filter(pk=self.id).exists())
            self.assertNotIn("Version corrigée", json.dumps(DATExportModelBuilder().build(self.dat), ensure_ascii=False))
            self.assertEqual(TargetFacts(self.dat).fingerprint({"dat": True}), before)

            approval = self.request("post", data={"revision": "1"})
            self.assertEqual(doai_proposals.approve(approval, self.id).status_code, 200)
            self.assertEqual(doai_proposals.approve(approval, self.id).status_code, 200)
            self.assertEqual(self.dat.history_entries.filter(pk=self.id, performed_by=self.owner).count(), 1)
            self.assertEqual(DATPart.objects.get(pk=self.part.pk).value, "Version corrigée")
            self.assertIn("Version corrigée", json.dumps(DATExportModelBuilder().build(self.dat), ensure_ascii=False))
            self.assertNotEqual(TargetFacts(self.dat).fingerprint({"dat": True}), before)

    def test_stale_saved_content_cannot_be_overwritten(self):
        self.part.update_value("Modification plus récente")
        with patch.object(doai_proposals, "_upstream", return_value=self.draft):
            response = doai_proposals.approve(self.request("post", data={"revision": "0"}), self.id)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.dat.history_entries.filter(pk=self.id).exists())
        self.assertEqual(DATPart.objects.get(pk=self.part.pk).value, "Modification plus récente")

    def test_read_only_subsection_cannot_be_approved(self):
        part = DATPart.objects.filter(sub_section__section__dat=self.dat,
                                      sub_section__section__metadata__slug="architecture").first()
        self.assertFalse(part.sub_section.can_user_edit(self.owner))
        self.draft["subsection_id"] = str(part.sub_section_id)
        self.draft["fields"][0]["id"] = str(part.pk)
        with patch.object(doai_proposals, "_upstream", return_value=self.draft):
            response = doai_proposals.approve(self.request("post", data={"revision": "0"}), self.id)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.dat.history_entries.filter(pk=self.id).exists())

# SPDX-License-Identifier: AGPL-3.0-only

from django.urls import path

from . import doai, doai_proposals

app_name = "doai"

urlpatterns = [
    path("", doai.chat_page, name="chat"),
    path("embed/", doai.embed, name="embed"),
    path("bootstrap/", doai.bootstrap, name="bootstrap"),
    path("mascot/<str:name>", doai.mascot, name="mascot"),
    path("_app/<path:asset>", doai.app_asset, name="app_asset"),
    path("extension/<str:asset>", doai.extension_asset, name="extension_asset"),
    path("api/proposals/", doai_proposals.proposals, name="proposals"),
    path("api/proposals/<uuid:proposal_id>/approve/", doai_proposals.approve, name="approve_proposal"),
    path("api/proposals/<uuid:proposal_id>/discard/", doai_proposals.discard, name="discard_proposal"),
    path("api/conversations/", doai.conversations, name="conversations"),
    path("api/conversations/<uuid:conversation_id>/", doai.conversation, name="conversation"),
    path("api/conversations/<uuid:conversation_id>/turns/", doai.send_turn, name="send_turn"),
    path("api/import/", doai.import_files, name="import_files"),
]

"""Tests for the chat-discovery and message-read endpoints.

These exercise the read-first ``/chats`` and ``/users/{user_ref}/common-chats``
surface through the FastAPI TestClient with a mocked Telethon client manager
injected via ``app.dependency_overrides``. The suite stays fully offline: no
live Telegram account and no network. Empty, paginated, and permission-limited
cases are covered alongside structured-error and secret-safety checks.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.accounts import get_manager
from app.config import load_settings
from app.errors import ErrorCode
from app.main import create_app
from app.telegram import TelegramClientManager
from tests.conftest import (
    FakeChat,
    FakeDialog,
    FakeMessage,
    FakeMessageEmpty,
    FakeMessageReactions,
    FakeReactionCount,
    FakeReactionEmoji,
    FakeSentMessage,
    FakeTelethonClient,
    FakeUser,
    VALID_ENV,
)


def _client_with_manager(manager: TelegramClientManager) -> TestClient:
    """Build a TestClient whose chat routes use the given manager."""
    app = create_app()
    app.dependency_overrides[get_manager] = lambda: manager
    return TestClient(app)


def _manager(settings_env=None, **client_kwargs) -> TelegramClientManager:
    """Build a manager whose factory yields a scripted fake client.

    ``common_chats_request`` and ``reaction_request`` are overridden with
    sentinel factories so the common-chats and reaction paths never need a real
    Telethon request object. The reaction sentinel carries a ``kind`` marker so
    the fake client can dispatch it as a reaction request.
    """
    env = dict(VALID_ENV) if settings_env is None else dict(settings_env)
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    def common_chats_request(user, limit):
        # A plain sentinel; the fake client only records that it was called.
        return {"user": user, "limit": limit}

    def reaction_request(peer, message_id, emoji, big):
        # A sentinel carrying a ``kind`` marker so ``FakeTelethonClient`` can
        # tell a reaction request apart from the common-chats one.
        return {
            "kind": "reaction",
            "peer": peer,
            "message_id": message_id,
            "emoji": emoji,
            "big": big,
        }

    return TelegramClientManager(
        settings,
        client_factory=factory,
        common_chats_request=common_chats_request,
        reaction_request=reaction_request,
    )


def _flood_wait_error() -> Exception:
    """A FloodWaitError-shaped exception the error mapper recognizes by name."""

    class FloodWaitError(Exception):
        def __init__(self) -> None:
            super().__init__("flood")
            self.seconds = 30

    return FloodWaitError()


def _permission_error() -> Exception:
    """A ChatAdminRequiredError-shaped exception mapped to permission-denied."""

    class ChatAdminRequiredError(Exception):
        pass

    return ChatAdminRequiredError()


# --- GET /chats -------------------------------------------------------------


def test_list_chats_returns_paginated_envelope() -> None:
    dialogs = [
        FakeDialog(FakeChat(chat_id=-100, title="Group A")),
        FakeDialog(FakeChat(chat_id=-200, title="Group B")),
    ]
    client = _client_with_manager(_manager(dialogs=dialogs))
    resp = client.get("/chats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert isinstance(body["data"], list)
    assert {c["id"] for c in body["data"]} == {-100, -200}
    assert body["meta"]["limit"] == 50
    assert body["meta"]["offset"] == 0
    assert body["meta"]["has_more"] is False
    assert body["meta"]["count"] == 2
    # Stable id and the sanitized marker are present on each chat.
    assert all(c["sanitized"] is True for c in body["data"])


def test_list_chats_empty_case() -> None:
    client = _client_with_manager(_manager(dialogs=[]))
    body = client.get("/chats").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0
    assert body["meta"]["has_more"] is False


def test_list_chats_pagination_reports_has_more() -> None:
    dialogs = [
        FakeDialog(FakeChat(chat_id=-(i + 1) * 10, title=f"Chat {i}"))
        for i in range(5)
    ]
    client = _client_with_manager(_manager(dialogs=dialogs))
    # First page of 2 of 5 chats: more remain.
    page = client.get("/chats", params={"limit": 2, "offset": 0}).json()
    assert len(page["data"]) == 2
    assert page["meta"]["has_more"] is True
    # Last page: no more remain.
    last = client.get("/chats", params={"limit": 2, "offset": 4}).json()
    assert len(last["data"]) == 1
    assert last["meta"]["has_more"] is False


def test_list_chats_auth_required_when_not_logged_in() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/chats")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_list_chats_rejects_out_of_range_limit() -> None:
    client = _client_with_manager(_manager(dialogs=[]))
    resp = client.get("/chats", params={"limit": 0})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


# --- GET /chats/{chat_ref} --------------------------------------------------


def test_get_chat_returns_metadata() -> None:
    chat = FakeChat(chat_id=-100500, title="Engineering", megagroup=True)
    manager = _manager(entities={-100500: chat})
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100500")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["id"] == -100500
    assert data["title"] == "Engineering"
    assert data["type"] == "supergroup"
    assert data["sanitized"] is True


def test_get_chat_unknown_ref_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.get("/chats/@nonexistent")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_get_chat_invalid_ref_returns_validation_error() -> None:
    client = _client_with_manager(_manager(entities={}))
    # A token matching no supported ref form: parse_entity_ref rejects it.
    resp = client.get("/chats/!!!")
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


# --- GET /chats/{chat_ref}/messages -----------------------------------------


def test_list_messages_returns_paginated_envelope() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    messages = [
        FakeMessage(message_id=30, message="newest"),
        FakeMessage(message_id=29, message="middle"),
        FakeMessage(message_id=28, message="oldest"),
    ]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get("/chats/-100/messages").json()
    assert [m["id"] for m in body["data"]] == [30, 29, 28]
    assert body["meta"]["has_more"] is False
    assert all(m["sanitized"] is True for m in body["data"])


def test_list_messages_includes_reaction_counts() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    reactions = FakeMessageReactions(
        [FakeReactionCount(FakeReactionEmoji("👍"), 3)]
    )
    manager = _manager(
        entities={-100: chat},
        messages=[FakeMessage(message_id=30, reactions=reactions)],
    )
    client = _client_with_manager(manager)
    body = client.get("/chats/-100/messages").json()
    assert body["data"][0]["reactions"] == {
        "counts": [{"type": "emoji", "emoji": "👍", "count": 3}],
        "total_count": 3,
        "sanitized": True,
    }


def test_list_messages_empty_case() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}, messages=[]))
    body = client.get("/chats/-100/messages").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0
    assert body["meta"]["has_more"] is False


def test_list_messages_pagination_reports_has_more() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    messages = [
        FakeMessage(message_id=100 - i, message=f"m{i}") for i in range(6)
    ]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    page = client.get(
        "/chats/-100/messages", params={"limit": 2, "offset": 0}
    ).json()
    assert len(page["data"]) == 2
    assert page["meta"]["has_more"] is True


def test_list_messages_permission_limited_maps_to_403() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, get_messages_error=_permission_error()
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_list_messages_flood_wait_maps_to_429() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, get_messages_error=_flood_wait_error()
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages")
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"]["code"] == ErrorCode.telegram_flood_wait.value
    assert body["error"]["details"]["retry_after_seconds"] == 30


# --- GET /chats/{chat_ref}/messages/search ----------------------------------


def test_search_messages_filters_by_query() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    messages = [
        FakeMessage(message_id=3, message="deploy is green"),
        FakeMessage(message_id=2, message="lunch plans"),
        FakeMessage(message_id=1, message="deploy failed"),
    ]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get(
        "/chats/-100/messages/search", params={"q": "deploy"}
    ).json()
    assert {m["id"] for m in body["data"]} == {1, 3}
    assert body["meta"]["count"] == 2


def test_search_messages_includes_reaction_counts() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    reactions = FakeMessageReactions(
        [FakeReactionCount(FakeReactionEmoji("💡"), 4)]
    )
    messages = [FakeMessage(message_id=3, message="deploy", reactions=reactions)]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get(
        "/chats/-100/messages/search", params={"q": "deploy"}
    ).json()
    assert body["data"][0]["reactions"]["counts"] == [
        {"type": "emoji", "emoji": "💡", "count": 4}
    ]


def test_search_messages_empty_result() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    messages = [FakeMessage(message_id=1, message="hello")]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get(
        "/chats/-100/messages/search", params={"q": "nothingmatches"}
    ).json()
    assert body["data"] == []
    assert body["meta"]["has_more"] is False


def test_search_messages_requires_query() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.get("/chats/-100/messages/search")
    assert resp.status_code == 422


# --- GET /chats/{chat_ref}/messages/{message_id} ----------------------------


def test_get_message_returns_single_message() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    messages = [FakeMessage(message_id=42, message="the answer")]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get("/chats/-100/messages/42").json()
    assert body["data"]["id"] == 42
    assert body["data"]["text"] == "the answer"
    assert body["data"]["sanitized"] is True


def test_get_message_includes_reaction_counts() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    reactions = FakeMessageReactions(
        [FakeReactionCount(FakeReactionEmoji("🔥"), 2)]
    )
    messages = [FakeMessage(message_id=42, reactions=reactions)]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get("/chats/-100/messages/42").json()
    assert body["data"]["reactions"]["counts"] == [
        {"type": "emoji", "emoji": "🔥", "count": 2}
    ]


def test_get_message_missing_returns_404() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat}, messages=[])
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/999")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_get_message_deleted_returns_404() -> None:
    # Telethon returns a ``MessageEmpty`` (not ``None``) for a deleted message
    # fetched by id; it must map to a 404, not a bogus null-text "success".
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, messages=[FakeMessageEmpty(message_id=42)]
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/42")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_get_message_context_filters_deleted_messages() -> None:
    # A ``MessageEmpty`` inside the context window must be dropped, not
    # serialized into a bogus entry alongside the real messages.
    chat = FakeChat(chat_id=-100, title="Chat")
    messages = [
        FakeMessage(message_id=14, message="m14"),
        FakeMessage(message_id=13, message="m13"),
        FakeMessage(message_id=12, message="m12"),
        FakeMessageEmpty(message_id=11),
        FakeMessage(message_id=10, message="m10"),
    ]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get(
        "/chats/-100/messages/12/context", params={"radius": 2}
    ).json()
    data = body["data"]
    assert data["target"]["id"] == 12
    ids = [m["id"] for m in data["messages"]]
    # Message 11 was deleted, so it is absent from the window.
    assert ids == [10, 12, 13, 14]


# --- GET /chats/{chat_ref}/messages/{message_id}/context --------------------


def test_get_message_context_returns_surrounding_messages() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    # Newest-first, as Telethon orders them.
    messages = [
        FakeMessage(message_id=mid, message=f"m{mid}")
        for mid in (15, 14, 13, 12, 11, 10, 9, 8)
    ]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get(
        "/chats/-100/messages/12/context", params={"radius": 2}
    ).json()
    data = body["data"]
    assert data["target"]["id"] == 12
    ids = [m["id"] for m in data["messages"]]
    # Oldest-first ordering, target centered, radius of 2 on each side.
    assert ids == [10, 11, 12, 13, 14]
    assert body["meta"]["radius"] == 2
    assert data["target"]["reactions"] is None


def test_get_message_context_includes_reaction_counts() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    reactions = FakeMessageReactions(
        [FakeReactionCount(FakeReactionEmoji("❤️"), 1)]
    )
    messages = [
        FakeMessage(message_id=13, message="m13"),
        FakeMessage(message_id=12, message="m12", reactions=reactions),
        FakeMessage(message_id=11, message="m11"),
    ]
    manager = _manager(entities={-100: chat}, messages=messages)
    client = _client_with_manager(manager)
    body = client.get(
        "/chats/-100/messages/12/context", params={"radius": 1}
    ).json()
    assert body["data"]["target"]["reactions"]["total_count"] == 1


def test_get_message_context_missing_target_returns_404() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat}, messages=[])
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/777/context")
    assert resp.status_code == 404


# --- GET /chats/{chat_ref}/messages/{message_id}/link -----------------------


def test_get_message_link_for_public_chat() -> None:
    chat = FakeChat(chat_id=-100, title="News", username="newschannel")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    body = client.get("/chats/-100/messages/88/link").json()
    assert body["data"]["link"] == "https://t.me/newschannel/88"
    assert body["data"]["message_id"] == 88
    assert body["data"]["chat_id"] == -100


def test_get_message_link_null_for_private_chat() -> None:
    chat = FakeChat(chat_id=-100, title="Private", username=None)
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    body = client.get("/chats/-100/messages/5/link").json()
    assert body["data"]["link"] is None
    assert body["data"]["message_id"] == 5


# --- POST /chats/{chat_ref}/read --------------------------------------------


def test_mark_chat_read_whole_chat() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/read")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["marked_read"] is True
    assert data["chat_id"] == -100
    assert data["max_id"] is None


def test_mark_chat_read_up_to_max_id() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    data = client.post(
        "/chats/-100/read", params={"max_id": 50}
    ).json()["data"]
    assert data["max_id"] == 50
    assert data["marked_read"] is True


def test_mark_chat_read_permission_limited_maps_to_403() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat}, read_error=_permission_error())
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/read")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


# --- POST /chats/{chat_ref}/messages ----------------------------------------


def test_send_message_returns_action_envelope() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    sent = FakeSentMessage(message_id=2002, message="ship it")
    manager = _manager(entities={-100: chat}, sent_message=sent)
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages", json={"text": "ship it"})
    assert resp.status_code == 201
    body = resp.json()
    assert body["ok"] is True
    data = body["data"]
    # The action is named explicitly for CLI/skill confirmation flows.
    assert data["action"] == "message_sent"
    assert data["chat_id"] == -100
    assert data["message_id"] == 2002
    assert data["reply_to_message_id"] is None
    assert data["message"]["id"] == 2002
    assert data["message"]["text"] == "ship it"
    assert data["message"]["sanitized"] is True


def test_send_message_forwards_parse_mode_and_silent() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    fake_client_holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100: chat})
        fake_client_holder["client"] = c
        return c

    manager = TelegramClientManager(settings, client_factory=factory)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/messages",
        json={"text": "hello", "parse_mode": "HTML", "silent": True},
    )
    assert resp.status_code == 201
    call = fake_client_holder["client"].send_message_calls[0]
    # parse_mode is normalized to lower-case; silent is forwarded as given.
    assert call["parse_mode"] == "html"
    assert call["silent"] is True
    assert call["reply_to"] is None


def test_send_message_rejects_invalid_parse_mode() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post(
        "/chats/-100/messages",
        json={"text": "hi", "parse_mode": "rtf"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_send_message_rejects_empty_text() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post("/chats/-100/messages", json={"text": ""})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_send_message_rejects_unknown_field() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post(
        "/chats/-100/messages",
        json={"text": "hi", "bogus": True},
    )
    assert resp.status_code == 422


def test_send_message_auth_required_when_not_logged_in() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/chats/-100/messages", json={"text": "hi"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_send_message_invalid_target_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.post("/chats/@ghost/messages", json={"text": "hi"})
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_send_message_permission_denied_maps_to_403() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, send_message_error=_permission_error()
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages", json={"text": "hi"})
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_send_message_sanitizes_outgoing_text() -> None:
    # Control characters in the agent-supplied body must be stripped before
    # the text is sent, so a hostile payload cannot smuggle them through.
    chat = FakeChat(chat_id=-100, title="Chat")
    fake_holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100: chat})
        fake_holder["client"] = c
        return c

    manager = TelegramClientManager(settings, client_factory=factory)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/messages", json={"text": "safe\x07\x00text"}
    )
    assert resp.status_code == 201
    sent_text = fake_holder["client"].send_message_calls[0]["message"]
    assert "\x07" not in sent_text and "\x00" not in sent_text
    assert "safe" in sent_text and "text" in sent_text


# --- POST /chats/{chat_ref}/messages/{message_id}/reply ---------------------


def test_reply_to_message_threads_under_target() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    sent = FakeSentMessage(message_id=3003, message="agreed")
    manager = _manager(entities={-100: chat}, sent_message=sent)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/messages/77/reply", json={"text": "agreed"}
    )
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "message_sent"
    assert data["reply_to_message_id"] == 77
    assert data["message_id"] == 3003
    # The created message carries the threading back-reference.
    assert data["message"]["reply_to_message_id"] == 77


def test_reply_then_plain_send_does_not_leak_reply_marker() -> None:
    # A reply followed by a plain send through the same client must not leak
    # the reply threading marker onto the second message. Guards against the
    # fixture mutating a shared sent-message instance across calls.
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    reply = client.post(
        "/chats/-100/messages/77/reply", json={"text": "agreed"}
    )
    assert reply.status_code == 201
    assert reply.json()["data"]["message"]["reply_to_message_id"] == 77
    # A subsequent plain send on the same client/manager must be unthreaded.
    plain = client.post("/chats/-100/messages", json={"text": "fresh"})
    assert plain.status_code == 201
    plain_data = plain.json()["data"]
    assert plain_data["reply_to_message_id"] is None
    assert plain_data["message"]["reply_to_message_id"] is None


def test_reply_to_message_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post(
        "/chats/-100/messages/5/reply", json={"text": "hi"}
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


# --- DELETE /chats/{chat_ref}/messages/{message_id} -------------------------


def test_delete_message_returns_action_envelope() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100/messages/88")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "message_deleted"
    assert data["chat_id"] == -100
    assert data["message_id"] == 88
    assert data["deleted"] is True
    assert data["revoke"] is True


def test_delete_message_respects_revoke_flag() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    fake_holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100: chat})
        fake_holder["client"] = c
        return c

    manager = TelegramClientManager(settings, client_factory=factory)
    client = _client_with_manager(manager)
    data = client.delete(
        "/chats/-100/messages/88", params={"revoke": False}
    ).json()["data"]
    assert data["revoke"] is False
    call = fake_holder["client"].delete_messages_calls[0]
    assert call["revoke"] is False
    assert call["message_ids"] == [88]


def test_delete_message_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/chats/-100/messages/1")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_delete_message_invalid_target_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.delete("/chats/@ghost/messages/1")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_delete_message_permission_denied_maps_to_403() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, delete_messages_error=_permission_error()
    )
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100/messages/1")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


# --- POST/DELETE /chats/{chat_ref}/messages/{message_id}/reactions ----------


def test_set_reaction_returns_action_envelope() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/messages/55/reactions", json={"emoji": "\U0001f44d"}
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "reaction_set"
    assert data["chat_id"] == -100
    assert data["message_id"] == 55
    assert data["emoji"] == "\U0001f44d"


def test_set_reaction_accepts_long_zwj_emoji() -> None:
    # A single emoji built from a ZWJ chain with skin-tone modifiers can run
    # past 16 Python characters; the request model's bound (32) must accept it
    # rather than rejecting a legitimate reaction as too long at validation.
    # (``sanitize_text`` later strips the ZWJ joiners, so the round-tripped
    # ``emoji`` differs from the input — what matters here is that the request
    # is not rejected with a 422 for being over-length.)
    zwj = "‍"
    long_emoji = zwj.join(
        [
            "\U0001f468",
            "\U0001f3ff",
            "\U0001f469",
            "\U0001f3fd",
            "\U0001f467",
            "\U0001f3fb",
            "\U0001f466",
            "\U0001f3fe",
            "\U0001f468",
            "\U0001f3fc",
        ]
    )
    # Guard the premise: this would have failed the old max_length=16 bound.
    assert len(long_emoji) > 16
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/messages/55/reactions", json={"emoji": long_emoji}
    )
    # Not a 422: the over-length validation bound accepted the reaction.
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "reaction_set"
    assert data["message_id"] == 55


def test_set_reaction_rejects_overlong_emoji() -> None:
    # Past the 32-character bound the request is still rejected, so the field
    # cannot be abused to smuggle an arbitrarily long string.
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post(
        "/chats/-100/messages/55/reactions",
        json={"emoji": "\U0001f44d" * 33},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_set_reaction_requires_emoji() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post("/chats/-100/messages/55/reactions", json={})
    assert resp.status_code == 422


def test_set_reaction_rejects_unknown_field() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post(
        "/chats/-100/messages/55/reactions",
        json={"emoji": "\U0001f44d", "bogus": 1},
    )
    assert resp.status_code == 422


def test_set_reaction_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post(
        "/chats/-100/messages/55/reactions", json={"emoji": "\U0001f44d"}
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_set_reaction_invalid_target_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.post(
        "/chats/@ghost/messages/55/reactions", json={"emoji": "\U0001f44d"}
    )
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_set_reaction_permission_denied_maps_to_403() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, reaction_error=_permission_error()
    )
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/messages/55/reactions", json={"emoji": "\U0001f44d"}
    )
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_clear_reaction_returns_action_envelope() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100/messages/55/reactions")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "reaction_cleared"
    assert data["chat_id"] == -100
    assert data["message_id"] == 55
    # No reaction remains, so the emoji field is null.
    assert data["emoji"] is None


def test_clear_reaction_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/chats/-100/messages/55/reactions")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_clear_reaction_flood_wait_maps_to_429() -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        entities={-100: chat}, reaction_error=_flood_wait_error()
    )
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100/messages/55/reactions")
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == ErrorCode.telegram_flood_wait.value


# --- GET /users/{user_ref}/common-chats -------------------------------------


def test_common_chats_returns_chats() -> None:
    user = FakeUser(user_id=555, username="peer")
    common = [
        FakeChat(chat_id=-1, title="Shared One"),
        FakeChat(chat_id=-2, title="Shared Two"),
    ]
    manager = _manager(entities={555: user}, common_chats=common)
    client = _client_with_manager(manager)
    body = client.get("/users/555/common-chats").json()
    assert {c["id"] for c in body["data"]} == {-1, -2}
    assert body["meta"]["count"] == 2


def test_common_chats_empty_case() -> None:
    user = FakeUser(user_id=555, username="peer")
    manager = _manager(entities={555: user}, common_chats=[])
    client = _client_with_manager(manager)
    body = client.get("/users/555/common-chats").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_common_chats_unknown_user_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.get("/users/@ghost/common-chats")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_common_chats_auth_required_when_not_logged_in() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/users/555/common-chats")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


# --- secret safety ----------------------------------------------------------


def test_chat_responses_never_leak_phone_numbers() -> None:
    # A private dialog whose peer is a user carrying a phone number.
    peer = FakeUser(user_id=900, username="contact", phone="15555550199")
    dialogs = [FakeDialog(peer)]
    manager = _manager(
        entities={900: peer}, dialogs=dialogs, common_chats=[]
    )
    client = _client_with_manager(manager)
    for path in ("/chats", "/chats/900", "/users/900/common-chats"):
        raw = client.get(path).text
        assert "15555550199" not in raw, f"phone leaked via {path}"


# --- OpenAPI discoverability ------------------------------------------------


def test_chat_routes_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/chats",
        "/chats/{chat_ref}",
        "/chats/{chat_ref}/messages",
        "/chats/{chat_ref}/messages/search",
        "/chats/{chat_ref}/messages/{message_id}",
        "/chats/{chat_ref}/messages/{message_id}/context",
        "/chats/{chat_ref}/messages/{message_id}/link",
        "/chats/{chat_ref}/messages/{message_id}/reply",
        "/chats/{chat_ref}/messages/{message_id}/reactions",
        "/chats/{chat_ref}/read",
        "/users/{user_ref}/common-chats",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The chat routes advertise the common error responses.
    chats_get = paths["/chats"]["get"]
    for status in ("422", "500", "503"):
        assert status in chats_get["responses"]
    # The message-write surface exposes the expected HTTP verbs.
    messages_path = paths["/chats/{chat_ref}/messages"]
    assert "post" in messages_path
    message_id_path = paths["/chats/{chat_ref}/messages/{message_id}"]
    assert "delete" in message_id_path
    reactions_path = paths["/chats/{chat_ref}/messages/{message_id}/reactions"]
    assert "post" in reactions_path and "delete" in reactions_path


def test_send_message_response_has_201_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    post_op = spec["paths"]["/chats/{chat_ref}/messages"]["post"]
    # A send is a resource creation; advertise 201 so agents discover it.
    assert "201" in post_op["responses"]


def test_message_summary_schema_documents_reactions() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    message_schema = spec["components"]["schemas"]["MessageSummary"]
    assert "reactions" in message_schema["properties"]
    reaction_schema = spec["components"]["schemas"]["MessageReactionsSummary"]
    assert "counts" in reaction_schema["properties"]
    assert "total_count" in reaction_schema["properties"]

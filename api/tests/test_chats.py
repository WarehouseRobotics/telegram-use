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

    ``common_chats_request`` is overridden with a sentinel factory so the
    common-chats path never needs a real Telethon request object.
    """
    env = dict(VALID_ENV) if settings_env is None else dict(settings_env)
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    def common_chats_request(user, limit):
        # A plain sentinel; the fake client only records that it was called.
        return {"user": user, "limit": limit}

    return TelegramClientManager(
        settings,
        client_factory=factory,
        common_chats_request=common_chats_request,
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
        "/chats/{chat_ref}/read",
        "/users/{user_ref}/common-chats",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The chat routes advertise the common error responses.
    chats_get = paths["/chats"]["get"]
    for status in ("422", "500", "503"):
        assert status in chats_get["responses"]

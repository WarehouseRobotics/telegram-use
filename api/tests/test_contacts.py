"""Tests for the contacts and direct-chat endpoints.

These exercise the ``/contacts`` surface through the FastAPI TestClient with a
mocked Telethon client manager injected via ``app.dependency_overrides``. The
suite stays fully offline: no live Telegram account and no network. Every
contact mutation (add/delete/block/unblock) is exercised only against the
in-memory ``FakeTelethonClient`` so no write touches a real account. Empty,
paginated, permission/privacy-limited, and secret-safety cases are covered, and
every response is checked for a stable id.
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
    FakeTelethonClient,
    FakeUser,
    VALID_ENV,
)


def _client_with_manager(manager: TelegramClientManager) -> TestClient:
    """Build a TestClient whose contacts routes use the given manager."""
    app = create_app()
    app.dependency_overrides[get_manager] = lambda: manager
    return TestClient(app)


def _get_contacts_request():
    """Sentinel ``contacts.GetContacts`` request the fake client dispatches.

    Telethon's high-level client has no ``get_contacts`` helper, so the
    adapter fetches the saved-contact list through a raw request. This sentinel
    carries the ``get_contacts`` marker so ``FakeTelethon.__call__`` recognizes
    it, exercising the real raw-request code path fully offline.
    """
    return {"kind": "get_contacts"}


def _search_contacts_request(query, limit):
    """Sentinel ``contacts.Search`` request the fake client dispatches.

    Carries the ``search_contacts`` marker plus the ``query`` and the upstream
    ``limit`` so tests can assert the limit is forwarded to Telegram rather
    than the adapter over-fetching and slicing client-side.
    """
    return {"kind": "search_contacts", "query": query, "limit": limit}


def _manager(settings_env=None, **client_kwargs) -> TelegramClientManager:
    """Build a manager whose factory yields a scripted fake client.

    ``get_contacts_request``, ``search_contacts_request``, ``contact_request``,
    and ``block_request`` are overridden with sentinel factories carrying a
    ``kind`` marker so the fake client can dispatch them without any real
    Telethon request object being constructed.
    """
    env = dict(VALID_ENV) if settings_env is None else dict(settings_env)
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    def contact_request(action, user, *, first_name="", last_name=""):
        return {
            "kind": "contact",
            "action": action,
            "user": user,
            "first_name": first_name,
            "last_name": last_name,
        }

    def block_request(user, block):
        return {"kind": "block", "user": user, "block": block}

    return TelegramClientManager(
        settings,
        client_factory=factory,
        get_contacts_request=_get_contacts_request,
        search_contacts_request=_search_contacts_request,
        contact_request=contact_request,
        block_request=block_request,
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


def _privacy_error() -> Exception:
    """A UserPrivacyRestrictedError-shaped exception mapped to 403."""

    class UserPrivacyRestrictedError(Exception):
        pass

    return UserPrivacyRestrictedError()


# --- GET /contacts ----------------------------------------------------------


def test_list_contacts_returns_paginated_envelope() -> None:
    contacts = [
        FakeUser(user_id=1, username="alice", first_name="Alice"),
        FakeUser(user_id=2, username="bob", first_name="Bob"),
    ]
    client = _client_with_manager(_manager(contacts=contacts))
    resp = client.get("/contacts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert {u["id"] for u in body["data"]} == {1, 2}
    assert body["meta"]["limit"] == 50
    assert body["meta"]["offset"] == 0
    assert body["meta"]["has_more"] is False
    assert body["meta"]["count"] == 2
    # Every contact carries a stable id and the sanitized marker.
    assert all(u["id"] is not None for u in body["data"])
    assert all(u["sanitized"] is True for u in body["data"])


def test_list_contacts_empty_case() -> None:
    client = _client_with_manager(_manager(contacts=[]))
    body = client.get("/contacts").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0
    assert body["meta"]["has_more"] is False


def test_list_contacts_pagination_reports_has_more() -> None:
    contacts = [
        FakeUser(user_id=i, username=f"user{i}", first_name=f"U{i}")
        for i in range(1, 6)
    ]
    client = _client_with_manager(_manager(contacts=contacts))
    page = client.get("/contacts", params={"limit": 2, "offset": 0}).json()
    assert len(page["data"]) == 2
    assert page["meta"]["has_more"] is True
    last = client.get("/contacts", params={"limit": 2, "offset": 4}).json()
    assert len(last["data"]) == 1
    assert last["meta"]["has_more"] is False


def test_list_contacts_auth_required_when_not_logged_in() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/contacts")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_list_contacts_rejects_out_of_range_limit() -> None:
    client = _client_with_manager(_manager(contacts=[]))
    resp = client.get("/contacts", params={"limit": 0})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_list_contacts_flood_wait_maps_to_429() -> None:
    manager = _manager(get_contacts_error=_flood_wait_error())
    client = _client_with_manager(manager)
    resp = client.get("/contacts")
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"]["code"] == ErrorCode.telegram_flood_wait.value
    assert body["error"]["details"]["retry_after_seconds"] == 30


# --- GET /contacts/search ---------------------------------------------------


def test_search_contacts_returns_matching_users() -> None:
    found = [
        FakeUser(user_id=10, username="alice", first_name="Alice"),
        FakeUser(user_id=11, username="alicia", first_name="Alicia"),
    ]
    client = _client_with_manager(_manager(search_users=found))
    body = client.get("/contacts/search", params={"q": "ali"}).json()
    assert {u["id"] for u in body["data"]} == {10, 11}
    assert body["meta"]["count"] == 2
    assert all(u["id"] is not None for u in body["data"])


def test_search_contacts_empty_result() -> None:
    client = _client_with_manager(_manager(search_users=[]))
    body = client.get(
        "/contacts/search", params={"q": "nobody"}
    ).json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_search_contacts_requires_query() -> None:
    client = _client_with_manager(_manager(search_users=[]))
    resp = client.get("/contacts/search")
    assert resp.status_code == 422


def test_search_contacts_respects_limit() -> None:
    found = [
        FakeUser(user_id=i, username=f"u{i}", first_name=f"U{i}")
        for i in range(1, 11)
    ]
    client = _client_with_manager(_manager(search_users=found))
    body = client.get(
        "/contacts/search", params={"q": "u", "limit": 3}
    ).json()
    assert len(body["data"]) == 3


def test_search_contacts_forwards_limit_to_upstream_request() -> None:
    """The requested limit must be passed to the raw ``contacts.Search``.

    Telegram bounds the people-search server-side; the adapter must not
    over-fetch and slice. The fake client records the raw request, so the
    forwarded ``limit`` can be asserted directly.
    """
    user = FakeUser(user_id=1, username="u1", first_name="U1")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(search_users=[user])
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings,
        client_factory=factory,
        get_contacts_request=_get_contacts_request,
        search_contacts_request=_search_contacts_request,
    )
    client = _client_with_manager(manager)
    client.get("/contacts/search", params={"q": "find-me", "limit": 7})
    req = next(
        r
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("kind") == "search_contacts"
    )
    assert req["query"] == "find-me"
    assert req["limit"] == 7


def test_list_contacts_goes_through_raw_get_contacts_request() -> None:
    """Listing contacts must dispatch a raw ``contacts.GetContacts`` request.

    Telethon's high-level client has no ``get_contacts`` helper, so the
    adapter must use a raw request. This asserts the raw request was invoked
    (rather than a non-existent client method) so the path stays real.
    """
    user = FakeUser(user_id=1, username="u1", first_name="U1")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(contacts=[user])
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings,
        client_factory=factory,
        get_contacts_request=_get_contacts_request,
        search_contacts_request=_search_contacts_request,
    )
    client = _client_with_manager(manager)
    body = client.get("/contacts").json()
    assert {u["id"] for u in body["data"]} == {1}
    assert any(
        isinstance(r, dict) and r.get("kind") == "get_contacts"
        for r in holder["client"].request_calls
    )
    # The high-level helper does not exist on the real client; the double must
    # not have invented one either.
    assert not hasattr(holder["client"], "get_contacts")


def test_search_contacts_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/contacts/search", params={"q": "x"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


# --- POST /contacts ---------------------------------------------------------


def test_add_contact_returns_action_envelope() -> None:
    user = FakeUser(user_id=555, username="newpal", first_name="New")
    manager = _manager(entities={555: user})
    client = _client_with_manager(manager)
    resp = client.post(
        "/contacts",
        json={"user_ref": "555", "first_name": "New", "last_name": "Pal"},
    )
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "contact_added"
    assert data["user_id"] == 555
    assert data["user"]["id"] == 555
    assert data["user"]["sanitized"] is True


def test_add_contact_resolves_username() -> None:
    user = FakeUser(user_id=777, username="byhandle", first_name="Handle")
    manager = _manager(entities={"byhandle": user})
    client = _client_with_manager(manager)
    resp = client.post(
        "/contacts",
        json={"user_ref": "@byhandle", "first_name": "Handle"},
    )
    assert resp.status_code == 201
    assert resp.json()["data"]["user_id"] == 777


def test_add_contact_forwards_sanitized_names() -> None:
    user = FakeUser(user_id=900, username="pal", first_name="Pal")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={900: user})
        holder["client"] = c
        return c

    def contact_request(action, target, *, first_name="", last_name=""):
        return {
            "kind": "contact",
            "action": action,
            "user": target,
            "first_name": first_name,
            "last_name": last_name,
        }

    manager = TelegramClientManager(
        settings, client_factory=factory, contact_request=contact_request
    )
    client = _client_with_manager(manager)
    resp = client.post(
        "/contacts",
        json={"user_ref": "900", "first_name": "Clean\x07Name"},
    )
    assert resp.status_code == 201
    # The control character must be stripped before the add request was built.
    req = holder["client"].request_calls[0]
    assert "\x07" not in req["first_name"]
    assert "Clean" in req["first_name"] and "Name" in req["first_name"]


def test_add_contact_requires_first_name() -> None:
    user = FakeUser(user_id=1, username="a", first_name="A")
    client = _client_with_manager(_manager(entities={1: user}))
    resp = client.post("/contacts", json={"user_ref": "1"})
    assert resp.status_code == 422


def test_add_contact_rejects_unknown_field() -> None:
    user = FakeUser(user_id=1, username="a", first_name="A")
    client = _client_with_manager(_manager(entities={1: user}))
    resp = client.post(
        "/contacts",
        json={"user_ref": "1", "first_name": "A", "bogus": True},
    )
    assert resp.status_code == 422


def test_add_contact_unknown_user_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.post(
        "/contacts", json={"user_ref": "@ghost", "first_name": "Ghost"}
    )
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_add_contact_non_user_ref_returns_404() -> None:
    # A reference that resolves to a group/channel is not a valid contact.
    chat = FakeChat(chat_id=-100, title="Some Group")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.post(
        "/contacts", json={"user_ref": "-100", "first_name": "Nope"}
    )
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_add_contact_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post(
        "/contacts", json={"user_ref": "1", "first_name": "A"}
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_add_contact_privacy_restricted_maps_to_403() -> None:
    user = FakeUser(user_id=1, username="a", first_name="A")
    manager = _manager(
        entities={1: user}, contact_mutation_error=_privacy_error()
    )
    client = _client_with_manager(manager)
    resp = client.post(
        "/contacts", json={"user_ref": "1", "first_name": "A"}
    )
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


# --- DELETE /contacts/{user_ref} --------------------------------------------


def test_delete_contact_returns_action_envelope() -> None:
    user = FakeUser(user_id=321, username="oldpal", first_name="Old")
    manager = _manager(entities={321: user})
    client = _client_with_manager(manager)
    resp = client.delete("/contacts/321")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "contact_deleted"
    assert data["user_id"] == 321
    assert data["user"]["id"] == 321


def test_delete_contact_unknown_user_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.delete("/contacts/@ghost")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_delete_contact_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/contacts/1")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_delete_contact_permission_denied_maps_to_403() -> None:
    user = FakeUser(user_id=1, username="a", first_name="A")
    manager = _manager(
        entities={1: user}, contact_mutation_error=_permission_error()
    )
    client = _client_with_manager(manager)
    resp = client.delete("/contacts/1")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


# --- POST /contacts/{user_ref}/block and /unblock ---------------------------


def test_block_user_returns_action_envelope() -> None:
    user = FakeUser(user_id=66, username="spammer", first_name="Spam")
    manager = _manager(entities={66: user})
    client = _client_with_manager(manager)
    resp = client.post("/contacts/66/block")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "user_blocked"
    assert data["user_id"] == 66
    assert data["user"]["id"] == 66


def test_unblock_user_returns_action_envelope() -> None:
    user = FakeUser(user_id=66, username="spammer", first_name="Spam")
    manager = _manager(entities={66: user})
    client = _client_with_manager(manager)
    resp = client.post("/contacts/66/unblock")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "user_unblocked"
    assert data["user_id"] == 66


def test_block_user_forwards_block_flag() -> None:
    user = FakeUser(user_id=66, username="spammer", first_name="Spam")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={66: user})
        holder["client"] = c
        return c

    def block_request(target, block):
        return {"kind": "block", "user": target, "block": block}

    manager = TelegramClientManager(
        settings, client_factory=factory, block_request=block_request
    )
    client = _client_with_manager(manager)
    client.post("/contacts/66/block")
    client.post("/contacts/66/unblock")
    blocks = [
        r["block"]
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("kind") == "block"
    ]
    assert blocks == [True, False]


def test_block_user_unknown_user_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.post("/contacts/@ghost/block")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_block_user_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/contacts/1/block")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_block_user_permission_denied_maps_to_403() -> None:
    user = FakeUser(user_id=1, username="a", first_name="A")
    manager = _manager(entities={1: user}, block_error=_permission_error())
    client = _client_with_manager(manager)
    resp = client.post("/contacts/1/block")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_unblock_user_flood_wait_maps_to_429() -> None:
    user = FakeUser(user_id=1, username="a", first_name="A")
    manager = _manager(entities={1: user}, block_error=_flood_wait_error())
    client = _client_with_manager(manager)
    resp = client.post("/contacts/1/unblock")
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == ErrorCode.telegram_flood_wait.value


# --- GET /contacts/{user_ref}/chat ------------------------------------------


def test_direct_chat_returns_user_metadata() -> None:
    user = FakeUser(
        user_id=42, username="friend", first_name="Friend", contact=True
    )
    manager = _manager(entities={42: user})
    client = _client_with_manager(manager)
    resp = client.get("/contacts/42/chat")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["user_id"] == 42
    assert data["chat"]["id"] == 42
    assert data["chat"]["sanitized"] is True
    assert data["is_contact"] is True


def test_direct_chat_non_contact_user() -> None:
    user = FakeUser(
        user_id=43, username="stranger", first_name="Stranger", contact=False
    )
    manager = _manager(entities={43: user})
    client = _client_with_manager(manager)
    data = client.get("/contacts/43/chat").json()["data"]
    assert data["user_id"] == 43
    assert data["is_contact"] is False


def test_direct_chat_unknown_user_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.get("/contacts/@ghost/chat")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_direct_chat_group_ref_returns_404() -> None:
    # A direct chat only exists with a user; a group reference is rejected.
    chat = FakeChat(chat_id=-100, title="A Group")
    client = _client_with_manager(_manager(entities={-100: chat}))
    resp = client.get("/contacts/-100/chat")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_direct_chat_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/contacts/1/chat")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


# --- GET /contacts/recent-interactions --------------------------------------


def test_recent_interactions_returns_direct_chats_only() -> None:
    # A mix of private and group dialogs; only the private ones are kept.
    dialogs = [
        FakeDialog(FakeUser(user_id=1, username="a", first_name="A")),
        FakeDialog(FakeChat(chat_id=-100, title="Group")),
        FakeDialog(FakeUser(user_id=2, username="b", first_name="B")),
    ]
    manager = _manager(dialogs=dialogs)
    client = _client_with_manager(manager)
    body = client.get("/contacts/recent-interactions").json()
    assert {u["id"] for u in body["data"]} == {1, 2}
    assert body["meta"]["count"] == 2
    assert all(u["type"] == "user" for u in body["data"])


def test_recent_interactions_empty_case() -> None:
    client = _client_with_manager(_manager(dialogs=[]))
    body = client.get("/contacts/recent-interactions").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_recent_interactions_respects_limit() -> None:
    dialogs = [
        FakeDialog(FakeUser(user_id=i, username=f"u{i}", first_name=f"U{i}"))
        for i in range(1, 8)
    ]
    manager = _manager(dialogs=dialogs)
    client = _client_with_manager(manager)
    body = client.get(
        "/contacts/recent-interactions", params={"limit": 3}
    ).json()
    assert len(body["data"]) == 3
    assert body["meta"]["count"] == 3


def test_recent_interactions_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/contacts/recent-interactions")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


# --- secret safety ----------------------------------------------------------


def test_contact_responses_never_leak_phone_numbers() -> None:
    # Every contacts surface that serializes a user must drop the phone number.
    secret = "15555550199"
    user = FakeUser(
        user_id=900, username="pal", first_name="Pal", phone=secret
    )
    manager = _manager(
        entities={900: user},
        contacts=[user],
        search_users=[user],
        dialogs=[FakeDialog(user)],
    )
    client = _client_with_manager(manager)
    paths = (
        "/contacts",
        "/contacts/search?q=pal",
        "/contacts/recent-interactions",
        "/contacts/900/chat",
    )
    for path in paths:
        raw = client.get(path).text
        assert secret not in raw, f"phone leaked via {path}"
    # The mutation paths serialize the affected user too.
    add = client.post(
        "/contacts", json={"user_ref": "900", "first_name": "Pal"}
    )
    assert secret not in add.text
    block = client.post("/contacts/900/block")
    assert secret not in block.text


# --- OpenAPI discoverability ------------------------------------------------


def test_contact_routes_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/contacts",
        "/contacts/search",
        "/contacts/recent-interactions",
        "/contacts/{user_ref}",
        "/contacts/{user_ref}/block",
        "/contacts/{user_ref}/unblock",
        "/contacts/{user_ref}/chat",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The contacts collection route exposes both list (GET) and add (POST).
    assert "get" in paths["/contacts"]
    assert "post" in paths["/contacts"]
    # Delete is exposed on the user-scoped route.
    assert "delete" in paths["/contacts/{user_ref}"]
    # The contacts routes advertise the common error responses.
    contacts_get = paths["/contacts"]["get"]
    for status in ("422", "500", "503"):
        assert status in contacts_get["responses"]


def test_add_contact_response_has_201_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    post_op = spec["paths"]["/contacts"]["post"]
    # Adding a contact is a resource creation; advertise 201 so agents see it.
    assert "201" in post_op["responses"]

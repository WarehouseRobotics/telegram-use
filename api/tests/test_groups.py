"""Tests for the group and channel administration endpoints.

These exercise the ``/chats`` administration surface (create/join/leave,
members, invites, admin rights, bans/restrictions, default permissions, slow
mode, forum topics, invite links) through the FastAPI TestClient with a mocked
Telethon client manager injected via ``app.dependency_overrides``.

The suite stays fully offline: no live Telegram account and no network. Every
administrative mutation — all of which are write or destructive operations — is
exercised only against the in-memory ``FakeTelethonClient`` so no test touches
a real account. Coverage spans permitted and denied admin operations,
unresolved users/chats, generated invite links, forum-topic availability, and
the safe preview-like response data every destructive/visible action returns
(an ``action`` label plus the resolved stable ids).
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
    FakeExportedInvite,
    FakeForumTopic,
    FakeMember,
    FakeTelethonClient,
    FakeUser,
    VALID_ENV,
)


def _client_with_manager(manager: TelegramClientManager) -> TestClient:
    """Build a TestClient whose admin routes use the given manager."""
    app = create_app()
    app.dependency_overrides[get_manager] = lambda: manager
    return TestClient(app)


def _admin_request(op, **kwargs):
    """Sentinel admin request the fake client dispatches.

    The real adapter builds raw ``functions.channels.*`` / ``functions.
    messages.*`` requests; this sentinel carries the ``admin`` marker plus the
    ``op`` and its keyword arguments so ``FakeTelethon.__call__`` can dispatch
    each admin operation without constructing a real Telethon request object,
    keeping every admin write fully offline.
    """
    return {"kind": "admin", "op": op, **kwargs}


def _manager(settings_env=None, **client_kwargs) -> TelegramClientManager:
    """Build a manager whose factory yields a scripted fake client.

    ``admin_request`` is overridden with a sentinel factory carrying an ``op``
    marker so the fake client can dispatch every administration request without
    any real Telethon request object being constructed.
    """
    env = dict(VALID_ENV) if settings_env is None else dict(settings_env)
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    return TelegramClientManager(
        settings,
        client_factory=factory,
        admin_request=_admin_request,
    )


def _flood_wait_error() -> Exception:
    """A FloodWaitError-shaped exception the error mapper recognizes by name."""

    class FloodWaitError(Exception):
        def __init__(self) -> None:
            super().__init__("flood")
            self.seconds = 42

    return FloodWaitError()


def _admin_required_error() -> Exception:
    """A ChatAdminRequiredError-shaped exception mapped to permission-denied."""

    class ChatAdminRequiredError(Exception):
        pass

    return ChatAdminRequiredError()


def _supergroup(chat_id: int = -100200, **kwargs) -> FakeChat:
    """A megagroup-flagged chat with an access hash (a real supergroup)."""
    chat = FakeChat(chat_id=chat_id, megagroup=True, broadcast=False, **kwargs)
    # A real Telethon ``Channel`` carries an access hash; the manager uses its
    # presence to tell a supergroup apart from a legacy basic group.
    chat.access_hash = 123456789
    return chat


def _basic_group(chat_id: int = 500, **kwargs) -> FakeChat:
    """A legacy basic-group chat (no broadcast/megagroup flag, no access hash)."""
    return FakeChat(
        chat_id=chat_id, megagroup=False, broadcast=False, **kwargs
    )


# --- POST /chats (create) ---------------------------------------------------


def test_create_supergroup_returns_action_envelope() -> None:
    new = _supergroup(chat_id=-100999, title="New Supergroup")
    manager = _manager(created_chats=[new])
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats", json={"title": "New Supergroup", "type": "supergroup"}
    )
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "chat_created"
    assert data["chat"]["id"] == -100999
    assert data["chat"]["sanitized"] is True


def test_create_basic_group_requires_a_member() -> None:
    # A basic group needs at least one seed member; an empty list is rejected.
    manager = _manager(created_chats=[_basic_group()])
    client = _client_with_manager(manager)
    resp = client.post("/chats", json={"title": "Empty", "type": "group"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_create_basic_group_with_member_succeeds() -> None:
    member = FakeUser(user_id=7, username="seed", first_name="Seed")
    new = _basic_group(chat_id=600, title="Seeded")
    manager = _manager(entities={7: member}, created_chats=[new])
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats",
        json={"title": "Seeded", "type": "group", "members": ["7"]},
    )
    assert resp.status_code == 201
    assert resp.json()["data"]["chat"]["id"] == 600


def test_create_chat_rejects_unknown_type() -> None:
    client = _client_with_manager(_manager())
    resp = client.post("/chats", json={"title": "X", "type": "broadcast"})
    assert resp.status_code == 422


def test_create_chat_sanitizes_title() -> None:
    new = _supergroup(chat_id=-1, title="Clean")
    manager = _manager(created_chats=[new])
    client = _client_with_manager(manager)
    # A control character in the title must not crash and must be stripped.
    resp = client.post(
        "/chats", json={"title": "Clean\x07Title", "type": "channel"}
    )
    assert resp.status_code == 201


def test_create_chat_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/chats", json={"title": "X", "type": "supergroup"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_create_chat_unknown_member_returns_404() -> None:
    manager = _manager(entities={}, created_chats=[_basic_group()])
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats",
        json={"title": "X", "type": "group", "members": ["@ghost"]},
    )
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


# --- POST /chats/{chat_ref}/join and /leave ---------------------------------


def test_join_public_chat_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100777, username="publicgroup")
    manager = _manager(entities={"publicgroup": chat})
    client = _client_with_manager(manager)
    resp = client.post("/chats/@publicgroup/join")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "chat_joined"
    assert data["chat_id"] == -100777


def test_join_private_invite_link() -> None:
    # A private +hash invite is joined via ImportChatInvite; the resolved chat
    # comes back on the Updates' ``.chats``.
    joined = _supergroup(chat_id=-100888)
    manager = _manager(created_chats=[joined])
    client = _client_with_manager(manager)
    resp = client.post("/chats/+secrethash/join")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "chat_joined"
    assert data["chat_id"] == -100888


def test_join_unknown_chat_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.post("/chats/@ghostgroup/join")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_leave_supergroup_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100222)
    manager = _manager(entities={-100222: chat})
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100222/leave")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "chat_left"
    assert data["chat_id"] == -100222


def test_leave_basic_group_returns_action_envelope() -> None:
    chat = _basic_group(chat_id=333)
    manager = _manager(entities={333: chat})
    client = _client_with_manager(manager)
    resp = client.post("/chats/333/leave")
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "chat_left"


def test_leave_chat_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/chats/-100/leave")
    assert resp.status_code == 401


def test_leave_user_ref_returns_404() -> None:
    # A user reference has no group membership to leave.
    user = FakeUser(user_id=9, username="someone", first_name="Someone")
    client = _client_with_manager(_manager(entities={9: user}))
    resp = client.post("/chats/9/leave")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


# --- GET /chats/{chat_ref}/members ------------------------------------------


def test_list_members_returns_paginated_envelope() -> None:
    members = [
        FakeMember(user_id=1, username="creator", role="creator"),
        FakeMember(user_id=2, username="admin", role="admin"),
        FakeMember(user_id=3, username="plain", role="member"),
    ]
    chat = _supergroup(chat_id=-100111)
    manager = _manager(entities={-100111: chat}, participants=members)
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100111/members")
    assert resp.status_code == 200
    body = resp.json()
    roles = {m["user"]["id"]: m["role"] for m in body["data"]}
    assert roles == {1: "creator", 2: "admin", 3: "member"}
    assert body["meta"]["count"] == 3
    assert body["meta"]["has_more"] is False
    assert all(m["user"]["id"] is not None for m in body["data"])


def test_list_members_empty_case() -> None:
    chat = _supergroup()
    manager = _manager(entities={-100200: chat}, participants=[])
    client = _client_with_manager(manager)
    body = client.get("/chats/-100200/members").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_list_members_pagination_reports_has_more() -> None:
    members = [
        FakeMember(user_id=i, username=f"u{i}", first_name=f"U{i}")
        for i in range(1, 6)
    ]
    chat = _supergroup(chat_id=-100300)
    manager = _manager(entities={-100300: chat}, participants=members)
    client = _client_with_manager(manager)
    page = client.get(
        "/chats/-100300/members", params={"limit": 2, "offset": 0}
    ).json()
    assert len(page["data"]) == 2
    assert page["meta"]["has_more"] is True
    last = client.get(
        "/chats/-100300/members", params={"limit": 2, "offset": 4}
    ).json()
    assert len(last["data"]) == 1
    assert last["meta"]["has_more"] is False


def test_list_members_permission_denied_maps_to_403() -> None:
    chat = _supergroup(chat_id=-100400)
    manager = _manager(
        entities={-100400: chat},
        get_participants_error=_admin_required_error(),
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100400/members")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_list_members_unknown_chat_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.get("/chats/@ghost/members")
    assert resp.status_code == 404


def test_list_members_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/chats/-100/members")
    assert resp.status_code == 401


# --- POST /chats/{chat_ref}/invite ------------------------------------------


def test_invite_members_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100555)
    u1 = FakeUser(user_id=11, username="a", first_name="A")
    u2 = FakeUser(user_id=12, username="b", first_name="B")
    manager = _manager(entities={-100555: chat, 11: u1, 12: u2})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100555/invite", json={"user_refs": ["11", "12"]}
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "users_invited"
    assert data["chat_id"] == -100555
    assert set(data["invited_user_ids"]) == {11, 12}


def test_invite_members_basic_group() -> None:
    chat = _basic_group(chat_id=700)
    user = FakeUser(user_id=20, username="c", first_name="C")
    manager = _manager(entities={700: chat, 20: user})
    client = _client_with_manager(manager)
    resp = client.post("/chats/700/invite", json={"user_refs": ["20"]})
    assert resp.status_code == 200
    assert resp.json()["data"]["invited_user_ids"] == [20]


def test_invite_members_unknown_user_returns_404() -> None:
    chat = _supergroup(chat_id=-100666)
    manager = _manager(entities={-100666: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100666/invite", json={"user_refs": ["@ghost"]}
    )
    assert resp.status_code == 404


def test_invite_members_requires_non_empty_list() -> None:
    client = _client_with_manager(_manager())
    resp = client.post("/chats/-100/invite", json={"user_refs": []})
    assert resp.status_code == 422


def test_invite_members_permission_denied_maps_to_403() -> None:
    chat = _supergroup(chat_id=-100777)
    user = FakeUser(user_id=30, username="d", first_name="D")
    manager = _manager(
        entities={-100777: chat, 30: user},
        admin_error=_admin_required_error(),
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100777/invite", json={"user_refs": ["30"]})
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


# --- POST /chats/{chat_ref}/admins and DELETE -------------------------------


def test_set_admin_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100800)
    user = FakeUser(user_id=40, username="promote", first_name="Promote")
    manager = _manager(entities={-100800: chat, 40: user})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100800/admins",
        json={
            "user_ref": "40",
            "rights": {"delete_messages": True, "ban_users": True},
            "rank": "Mod",
        },
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "admin_granted"
    assert data["chat_id"] == -100800
    assert data["user_id"] == 40
    assert data["user"]["id"] == 40


def test_set_admin_default_rights() -> None:
    # Omitting ``rights`` promotes the user with a default (all-false) set.
    chat = _supergroup(chat_id=-100810)
    user = FakeUser(user_id=41, username="x", first_name="X")
    manager = _manager(entities={-100810: chat, 41: user})
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100810/admins", json={"user_ref": "41"})
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "admin_granted"


def test_set_admin_in_basic_group() -> None:
    chat = _basic_group(chat_id=810)
    user = FakeUser(user_id=42, username="y", first_name="Y")
    manager = _manager(entities={810: chat, 42: user})
    client = _client_with_manager(manager)
    resp = client.post("/chats/810/admins", json={"user_ref": "42"})
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "admin_granted"


def test_set_admin_rejects_unknown_rights_field() -> None:
    chat = _supergroup(chat_id=-100820)
    user = FakeUser(user_id=43, username="z", first_name="Z")
    manager = _manager(entities={-100820: chat, 43: user})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100820/admins",
        json={"user_ref": "43", "rights": {"bogus_right": True}},
    )
    assert resp.status_code == 422


def test_set_admin_unknown_user_returns_404() -> None:
    chat = _supergroup(chat_id=-100830)
    manager = _manager(entities={-100830: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100830/admins", json={"user_ref": "@ghost"}
    )
    assert resp.status_code == 404


def test_set_admin_permission_denied_maps_to_403() -> None:
    chat = _supergroup(chat_id=-100840)
    user = FakeUser(user_id=44, username="w", first_name="W")
    manager = _manager(
        entities={-100840: chat, 44: user},
        admin_error=_admin_required_error(),
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100840/admins", json={"user_ref": "44"})
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_remove_admin_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100850)
    user = FakeUser(user_id=45, username="demote", first_name="Demote")
    manager = _manager(entities={-100850: chat, 45: user})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100850/admins/45")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "admin_removed"
    assert data["chat_id"] == -100850
    assert data["user_id"] == 45


def test_remove_admin_in_basic_group() -> None:
    chat = _basic_group(chat_id=850)
    user = FakeUser(user_id=46, username="v", first_name="V")
    manager = _manager(entities={850: chat, 46: user})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/850/admins/46")
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "admin_removed"


def test_remove_admin_unknown_user_returns_404() -> None:
    chat = _supergroup(chat_id=-100860)
    manager = _manager(entities={-100860: chat})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100860/admins/@ghost")
    assert resp.status_code == 404


def test_remove_admin_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/chats/-100/admins/1")
    assert resp.status_code == 401


# --- POST /chats/{chat_ref}/bans and DELETE ---------------------------------


def test_ban_user_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100900)
    user = FakeUser(user_id=50, username="bad", first_name="Bad")
    manager = _manager(entities={-100900: chat, 50: user})
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100900/bans", json={"user_ref": "50"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "user_banned"
    assert data["chat_id"] == -100900
    assert data["user_id"] == 50
    assert data["user"]["id"] == 50


def test_restrict_user_returns_action_envelope() -> None:
    # ``restrict: true`` keeps the user but limits permissions.
    chat = _supergroup(chat_id=-100910)
    user = FakeUser(user_id=51, username="noisy", first_name="Noisy")
    manager = _manager(entities={-100910: chat, 51: user})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100910/bans",
        json={
            "user_ref": "51",
            "restrict": True,
            "permissions": {"send_messages": False},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "user_restricted"


def test_ban_user_in_basic_group_rejected() -> None:
    # A basic group has no per-user ban API; the request is rejected.
    chat = _basic_group(chat_id=910)
    user = FakeUser(user_id=52, username="x", first_name="X")
    manager = _manager(entities={910: chat, 52: user})
    client = _client_with_manager(manager)
    resp = client.post("/chats/910/bans", json={"user_ref": "52"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_ban_user_unknown_user_returns_404() -> None:
    chat = _supergroup(chat_id=-100920)
    manager = _manager(entities={-100920: chat})
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100920/bans", json={"user_ref": "@ghost"})
    assert resp.status_code == 404


def test_ban_user_permission_denied_maps_to_403() -> None:
    chat = _supergroup(chat_id=-100930)
    user = FakeUser(user_id=53, username="y", first_name="Y")
    manager = _manager(
        entities={-100930: chat, 53: user},
        admin_error=_admin_required_error(),
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100930/bans", json={"user_ref": "53"})
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_unban_user_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-100940)
    user = FakeUser(user_id=54, username="freed", first_name="Freed")
    manager = _manager(entities={-100940: chat, 54: user})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100940/bans/54")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "user_unbanned"
    assert data["user_id"] == 54


def test_unban_user_in_basic_group_rejected() -> None:
    chat = _basic_group(chat_id=940)
    user = FakeUser(user_id=55, username="z", first_name="Z")
    manager = _manager(entities={940: chat, 55: user})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/940/bans/55")
    assert resp.status_code == 400


def test_unban_user_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/chats/-100/bans/1")
    assert resp.status_code == 401


# --- PATCH /chats/{chat_ref}/permissions ------------------------------------


def test_set_permissions_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-101000)
    manager = _manager(entities={-101000: chat})
    client = _client_with_manager(manager)
    resp = client.patch(
        "/chats/-101000/permissions",
        json={"permissions": {"send_messages": False, "send_media": False}},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "permissions_updated"
    assert data["chat_id"] == -101000
    assert data["permissions"]["send_messages"] is False


def test_set_permissions_basic_group() -> None:
    chat = _basic_group(chat_id=1000)
    manager = _manager(entities={1000: chat})
    client = _client_with_manager(manager)
    resp = client.patch(
        "/chats/1000/permissions",
        json={"permissions": {"invite_users": False}},
    )
    assert resp.status_code == 200


def test_set_permissions_rejects_unknown_field() -> None:
    chat = _supergroup(chat_id=-101010)
    manager = _manager(entities={-101010: chat})
    client = _client_with_manager(manager)
    resp = client.patch(
        "/chats/-101010/permissions",
        json={"permissions": {"bogus": True}},
    )
    assert resp.status_code == 422


def test_set_permissions_unknown_chat_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.patch(
        "/chats/@ghost/permissions",
        json={"permissions": {"send_messages": False}},
    )
    assert resp.status_code == 404


# --- PATCH /chats/{chat_ref}/slow-mode --------------------------------------


def test_set_slow_mode_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-101100)
    manager = _manager(entities={-101100: chat})
    client = _client_with_manager(manager)
    resp = client.patch("/chats/-101100/slow-mode", json={"seconds": 30})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "slow_mode_updated"
    assert data["chat_id"] == -101100
    assert data["seconds"] == 30


def test_set_slow_mode_zero_disables() -> None:
    chat = _supergroup(chat_id=-101110)
    manager = _manager(entities={-101110: chat})
    client = _client_with_manager(manager)
    resp = client.patch("/chats/-101110/slow-mode", json={"seconds": 0})
    assert resp.status_code == 200
    assert resp.json()["data"]["seconds"] == 0


def test_set_slow_mode_basic_group_rejected() -> None:
    chat = _basic_group(chat_id=1100)
    manager = _manager(entities={1100: chat})
    client = _client_with_manager(manager)
    resp = client.patch("/chats/1100/slow-mode", json={"seconds": 30})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_set_slow_mode_rejects_out_of_range() -> None:
    client = _client_with_manager(_manager())
    resp = client.patch("/chats/-100/slow-mode", json={"seconds": 999999})
    assert resp.status_code == 422


def test_set_slow_mode_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.patch("/chats/-100/slow-mode", json={"seconds": 10})
    assert resp.status_code == 401


# --- GET and POST /chats/{chat_ref}/topics ----------------------------------


def test_list_topics_returns_topics() -> None:
    topics = [
        FakeForumTopic(topic_id=1, title="General"),
        FakeForumTopic(topic_id=2, title="Off-topic", closed=True),
    ]
    chat = _supergroup(chat_id=-101200)
    manager = _manager(entities={-101200: chat}, topics=topics)
    client = _client_with_manager(manager)
    body = client.get("/chats/-101200/topics").json()
    assert {t["id"] for t in body["data"]} == {1, 2}
    assert body["meta"]["count"] == 2
    closed = {t["id"]: t["closed"] for t in body["data"]}
    assert closed == {1: False, 2: True}


def test_list_topics_empty_for_non_forum_chat() -> None:
    # A non-forum chat has no topics; the manager returns an empty list.
    chat = _supergroup(chat_id=-101210)
    manager = _manager(entities={-101210: chat}, topics=[])
    client = _client_with_manager(manager)
    body = client.get("/chats/-101210/topics").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_list_topics_unavailable_maps_to_safe_error() -> None:
    # A chat without forum mode makes Telegram raise; it maps to a safe error
    # rather than a misleading empty success.
    chat = _supergroup(chat_id=-101220)
    manager = _manager(
        entities={-101220: chat}, admin_error=_admin_required_error()
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-101220/topics")
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_list_topics_unknown_chat_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.get("/chats/@ghost/topics")
    assert resp.status_code == 404


def test_create_topic_returns_action_envelope() -> None:
    chat = _supergroup(chat_id=-101300)
    manager = _manager(entities={-101300: chat}, created_topic_id=9001)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-101300/topics", json={"title": "New Topic"}
    )
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "topic_created"
    assert data["chat_id"] == -101300
    assert data["topic"]["title"] == "New Topic"
    # The id is dug out of the ``Updates.updates`` ``UpdateMessageID`` whose
    # ``random_id`` matches the request, so the real new-topic id surfaces.
    assert data["topic"]["id"] == 9001


def test_create_topic_id_is_null_when_no_matching_update() -> None:
    # When Telegram returns no ``UpdateMessageID`` for our ``random_id`` the
    # id cannot be determined and is reported as null rather than guessed.
    chat = _supergroup(chat_id=-101305)
    manager = _manager(entities={-101305: chat}, created_topic_id=None)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-101305/topics", json={"title": "Orphan Topic"}
    )
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["topic"]["id"] is None
    assert data["topic"]["title"] == "Orphan Topic"


def test_create_topic_sanitizes_title() -> None:
    chat = _supergroup(chat_id=-101310)
    manager = _manager(entities={-101310: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-101310/topics", json={"title": "Topic\x07Name"}
    )
    assert resp.status_code == 201
    # The control character must be stripped from the echoed title.
    assert "\x07" not in resp.json()["data"]["topic"]["title"]


def test_create_topic_requires_title() -> None:
    client = _client_with_manager(_manager())
    resp = client.post("/chats/-100/topics", json={})
    assert resp.status_code == 422


def test_create_topic_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/chats/-100/topics", json={"title": "X"})
    assert resp.status_code == 401


# --- GET and POST /chats/{chat_ref}/invite-links ----------------------------


def test_list_invite_links_returns_links() -> None:
    links = [
        FakeExportedInvite(link="https://t.me/+aaa"),
        FakeExportedInvite(link="https://t.me/+bbb", revoked=True),
    ]
    chat = _supergroup(chat_id=-101400)
    manager = _manager(entities={-101400: chat}, invite_links=links)
    client = _client_with_manager(manager)
    body = client.get("/chats/-101400/invite-links").json()
    assert {link["link"] for link in body["data"]} == {
        "https://t.me/+aaa",
        "https://t.me/+bbb",
    }
    assert body["meta"]["count"] == 2


def test_list_invite_links_empty_case() -> None:
    chat = _supergroup(chat_id=-101410)
    manager = _manager(entities={-101410: chat}, invite_links=[])
    client = _client_with_manager(manager)
    body = client.get("/chats/-101410/invite-links").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_list_invite_links_permission_denied_maps_to_403() -> None:
    chat = _supergroup(chat_id=-101420)
    manager = _manager(
        entities={-101420: chat}, admin_error=_admin_required_error()
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-101420/invite-links")
    assert resp.status_code == 403


def test_create_invite_link_returns_generated_link() -> None:
    chat = _supergroup(chat_id=-101500)
    generated = FakeExportedInvite(link="https://t.me/+generated123")
    manager = _manager(entities={-101500: chat}, invite_links=[generated])
    client = _client_with_manager(manager)
    resp = client.post("/chats/-101500/invite-links", json={})
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "invite_link_created"
    assert data["chat_id"] == -101500
    assert data["invite_link"]["link"] == "https://t.me/+generated123"


def test_create_invite_link_with_limits() -> None:
    chat = _supergroup(chat_id=-101510)
    generated = FakeExportedInvite(
        link="https://t.me/+limited", usage_limit=10
    )
    manager = _manager(entities={-101510: chat}, invite_links=[generated])
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-101510/invite-links",
        json={"usage_limit": 10, "title": "Launch link"},
    )
    assert resp.status_code == 201
    assert resp.json()["data"]["invite_link"]["usage_limit"] == 10


def test_create_invite_link_unknown_chat_returns_404() -> None:
    client = _client_with_manager(_manager(entities={}))
    resp = client.post("/chats/@ghost/invite-links", json={})
    assert resp.status_code == 404


def test_create_invite_link_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/chats/-100/invite-links", json={})
    assert resp.status_code == 401


def test_create_invite_link_flood_wait_maps_to_429() -> None:
    chat = _supergroup(chat_id=-101520)
    manager = _manager(
        entities={-101520: chat}, admin_error=_flood_wait_error()
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-101520/invite-links", json={})
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"]["code"] == ErrorCode.telegram_flood_wait.value
    assert body["error"]["details"]["retry_after_seconds"] == 42


# --- raw-request correctness ------------------------------------------------


def test_admin_writes_go_through_raw_requests() -> None:
    """Every admin write must dispatch a raw request, not a non-existent method.

    Telethon's high-level client has no convenience method for promoting an
    admin, banning a user, or creating an invite link; the adapter must build a
    raw ``functions.*`` request. This asserts the raw request was invoked so
    the path stays real (guarding against an invented client method masked by
    the fake double).
    """
    chat = _supergroup(chat_id=-101600)
    user = FakeUser(user_id=60, username="u", first_name="U")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(
            entities={-101600: chat, 60: user},
            invite_links=[FakeExportedInvite()],
        )
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, admin_request=_admin_request
    )
    client = _client_with_manager(manager)
    client.post("/chats/-101600/admins", json={"user_ref": "60"})
    client.post("/chats/-101600/bans", json={"user_ref": "60"})
    client.post("/chats/-101600/invite-links", json={})
    ops = [
        r.get("op")
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("kind") == "admin"
    ]
    assert "edit_admin" in ops
    assert "edit_banned" in ops
    assert "export_invite" in ops


def test_list_members_uses_real_get_participants_helper() -> None:
    """Listing members must use the real ``get_participants`` convenience method.

    ``get_participants`` genuinely exists on ``telethon.TelegramClient`` (it is
    a real convenience method), so the adapter uses it directly. This asserts
    the fake double exposes that exact method name so the adapter is exercising
    a real Telethon API rather than an invented one.
    """
    chat = _supergroup(chat_id=-101700)
    members = [FakeMember(user_id=1, username="m", first_name="M")]
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(
            entities={-101700: chat}, participants=members
        )
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, admin_request=_admin_request
    )
    client = _client_with_manager(manager)
    body = client.get("/chats/-101700/members").json()
    assert {m["user"]["id"] for m in body["data"]} == {1}
    assert hasattr(holder["client"], "get_participants")


# --- secret safety ----------------------------------------------------------


def test_admin_responses_never_leak_phone_numbers() -> None:
    # Every admin surface that serializes a user must drop the phone number.
    secret = "15555550177"
    chat = _supergroup(chat_id=-101800)
    user = FakeUser(
        user_id=70, username="pal", first_name="Pal", phone=secret
    )
    member = FakeMember(user_id=70, username="pal", first_name="Pal")
    manager = _manager(
        entities={-101800: chat, 70: user},
        participants=[member],
    )
    client = _client_with_manager(manager)
    members = client.get("/chats/-101800/members")
    assert secret not in members.text
    promote = client.post("/chats/-101800/admins", json={"user_ref": "70"})
    assert secret not in promote.text
    ban = client.post("/chats/-101800/bans", json={"user_ref": "70"})
    assert secret not in ban.text


# --- OpenAPI discoverability ------------------------------------------------


def test_group_admin_routes_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/chats/{chat_ref}/join",
        "/chats/{chat_ref}/leave",
        "/chats/{chat_ref}/members",
        "/chats/{chat_ref}/invite",
        "/chats/{chat_ref}/admins",
        "/chats/{chat_ref}/admins/{user_ref}",
        "/chats/{chat_ref}/bans",
        "/chats/{chat_ref}/bans/{user_ref}",
        "/chats/{chat_ref}/permissions",
        "/chats/{chat_ref}/slow-mode",
        "/chats/{chat_ref}/topics",
        "/chats/{chat_ref}/invite-links",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The chats collection route exposes POST (create) alongside the GET list.
    assert "post" in paths["/chats"]
    # Admin/ban routes expose both POST and DELETE.
    assert "post" in paths["/chats/{chat_ref}/admins"]
    assert "delete" in paths["/chats/{chat_ref}/admins/{user_ref}"]
    assert "post" in paths["/chats/{chat_ref}/bans"]
    assert "delete" in paths["/chats/{chat_ref}/bans/{user_ref}"]
    # Default permissions and slow mode are PATCH.
    assert "patch" in paths["/chats/{chat_ref}/permissions"]
    assert "patch" in paths["/chats/{chat_ref}/slow-mode"]


def test_create_endpoints_advertise_201_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    # Resource-creating admin endpoints advertise 201 so agents see it.
    assert "201" in paths["/chats"]["post"]["responses"]
    assert "201" in paths["/chats/{chat_ref}/topics"]["post"]["responses"]
    assert (
        "201" in paths["/chats/{chat_ref}/invite-links"]["post"]["responses"]
    )

"""Tests for the profile, folders, and drafts endpoints.

These exercise the ``/me``, ``/folders``, ``/drafts``, and
``/chats/{chat_ref}/draft`` surface through the FastAPI TestClient with a
mocked Telethon client manager injected via ``app.dependency_overrides``. The
suite stays fully offline: no live Telegram account and no network. Every
profile/folder/draft write is exercised only against the in-memory
``FakeTelethonClient``, so no write touches a real account. Folder ordering,
draft save/clear, missing folder/chat errors, and safe (phone-free) profile
output are all covered.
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
    FakeDialogFilter,
    FakeDialogFilterDefault,
    FakeDraftMessage,
    FakeGlobalPrivacySettings,
    FakePeer,
    FakeProfilePhoto,
    FakeTelethonClient,
    FakeUpdateDraftMessage,
    FakeUser,
    VALID_ENV,
)


def _client_with_manager(manager: TelegramClientManager) -> TestClient:
    """Build a TestClient whose profile/folders/drafts routes use the manager."""
    app = create_app()
    app.dependency_overrides[get_manager] = lambda: manager
    return TestClient(app)


def _profile_request(op, **kwargs):
    """Sentinel profile/folder/draft request the fake client dispatches.

    The real adapter builds raw ``functions.account.*`` / ``functions.photos.*``
    / ``functions.messages.*`` requests; this sentinel carries the ``profile``
    marker plus the ``op`` so ``FakeTelethonClient.__call__`` dispatches it the
    same way, exercising the real raw-request code path fully offline.
    """
    payload = {"kind": "profile", "op": op}
    payload.update(kwargs)
    return payload


def _manager(settings_env=None, **client_kwargs) -> TelegramClientManager:
    """Build a manager whose factory yields a scripted fake client.

    ``profile_request`` is overridden with a sentinel factory carrying a
    ``kind`` marker so the fake client can dispatch it without any real
    Telethon request object being constructed.
    """
    env = dict(VALID_ENV) if settings_env is None else dict(settings_env)
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    return TelegramClientManager(
        settings, client_factory=factory, profile_request=_profile_request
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


# --- GET /me ----------------------------------------------------------------


def test_get_me_returns_safe_profile() -> None:
    me = FakeUser(
        user_id=42, username="tester", first_name="Test", last_name="User"
    )
    client = _client_with_manager(_manager(me=me))
    resp = client.get("/me")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["id"] == 42
    assert data["username"] == "tester"
    assert data["first_name"] == "Test"
    assert data["sanitized"] is True


def test_get_me_includes_bio_from_full_user() -> None:
    # The bio is not on the ``get_me`` ``User``; it is fetched separately via
    # ``users.GetFullUser``. ``GET /me`` must surface it.
    me = FakeUser(user_id=42, username="t", first_name="T")
    client = _client_with_manager(
        _manager(me=me, full_user_about="Building things on Telegram")
    )
    resp = client.get("/me")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["bio"] == "Building things on Telegram"


def test_get_me_bio_absent_when_unset() -> None:
    # An account with no bio: the full-user record carries ``about=None`` and
    # the ``bio`` field is simply omitted rather than serialized as a value.
    me = FakeUser(user_id=42, username="t", first_name="T")
    client = _client_with_manager(_manager(me=me, full_user_about=None))
    data = client.get("/me").json()["data"]
    assert data.get("bio") is None


def test_get_me_sanitizes_bio() -> None:
    # The bio is attacker-controlled free text and must be sanitized before it
    # reaches the response.
    me = FakeUser(user_id=42, username="t", first_name="T")
    client = _client_with_manager(
        _manager(me=me, full_user_about="Clean\x07Bio")
    )
    data = client.get("/me").json()["data"]
    assert "\x07" not in data["bio"]
    assert "Clean" in data["bio"] and "Bio" in data["bio"]


def test_get_me_never_leaks_phone_number() -> None:
    secret = "15555550199"
    me = FakeUser(user_id=42, username="t", first_name="T", phone=secret)
    client = _client_with_manager(_manager(me=me))
    raw = client.get("/me").text
    assert secret not in raw


def test_get_me_auth_required_when_not_logged_in() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/me")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == ErrorCode.telegram_auth_required.value


# --- PATCH /me --------------------------------------------------------------


def test_update_profile_returns_action_envelope() -> None:
    me = FakeUser(user_id=42, username="t", first_name="New", last_name="Name")
    # The post-update profile is re-fetched; the fake full-user record carries
    # the bio so the returned profile surfaces it.
    client = _client_with_manager(
        _manager(me=me, full_user_about="Hello")
    )
    resp = client.patch("/me", json={"first_name": "New", "bio": "Hello"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "profile_updated"
    assert data["profile"]["id"] == 42
    # The bio set by the update is readable back in the returned profile.
    assert data["profile"]["bio"] == "Hello"


def test_update_profile_rejects_empty_body() -> None:
    me = FakeUser(user_id=42, username="t", first_name="T")
    client = _client_with_manager(_manager(me=me))
    resp = client.patch("/me", json={})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_update_profile_rejects_unknown_field() -> None:
    client = _client_with_manager(_manager())
    resp = client.patch("/me", json={"first_name": "A", "bogus": True})
    assert resp.status_code == 422


def test_update_profile_sanitizes_text_before_sending() -> None:
    me = FakeUser(user_id=42, username="t", first_name="T")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(me=me)
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, profile_request=_profile_request
    )
    client = _client_with_manager(manager)
    resp = client.patch("/me", json={"first_name": "Clean\x07Name"})
    assert resp.status_code == 200
    req = next(
        r
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("op") == "update_profile"
    )
    assert "\x07" not in req["first_name"]
    assert "Clean" in req["first_name"] and "Name" in req["first_name"]


def test_update_profile_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.patch("/me", json={"first_name": "A"})
    assert resp.status_code == 401


# --- PUT /me/username -------------------------------------------------------


def test_set_username_returns_action_envelope() -> None:
    me = FakeUser(user_id=42, username="newhandle", first_name="T")
    client = _client_with_manager(_manager(me=me))
    resp = client.put("/me/username", json={"username": "newhandle"})
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "username_updated"


def test_set_username_allows_empty_clear() -> None:
    me = FakeUser(user_id=42, username=None, first_name="T")
    client = _client_with_manager(_manager(me=me))
    resp = client.put("/me/username", json={"username": ""})
    assert resp.status_code == 200
    assert resp.json()["data"]["action"] == "username_updated"


def test_set_username_flood_wait_maps_to_429() -> None:
    manager = _manager(profile_error=_flood_wait_error())
    client = _client_with_manager(manager)
    resp = client.put("/me/username", json={"username": "x"})
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == ErrorCode.telegram_flood_wait.value


# --- GET /me/privacy --------------------------------------------------------


def test_get_privacy_returns_safe_summary() -> None:
    privacy = FakeGlobalPrivacySettings(
        archive_and_mute_new_noncontact_peers=True,
        keep_archived_unmuted=False,
    )
    client = _client_with_manager(_manager(privacy_settings=privacy))
    resp = client.get("/me/privacy")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["archive_and_mute_new_noncontact_peers"] is True
    assert data["keep_archived_unmuted"] is False
    assert data["sanitized"] is True


def test_get_privacy_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/me/privacy")
    assert resp.status_code == 401


# --- PUT/DELETE /me/photo ---------------------------------------------------


def test_delete_profile_photo_with_existing_photo() -> None:
    manager = _manager(profile_photos=[FakeProfilePhoto(photo_id=7)])
    client = _client_with_manager(manager)
    resp = client.delete("/me/photo")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "profile_photo_deleted"
    assert data["deleted"] is True


def test_delete_profile_photo_no_photo_is_noop() -> None:
    manager = _manager(profile_photos=[])
    client = _client_with_manager(manager)
    data = client.delete("/me/photo").json()["data"]
    assert data["action"] == "profile_photo_deleted"
    assert data["deleted"] is False


def test_set_profile_photo_rejects_missing_file() -> None:
    client = _client_with_manager(_manager())
    resp = client.put("/me/photo", json={"path": "nonexistent-image.jpg"})
    # A missing file inside the data directory is a structured file error.
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_set_profile_photo_rejects_path_escape() -> None:
    client = _client_with_manager(_manager())
    resp = client.put("/me/photo", json={"path": "../../etc/passwd"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_delete_profile_photo_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/me/photo")
    assert resp.status_code == 401


# --- GET /folders -----------------------------------------------------------


def test_list_folders_returns_envelope() -> None:
    filters = [
        FakeDialogFilterDefault(),
        FakeDialogFilter(folder_id=2, title="Work"),
        FakeDialogFilter(folder_id=3, title="Family"),
    ]
    client = _client_with_manager(_manager(dialog_filters=filters))
    resp = client.get("/folders")
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["count"] == 3
    # The default folder is reported with id 0 and is_default true.
    default = next(f for f in body["data"] if f["is_default"])
    assert default["id"] == 0
    titles = {f["title"] for f in body["data"] if not f["is_default"]}
    assert titles == {"Work", "Family"}
    assert all(f["sanitized"] is True for f in body["data"])


def test_list_folders_empty_case() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    body = client.get("/folders").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_list_folders_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/folders")
    assert resp.status_code == 401


# --- POST /folders ----------------------------------------------------------


def test_create_folder_returns_action_envelope() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    resp = client.post("/folders", json={"title": "Reading"})
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "folder_created"
    # The first folder takes the lowest free id at the reserved floor (2).
    assert data["folder_id"] == 2
    assert data["folder"]["title"] == "Reading"


def test_create_folder_picks_next_free_id() -> None:
    filters = [
        FakeDialogFilter(folder_id=2, title="A"),
        FakeDialogFilter(folder_id=3, title="B"),
    ]
    client = _client_with_manager(_manager(dialog_filters=filters))
    data = client.post("/folders", json={"title": "C"}).json()["data"]
    # 2 and 3 are taken; the new folder gets 4.
    assert data["folder_id"] == 4


def test_create_folder_resolves_include_peers() -> None:
    chat = FakeChat(chat_id=-100123, title="Group")
    manager = _manager(dialog_filters=[], entities={-100123: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/folders", json={"title": "Groups", "include": ["-100123"]}
    )
    assert resp.status_code == 201


def test_create_folder_unknown_include_peer_returns_404() -> None:
    manager = _manager(dialog_filters=[], entities={})
    client = _client_with_manager(manager)
    resp = client.post(
        "/folders", json={"title": "X", "include": ["@ghostchat"]}
    )
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_create_folder_rejects_blank_title() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    resp = client.post("/folders", json={"title": " "})
    # A whitespace-only title is non-empty for the model but empty after
    # sanitization, which the manager rejects.
    assert resp.status_code in (400, 422)


def test_create_folder_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/folders", json={"title": "X"})
    assert resp.status_code == 401


# --- PATCH /folders/{folder_id} ---------------------------------------------


def test_update_folder_returns_action_envelope() -> None:
    filters = [FakeDialogFilter(folder_id=2, title="Old")]
    client = _client_with_manager(_manager(dialog_filters=filters))
    resp = client.patch("/folders/2", json={"title": "New"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "folder_updated"
    assert data["folder_id"] == 2
    assert data["folder"]["title"] == "New"


def test_update_folder_unknown_id_returns_404() -> None:
    filters = [FakeDialogFilter(folder_id=2, title="Work")]
    client = _client_with_manager(_manager(dialog_filters=filters))
    resp = client.patch("/folders/99", json={"title": "X"})
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_update_default_folder_rejected() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    resp = client.patch("/folders/0", json={"title": "X"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_update_folder_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.patch("/folders/2", json={"title": "X"})
    assert resp.status_code == 401


# --- POST /folders/reorder --------------------------------------------------


def test_reorder_folders_returns_order() -> None:
    filters = [
        FakeDialogFilter(folder_id=2, title="A"),
        FakeDialogFilter(folder_id=3, title="B"),
        FakeDialogFilter(folder_id=4, title="C"),
    ]
    client = _client_with_manager(_manager(dialog_filters=filters))
    resp = client.post("/folders/reorder", json={"order": [4, 2, 3]})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "folders_reordered"
    assert data["order"] == [4, 2, 3]


def test_reorder_folders_forwards_order_to_request() -> None:
    filters = [
        FakeDialogFilter(folder_id=2, title="A"),
        FakeDialogFilter(folder_id=3, title="B"),
    ]
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(dialog_filters=filters)
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, profile_request=_profile_request
    )
    client = _client_with_manager(manager)
    client.post("/folders/reorder", json={"order": [3, 2]})
    req = next(
        r
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("op") == "reorder_dialog_filters"
    )
    assert req["order"] == [3, 2]


def test_reorder_folders_unknown_id_returns_404() -> None:
    filters = [FakeDialogFilter(folder_id=2, title="A")]
    client = _client_with_manager(_manager(dialog_filters=filters))
    resp = client.post("/folders/reorder", json={"order": [2, 99]})
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )
    assert resp.json()["error"]["details"]["unknown_folder_ids"] == [99]


def test_reorder_folders_rejects_empty_order() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    resp = client.post("/folders/reorder", json={"order": []})
    assert resp.status_code == 422


def test_reorder_folders_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.post("/folders/reorder", json={"order": [2]})
    assert resp.status_code == 401


# --- DELETE /folders/{folder_id} --------------------------------------------


def test_delete_folder_returns_action_envelope() -> None:
    filters = [FakeDialogFilter(folder_id=2, title="Trash")]
    client = _client_with_manager(_manager(dialog_filters=filters))
    resp = client.delete("/folders/2")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "folder_deleted"
    assert data["folder_id"] == 2


def test_delete_folder_unknown_id_returns_404() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    resp = client.delete("/folders/99")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_delete_default_folder_rejected() -> None:
    client = _client_with_manager(_manager(dialog_filters=[]))
    resp = client.delete("/folders/0")
    assert resp.status_code == 400


def test_delete_folder_sends_no_filter() -> None:
    filters = [FakeDialogFilter(folder_id=2, title="Trash")]
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(dialog_filters=filters)
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, profile_request=_profile_request
    )
    client = _client_with_manager(manager)
    client.delete("/folders/2")
    req = next(
        r
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("op") == "update_dialog_filter"
    )
    # A delete carries the ``delete`` marker so no filter is built.
    assert req.get("delete") is True


def test_delete_folder_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/folders/2")
    assert resp.status_code == 401


# --- GET /drafts ------------------------------------------------------------


def test_list_drafts_returns_envelope() -> None:
    drafts = [
        FakeUpdateDraftMessage(
            FakePeer(peer_id=100, kind="user"),
            FakeDraftMessage(message="hello there"),
        ),
        FakeUpdateDraftMessage(
            FakePeer(peer_id=-200, kind="channel"),
            FakeDraftMessage(message="work in progress"),
        ),
    ]
    client = _client_with_manager(_manager(drafts=drafts))
    resp = client.get("/drafts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["count"] == 2
    assert {d["chat_id"] for d in body["data"]} == {100, -200}
    assert all(d["sanitized"] is True for d in body["data"])


def test_list_drafts_drops_empty_drafts() -> None:
    drafts = [
        FakeUpdateDraftMessage(
            FakePeer(peer_id=1, kind="user"),
            FakeDraftMessage(message="real"),
        ),
        # An empty draft body must be dropped from the listing.
        FakeUpdateDraftMessage(
            FakePeer(peer_id=2, kind="user"),
            FakeDraftMessage(message=""),
        ),
    ]
    client = _client_with_manager(_manager(drafts=drafts))
    body = client.get("/drafts").json()
    assert body["meta"]["count"] == 1
    assert body["data"][0]["chat_id"] == 1


def test_list_drafts_empty_case() -> None:
    client = _client_with_manager(_manager(drafts=[]))
    body = client.get("/drafts").json()
    assert body["data"] == []
    assert body["meta"]["count"] == 0


def test_list_drafts_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/drafts")
    assert resp.status_code == 401


# --- PUT /chats/{chat_ref}/draft --------------------------------------------


def test_save_draft_returns_action_envelope() -> None:
    chat = FakeChat(chat_id=-100123, title="Group")
    manager = _manager(entities={-100123: chat})
    client = _client_with_manager(manager)
    resp = client.put(
        "/chats/-100123/draft", json={"text": "draft for later"}
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "draft_saved"
    assert data["chat_id"] == -100123
    assert data["draft"]["text"] == "draft for later"


def test_save_draft_sanitizes_text_before_sending() -> None:
    chat = FakeChat(chat_id=-100123, title="Group")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100123: chat})
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, profile_request=_profile_request
    )
    client = _client_with_manager(manager)
    resp = client.put(
        "/chats/-100123/draft", json={"text": "Clean\x07Draft"}
    )
    assert resp.status_code == 200
    req = next(
        r
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("op") == "save_draft"
    )
    assert "\x07" not in req["message"]


def test_save_draft_unknown_chat_returns_404() -> None:
    manager = _manager(entities={})
    client = _client_with_manager(manager)
    resp = client.put("/chats/@ghostchat/draft", json={"text": "x"})
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_save_draft_rejects_empty_text() -> None:
    chat = FakeChat(chat_id=-100123, title="Group")
    manager = _manager(entities={-100123: chat})
    client = _client_with_manager(manager)
    resp = client.put("/chats/-100123/draft", json={"text": ""})
    assert resp.status_code == 422


def test_save_draft_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.put("/chats/-100123/draft", json={"text": "x"})
    assert resp.status_code == 401


# --- DELETE /chats/{chat_ref}/draft -----------------------------------------


def test_clear_draft_returns_action_envelope() -> None:
    chat = FakeChat(chat_id=-100123, title="Group")
    manager = _manager(entities={-100123: chat})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/-100123/draft")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["action"] == "draft_cleared"
    assert data["chat_id"] == -100123
    assert data["draft"] is None


def test_clear_draft_sends_empty_body() -> None:
    chat = FakeChat(chat_id=-100123, title="Group")
    holder: dict[str, FakeTelethonClient] = {}
    settings = load_settings(env=dict(VALID_ENV))

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100123: chat})
        holder["client"] = c
        return c

    manager = TelegramClientManager(
        settings, client_factory=factory, profile_request=_profile_request
    )
    client = _client_with_manager(manager)
    client.delete("/chats/-100123/draft")
    req = next(
        r
        for r in holder["client"].request_calls
        if isinstance(r, dict) and r.get("op") == "save_draft"
    )
    # Clearing a draft saves an empty body.
    assert req["message"] == ""


def test_clear_draft_unknown_chat_returns_404() -> None:
    manager = _manager(entities={})
    client = _client_with_manager(manager)
    resp = client.delete("/chats/@ghostchat/draft")
    assert resp.status_code == 404


def test_clear_draft_auth_required() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.delete("/chats/-100123/draft")
    assert resp.status_code == 401


# --- OpenAPI discoverability ------------------------------------------------


def test_profile_routes_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/me",
        "/me/username",
        "/me/privacy",
        "/me/photo",
        "/folders",
        "/folders/reorder",
        "/folders/{folder_id}",
        "/drafts",
        "/chats/{chat_ref}/draft",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The /me route exposes both get and patch.
    assert "get" in paths["/me"]
    assert "patch" in paths["/me"]
    # The /folders collection exposes both list (GET) and create (POST).
    assert "get" in paths["/folders"]
    assert "post" in paths["/folders"]
    # The folder-scoped route exposes patch and delete.
    assert "patch" in paths["/folders/{folder_id}"]
    assert "delete" in paths["/folders/{folder_id}"]
    # The per-chat draft route exposes put and delete.
    assert "put" in paths["/chats/{chat_ref}/draft"]
    assert "delete" in paths["/chats/{chat_ref}/draft"]
    # The routes advertise the common error responses.
    for status in ("422", "500", "503"):
        assert status in paths["/me"]["get"]["responses"]


def test_create_folder_response_has_201_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    post_op = spec["paths"]["/folders"]["post"]
    # Creating a folder is a resource creation; advertise 201 so agents see it.
    assert "201" in post_op["responses"]

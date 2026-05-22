"""Tests for the media upload, send, inspect, and download endpoints.

These exercise the ``/media`` and chat-scoped media surface through the FastAPI
TestClient with a mocked Telethon client manager injected via
``app.dependency_overrides``. The suite stays fully offline: no live Telegram
account and no network. Upload/send paths are exercised against a temporary
data directory (never the real ``/data``) so no real account-modifying
operation is performed.

Coverage focuses on the task's acceptance criteria: missing files, unwritable
destinations, safe filenames, MIME/size metadata, no automatic file opening,
path-traversal containment, and structured file errors.
"""

from __future__ import annotations

import os

from fastapi.testclient import TestClient

from app.accounts import get_manager
from app.config import load_settings
from app.errors import ErrorCode
from app.main import create_app
from app.telegram import TelegramClientManager
from tests.conftest import (
    FakeChat,
    FakeDocument,
    FakeMediaDocument,
    FakeMediaPhoto,
    FakeMessage,
    FakeMessageEmpty,
    FakeSentMessage,
    FakeTelethonClient,
    VALID_ENV,
)


def _client_with_manager(manager: TelegramClientManager) -> TestClient:
    """Build a TestClient whose media routes use the given manager."""
    app = create_app()
    app.dependency_overrides[get_manager] = lambda: manager
    return TestClient(app)


def _manager(data_dir: str, **client_kwargs) -> TelegramClientManager:
    """Build a manager rooted at ``data_dir`` with a scripted fake client.

    ``DATA_DIR`` is set so all file IO is confined to a test-owned temporary
    directory rather than the real ``/data`` bind mount.
    """
    env = dict(VALID_ENV)
    env["DATA_DIR"] = data_dir
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    return TelegramClientManager(settings, client_factory=factory)


def _write_file(data_dir: str, name: str, content: bytes = b"hello") -> str:
    """Create a file inside ``data_dir`` and return its absolute path."""
    path = os.path.join(data_dir, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)
    return path


def _permission_error() -> Exception:
    """A ChatAdminRequiredError-shaped exception mapped to permission-denied."""

    class ChatAdminRequiredError(Exception):
        pass

    return ChatAdminRequiredError()


def _flood_wait_error() -> Exception:
    """A FloodWaitError-shaped exception the error mapper recognizes."""

    class FloodWaitError(Exception):
        def __init__(self) -> None:
            super().__init__("flood")
            self.seconds = 30

    return FloodWaitError()


# --- POST /media/uploads ----------------------------------------------------


def test_register_upload_returns_metadata(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf", b"%PDF-1.4 fake")
    client = _client_with_manager(_manager(data_dir))
    resp = client.post("/media/uploads", json={"path": "doc.pdf"})
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["filename"] == "doc.pdf"
    assert data["size"] == len(b"%PDF-1.4 fake")
    # MIME type is guessed from the extension.
    assert data["mime_type"] == "application/pdf"
    assert data["upload_ref"] == "doc.pdf"


def test_register_upload_missing_file_returns_404(tmp_path) -> None:
    client = _client_with_manager(_manager(str(tmp_path)))
    resp = client.post("/media/uploads", json={"path": "nope.txt"})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_register_upload_rejects_directory(tmp_path) -> None:
    data_dir = str(tmp_path)
    os.makedirs(os.path.join(data_dir, "subdir"))
    client = _client_with_manager(_manager(data_dir))
    resp = client.post("/media/uploads", json={"path": "subdir"})
    # A directory is not a regular file: a structured 400 file error.
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_register_upload_rejects_path_traversal(tmp_path) -> None:
    # A ``..`` component that would escape the data directory is rejected
    # before any filesystem access, with a structured file error.
    client = _client_with_manager(_manager(str(tmp_path)))
    resp = client.post(
        "/media/uploads", json={"path": "../../etc/passwd"}
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"]["code"] == ErrorCode.validation_error.value
    # The host path is never echoed back in the error.
    assert "etc/passwd" not in body["error"]["message"]


def test_register_upload_rejects_absolute_outside_path(tmp_path) -> None:
    # An absolute path outside the data directory is rejected too.
    client = _client_with_manager(_manager(str(tmp_path)))
    resp = client.post("/media/uploads", json={"path": "/etc/hosts"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_register_upload_rejects_empty_path(tmp_path) -> None:
    client = _client_with_manager(_manager(str(tmp_path)))
    resp = client.post("/media/uploads", json={"path": ""})
    assert resp.status_code == 422


def test_register_upload_rejects_unknown_field(tmp_path) -> None:
    client = _client_with_manager(_manager(str(tmp_path)))
    resp = client.post(
        "/media/uploads", json={"path": "x", "bogus": 1}
    )
    assert resp.status_code == 422


def test_register_upload_accepts_nested_path(tmp_path) -> None:
    # A path inside a subdirectory of the data dir is fine; the upload_ref is
    # the data-dir-relative path.
    data_dir = str(tmp_path)
    _write_file(data_dir, "uploads/photo.jpg", b"jpegbytes")
    client = _client_with_manager(_manager(data_dir))
    resp = client.post("/media/uploads", json={"path": "uploads/photo.jpg"})
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["upload_ref"] == os.path.join("uploads", "photo.jpg")
    assert data["mime_type"] == "image/jpeg"
    assert data["filename"] == "photo.jpg"


# --- POST /chats/{chat_ref}/media -------------------------------------------


def test_send_media_returns_action_envelope(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    chat = FakeChat(chat_id=-100, title="Chat")
    sent = FakeSentMessage(message_id=4004, message="here")
    manager = _manager(data_dir, entities={-100: chat}, sent_message=sent)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/media", json={"path": "doc.pdf", "caption": "here"}
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["ok"] is True
    data = body["data"]
    assert data["action"] == "media_sent"
    assert data["chat_id"] == -100
    assert data["message_id"] == 4004
    assert data["message"]["id"] == 4004


def test_send_media_accepts_upload_ref(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    chat = FakeChat(chat_id=-100, title="Chat")
    holder: dict[str, FakeTelethonClient] = {}
    env = dict(VALID_ENV)
    env["DATA_DIR"] = data_dir
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100: chat})
        holder["client"] = c
        return c

    manager = TelegramClientManager(settings, client_factory=factory)
    client = _client_with_manager(manager)
    # First register, then send by the returned reference.
    ref = client.post(
        "/media/uploads", json={"path": "doc.pdf"}
    ).json()["data"]["upload_ref"]
    resp = client.post("/chats/-100/media", json={"upload_ref": ref})
    assert resp.status_code == 201
    # The send_file call received an absolute, confined path.
    call = holder["client"].send_file_calls[0]
    assert os.path.isabs(call["file"])
    assert call["file"].startswith(os.path.realpath(data_dir))


def test_send_media_requires_exactly_one_reference(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(data_dir, entities={-100: chat})
    client = _client_with_manager(manager)
    # Neither provided.
    none = client.post("/chats/-100/media", json={})
    assert none.status_code == 400
    assert none.json()["error"]["code"] == ErrorCode.validation_error.value
    # Both provided.
    both = client.post(
        "/chats/-100/media",
        json={"path": "doc.pdf", "upload_ref": "doc.pdf"},
    )
    assert both.status_code == 400
    assert both.json()["error"]["code"] == ErrorCode.validation_error.value


def test_send_media_missing_file_returns_404(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(str(tmp_path), entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/media", json={"path": "ghost.bin"})
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_send_media_rejects_path_traversal(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(str(tmp_path), entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/media", json={"path": "../../../etc/passwd"}
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_send_media_auth_required_when_not_logged_in(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    manager = _manager(data_dir, authorized=False)
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/media", json={"path": "doc.pdf"})
    assert resp.status_code == 401
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_auth_required.value
    )


def test_send_media_invalid_target_returns_404(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    manager = _manager(data_dir, entities={})
    client = _client_with_manager(manager)
    resp = client.post("/chats/@ghost/media", json={"path": "doc.pdf"})
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_send_media_permission_denied_maps_to_403(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        data_dir,
        entities={-100: chat},
        send_file_error=_permission_error(),
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/media", json={"path": "doc.pdf"})
    assert resp.status_code == 403
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_permission_denied.value
    )


def test_send_media_sanitizes_caption(tmp_path) -> None:
    # Control characters in the agent-supplied caption are stripped before the
    # outgoing media action.
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    chat = FakeChat(chat_id=-100, title="Chat")
    holder: dict[str, FakeTelethonClient] = {}
    env = dict(VALID_ENV)
    env["DATA_DIR"] = data_dir
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        c = FakeTelethonClient(entities={-100: chat})
        holder["client"] = c
        return c

    manager = TelegramClientManager(settings, client_factory=factory)
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/media",
        json={"path": "doc.pdf", "caption": "cap\x07tion"},
    )
    assert resp.status_code == 201
    caption = holder["client"].send_file_calls[0]["caption"]
    assert "\x07" not in caption
    assert "cap" in caption and "tion" in caption


def test_send_media_rejects_invalid_parse_mode(tmp_path) -> None:
    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(data_dir, entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/media",
        json={"path": "doc.pdf", "parse_mode": "rtf"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_send_media_rejects_unknown_field(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(str(tmp_path), entities={-100: chat})
    client = _client_with_manager(manager)
    resp = client.post(
        "/chats/-100/media", json={"path": "x", "bogus": True}
    )
    assert resp.status_code == 422


# --- GET /chats/{chat_ref}/messages/{message_id}/media ----------------------


def test_inspect_media_returns_document_metadata(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    media = FakeMediaDocument(
        FakeDocument(
            mime_type="image/png", size=4096, file_name="diagram.png"
        )
    )
    message = FakeMessage(message_id=70, message="see attached", media=media)
    manager = _manager(
        str(tmp_path), entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/70/media")
    assert resp.status_code == 200
    body = resp.json()
    data = body["data"]
    assert data["kind"] == "document"
    assert data["mime_type"] == "image/png"
    assert data["size"] == 4096
    assert data["filename"] == "diagram.png"
    assert data["sanitized"] is True
    # The source message metadata is exposed in meta.
    assert body["meta"]["chat_id"] == -100
    assert body["meta"]["message_id"] == 70


def test_inspect_media_sanitizes_unsafe_filename(tmp_path) -> None:
    # A document filename carrying directory components is reduced to a
    # path-free basename.
    chat = FakeChat(chat_id=-100, title="Chat")
    media = FakeMediaDocument(
        FakeDocument(file_name="../../etc/evil.sh")
    )
    message = FakeMessage(message_id=71, media=media)
    manager = _manager(
        str(tmp_path), entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    data = client.get("/chats/-100/messages/71/media").json()["data"]
    assert data["filename"] == "evil.sh"
    assert "/" not in data["filename"]


def test_inspect_media_photo(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=72, media=FakeMediaPhoto())
    manager = _manager(
        str(tmp_path), entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    data = client.get("/chats/-100/messages/72/media").json()["data"]
    assert data["kind"] == "photo"
    assert data["mime_type"] == "image/jpeg"


def test_inspect_media_no_media_returns_404(tmp_path) -> None:
    # A message with no attached media yields a structured not_found, distinct
    # from a missing-message error.
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=73, message="text only", media=None)
    manager = _manager(
        str(tmp_path), entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/73/media")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.not_found.value


def test_inspect_media_missing_message_returns_404(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(str(tmp_path), entities={-100: chat}, messages=[])
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/999/media")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_inspect_media_deleted_message_returns_404(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(
        str(tmp_path),
        entities={-100: chat},
        messages=[FakeMessageEmpty(message_id=74)],
    )
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/74/media")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_inspect_media_auth_required(tmp_path) -> None:
    manager = _manager(str(tmp_path), authorized=False)
    client = _client_with_manager(manager)
    resp = client.get("/chats/-100/messages/1/media")
    assert resp.status_code == 401
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_auth_required.value
    )


# --- POST /chats/{chat_ref}/messages/{message_id}/media/download ------------


def test_download_media_writes_into_downloads_dir(tmp_path) -> None:
    data_dir = str(tmp_path)
    chat = FakeChat(chat_id=-100, title="Chat")
    media = FakeMediaDocument(
        FakeDocument(mime_type="application/pdf", file_name="r.pdf")
    )
    message = FakeMessage(message_id=80, media=media)
    manager = _manager(
        data_dir, entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages/80/media/download")
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["action"] == "media_downloaded"
    assert data["message_id"] == 80
    # The file landed inside the data directory's downloads folder.
    downloads = os.path.join(os.path.realpath(data_dir), "downloads")
    assert data["path"].startswith(downloads)
    assert os.path.isfile(data["path"])
    # MIME type is taken from the media's declared type.
    assert data["mime_type"] == "application/pdf"
    assert data["size"] is not None
    # The download never opens or executes the file.
    assert data["opened"] is False


def test_download_media_respects_custom_filename(tmp_path) -> None:
    data_dir = str(tmp_path)
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=81, media=FakeMediaDocument())
    manager = _manager(
        data_dir, entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    data = client.post(
        "/chats/-100/messages/81/media/download",
        params={"filename": "myfile.dat"},
    ).json()["data"]
    assert data["filename"] == "myfile.dat"
    assert os.path.basename(data["path"]) == "myfile.dat"


def test_download_media_sanitizes_custom_filename(tmp_path) -> None:
    # A traversal-laden custom filename is reduced to a safe basename; the file
    # still lands inside the downloads folder.
    data_dir = str(tmp_path)
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=82, media=FakeMediaDocument())
    manager = _manager(
        data_dir, entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    data = client.post(
        "/chats/-100/messages/82/media/download",
        params={"filename": "../../../etc/evil"},
    ).json()["data"]
    assert data["filename"] == "evil"
    downloads = os.path.join(os.path.realpath(data_dir), "downloads")
    assert data["path"].startswith(downloads)


def test_download_media_no_media_returns_404(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=83, message="text only", media=None)
    manager = _manager(
        str(tmp_path), entities={-100: chat}, messages=[message]
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages/83/media/download")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.not_found.value


def test_download_media_missing_message_returns_404(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    manager = _manager(str(tmp_path), entities={-100: chat}, messages=[])
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages/999/media/download")
    assert resp.status_code == 404
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_entity_not_found.value
    )


def test_download_media_unwritable_destination_returns_structured_error(
    tmp_path,
) -> None:
    # When the downloads directory exists but is not writable, the API returns
    # a structured file error rather than a raw traceback.
    data_dir = str(tmp_path)
    downloads = os.path.join(data_dir, "downloads")
    os.makedirs(downloads)
    os.chmod(downloads, 0o500)  # read+execute, not writable
    try:
        chat = FakeChat(chat_id=-100, title="Chat")
        message = FakeMessage(message_id=84, media=FakeMediaDocument())
        manager = _manager(
            data_dir, entities={-100: chat}, messages=[message]
        )
        client = _client_with_manager(manager)
        resp = client.post("/chats/-100/messages/84/media/download")
        assert resp.status_code == 500
        body = resp.json()
        assert body["ok"] is False
        assert body["error"]["code"] == ErrorCode.validation_error.value
        # No raw traceback or host path leaked into the message.
        assert "Traceback" not in body["error"]["message"]
    finally:
        # Restore permissions so the tmp dir can be cleaned up.
        os.chmod(downloads, 0o700)


def test_download_media_none_result_returns_structured_error(
    tmp_path,
) -> None:
    # Telethon can return ``None`` when a message's media is not downloadable;
    # the API maps that to a structured file error, not a crash.
    data_dir = str(tmp_path)
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=85, media=FakeMediaDocument())
    manager = _manager(
        data_dir,
        entities={-100: chat},
        messages=[message],
        download_media_returns_none=True,
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages/85/media/download")
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == ErrorCode.validation_error.value


def test_download_media_auth_required(tmp_path) -> None:
    manager = _manager(str(tmp_path), authorized=False)
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages/1/media/download")
    assert resp.status_code == 401
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_auth_required.value
    )


def test_download_media_flood_wait_maps_to_429(tmp_path) -> None:
    chat = FakeChat(chat_id=-100, title="Chat")
    message = FakeMessage(message_id=86, media=FakeMediaDocument())
    manager = _manager(
        str(tmp_path),
        entities={-100: chat},
        messages=[message],
        download_media_error=_flood_wait_error(),
    )
    client = _client_with_manager(manager)
    resp = client.post("/chats/-100/messages/86/media/download")
    assert resp.status_code == 429
    assert (
        resp.json()["error"]["code"]
        == ErrorCode.telegram_flood_wait.value
    )


# --- secret safety ----------------------------------------------------------


def test_media_responses_never_leak_phone_numbers(tmp_path) -> None:
    from tests.conftest import FakeUser

    data_dir = str(tmp_path)
    _write_file(data_dir, "doc.pdf")
    peer = FakeUser(user_id=900, username="contact", phone="15555550199")
    message = FakeMessage(message_id=90, media=FakeMediaDocument())
    manager = _manager(
        data_dir,
        entities={900: peer},
        messages=[message],
    )
    client = _client_with_manager(manager)
    # Send, inspect, and download against a private peer carrying a phone.
    sent = client.post("/chats/900/media", json={"path": "doc.pdf"})
    assert "15555550199" not in sent.text
    inspected = client.get("/chats/900/messages/90/media")
    assert "15555550199" not in inspected.text
    downloaded = client.post("/chats/900/messages/90/media/download")
    assert "15555550199" not in downloaded.text


# --- OpenAPI discoverability ------------------------------------------------


def test_media_routes_in_openapi() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/media/uploads",
        "/chats/{chat_ref}/media",
        "/chats/{chat_ref}/messages/{message_id}/media",
        "/chats/{chat_ref}/messages/{message_id}/media/download",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The media routes advertise the common error responses.
    uploads_post = paths["/media/uploads"]["post"]
    for status in ("422", "500", "503"):
        assert status in uploads_post["responses"]
    # Upload and send and download are resource creations: advertise 201.
    assert "201" in uploads_post["responses"]
    assert "201" in paths["/chats/{chat_ref}/media"]["post"]["responses"]
    download_post = paths[
        "/chats/{chat_ref}/messages/{message_id}/media/download"
    ]["post"]
    assert "201" in download_post["responses"]

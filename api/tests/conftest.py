"""Shared pytest fixtures for the Telegram Client API test suite.

Tests run fully offline: no live Telegram account and no network. Telegram
connectivity is exercised through :class:`FakeTelethonClient`, an in-memory
stand-in that satisfies the structural interface
:class:`app.telegram.TelegramClient` without importing Telethon's transport.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app

# A syntactically valid (but entirely fake) credential pair. Not a real
# Telegram app; safe to keep in the test source.
VALID_ENV = {
    "TELEGRAM_APP_ID": "1234567",
    "TELEGRAM_API_HASH": "0123456789abcdef0123456789abcdef",
}


class FakeUser:
    """A minimal stand-in for a Telethon ``User`` object (own account)."""

    def __init__(
        self,
        *,
        user_id: int = 42,
        username: str | None = "tester",
        first_name: str | None = "Test",
        last_name: str | None = "User",
        bot: bool = False,
        premium: bool = False,
        phone: str | None = "15555550123",
        contact: bool = False,
    ) -> None:
        self.id = user_id
        self.username = username
        self.first_name = first_name
        self.last_name = last_name
        self.bot = bot
        self.premium = premium
        # Present on real Telethon users; the adapter must never read or
        # surface it. Kept here so tests can prove it does not leak.
        self.phone = phone
        # ``contact`` mirrors Telethon's ``User.contact`` flag: true when the
        # user is in the account's saved contacts. The direct-chat endpoint
        # reads it for ``is_contact``.
        self.contact = contact


class FakeChat:
    """A minimal stand-in for a Telethon ``Chat``/``Channel`` object."""

    def __init__(
        self,
        *,
        chat_id: int = -100123,
        title: str | None = "Test Group",
        username: str | None = None,
        broadcast: bool = False,
        megagroup: bool = True,
        verified: bool = False,
        participants_count: int | None = 12,
    ) -> None:
        self.id = chat_id
        self.title = title
        self.username = username
        self.broadcast = broadcast
        self.megagroup = megagroup
        self.verified = verified
        self.participants_count = participants_count


class FakeDocumentAttribute:
    """A stand-in for a Telethon ``DocumentAttributeFilename``.

    The real attribute carries a ``file_name``; ``media_to_dict`` reads it off
    each entry of a document's ``attributes`` list.
    """

    def __init__(self, *, file_name: str | None = None) -> None:
        self.file_name = file_name


class FakeDocument:
    """A minimal stand-in for a Telethon ``Document``."""

    def __init__(
        self,
        *,
        mime_type: str | None = "application/pdf",
        size: int | None = 2048,
        file_name: str | None = "report.pdf",
    ) -> None:
        self.mime_type = mime_type
        self.size = size
        self.attributes = (
            [FakeDocumentAttribute(file_name=file_name)]
            if file_name is not None
            else []
        )


class FakeMediaDocument:
    """A stand-in for a Telethon ``MessageMediaDocument``.

    ``media_to_dict`` reads the nested ``.document``; a photo-style media uses
    :class:`FakeMediaPhoto` instead.
    """

    def __init__(self, document: FakeDocument | None = None) -> None:
        self.document = document if document is not None else FakeDocument()
        self.photo = None


class FakeMediaPhoto:
    """A stand-in for a Telethon ``MessageMediaPhoto``.

    ``media_to_dict`` only needs the ``.photo`` attribute to be present; the
    object itself carries no document.
    """

    def __init__(self) -> None:
        self.document = None
        self.photo = object()


class FakeForwardHeader:
    """A minimal stand-in for a Telethon ``MessageFwdHeader``."""

    def __init__(
        self,
        *,
        from_name: str | None = None,
        post_author: str | None = None,
        channel_post: int | None = None,
    ) -> None:
        self.date = None
        self.from_id = None
        self.from_name = from_name
        self.post_author = post_author
        self.channel_post = channel_post


class FakeMessage:
    """A minimal stand-in for a Telethon ``Message`` object."""

    def __init__(
        self,
        *,
        message_id: int = 555,
        message: str | None = "hello",
        out: bool = False,
        sender: FakeUser | None = None,
        media: object | None = None,
        fwd_from: FakeForwardHeader | None = None,
    ) -> None:
        self.id = message_id
        self.message = message
        self.text = message
        self.out = out
        self.date = None
        self.from_id = None
        self.reply_to = None
        self.sender = sender
        self.media = media
        self.fwd_from = fwd_from


class MessageEmpty:
    """A stand-in for Telethon's ``MessageEmpty``.

    Telethon returns a ``MessageEmpty`` instance (NOT ``None``) from
    ``get_messages(ids=...)`` when the requested message was deleted. The class
    name is deliberately exactly ``MessageEmpty`` so the manager's structural
    ``type(...).__name__ == "MessageEmpty"`` check fires against the double the
    same way it does against the real Telethon type. A real ``MessageEmpty``
    carries only ``id`` (and ``peer_id``); it has no text, sender, or media.
    """

    def __init__(self, *, message_id: int = 555) -> None:
        self.id = message_id


# Descriptive alias used by tests so call sites read clearly while the class
# name stays exactly ``MessageEmpty`` for the structural check above.
FakeMessageEmpty = MessageEmpty


class FakeDialog:
    """A minimal stand-in for a Telethon ``Dialog`` object.

    A real ``Dialog`` carries the peer entity on ``.entity``; the chat-listing
    code reads that attribute (and tolerates a bare entity too).
    """

    def __init__(self, entity: object, *, unread_count: int = 0) -> None:
        self.entity = entity
        self.unread_count = unread_count


class FakeCommonChats:
    """A minimal stand-in for a Telethon ``messages.Chats`` response.

    The real ``messages.GetCommonChats`` request resolves to an object that
    carries the result on ``.chats``; the manager reads that attribute.
    """

    def __init__(self, chats: list[object]) -> None:
        self.chats = chats


class FakeSentMessage:
    """A minimal stand-in for the Telethon ``Message`` returned by a send.

    ``send_message`` on the real client resolves to the freshly created
    ``Message``; the manager serializes it through ``message_to_dict``. This
    double carries just the fields that serializer reads.
    """

    def __init__(
        self,
        *,
        message_id: int = 1001,
        message: str | None = "hello",
        out: bool = True,
        reply_to_msg_id: int | None = None,
    ) -> None:
        self.id = message_id
        self.message = message
        self.text = message
        self.out = out
        self.date = None
        self.from_id = None
        self.sender = None
        self.media = None
        self.fwd_from = None
        # ``reply_to`` mirrors Telethon's nested ``reply_to.reply_to_msg_id``.
        if reply_to_msg_id is not None:
            self.reply_to = type(
                "FakeReplyTo", (), {"reply_to_msg_id": reply_to_msg_id}
            )()
        else:
            self.reply_to = None


class FakeContacts:
    """A minimal stand-in for a Telethon ``contacts.Contacts`` response.

    The real ``contacts.GetContacts`` request resolves to a
    ``contacts.Contacts`` object carrying the saved contacts on ``.users``;
    the manager reads that attribute and tolerates a bare list too.
    """

    def __init__(self, users: list[object]) -> None:
        self.users = users


class FakeContactsFound:
    """A minimal stand-in for a Telethon ``contacts.Found`` response.

    The real ``contacts.Search`` people-search request resolves to a
    ``contacts.Found`` object carrying matching users on ``.users``; the
    manager reads that attribute and tolerates a bare list too.
    """

    def __init__(self, users: list[object]) -> None:
        self.users = users


class FakeTelethonClient:
    """In-memory Telethon client double.

    Records lifecycle calls and lets each test script the connect/auth/get_me
    behavior, including transient failures, without any network access.
    ``get_entity`` resolves against an injected map of references to entities
    so entity-resolution tests stay fully offline.
    """

    def __init__(
        self,
        *,
        authorized: bool = True,
        me: FakeUser | None = None,
        connect_error: BaseException | None = None,
        authorized_error: BaseException | None = None,
        get_me_error: BaseException | None = None,
        entities: dict[object, object] | None = None,
        get_entity_error: BaseException | None = None,
        dialogs: list[object] | None = None,
        messages: list[object] | None = None,
        common_chats: list[object] | None = None,
        get_messages_error: BaseException | None = None,
        iter_dialogs_error: BaseException | None = None,
        read_error: BaseException | None = None,
        common_chats_error: BaseException | None = None,
        send_message_error: BaseException | None = None,
        delete_messages_error: BaseException | None = None,
        reaction_error: BaseException | None = None,
        sent_message: object | None = None,
        send_file_error: BaseException | None = None,
        download_media_error: BaseException | None = None,
        downloaded_bytes: bytes | None = None,
        download_media_returns_none: bool = False,
        contacts: list[object] | None = None,
        search_users: list[object] | None = None,
        get_contacts_error: BaseException | None = None,
        contact_mutation_error: BaseException | None = None,
        block_error: BaseException | None = None,
    ) -> None:
        self._authorized = authorized
        self._me = me if me is not None else FakeUser()
        self._connected = False
        self._connect_error = connect_error
        self._authorized_error = authorized_error
        self._get_me_error = get_me_error
        # ``get_entity`` looks references up here; missing keys raise a
        # Telethon-style ``ValueError`` (which Telethon itself does).
        self._entities = entities or {}
        self._get_entity_error = get_entity_error
        # Chat-discovery / message-read fixtures. ``messages`` is treated as a
        # newest-first list, mirroring how Telethon orders ``get_messages``.
        self._dialogs = dialogs or []
        self._messages = messages or []
        self._common_chats = common_chats or []
        self._get_messages_error = get_messages_error
        self._iter_dialogs_error = iter_dialogs_error
        self._read_error = read_error
        self._common_chats_error = common_chats_error
        self._send_message_error = send_message_error
        self._delete_messages_error = delete_messages_error
        self._reaction_error = reaction_error
        # The ``Message`` a ``send_message`` call resolves to. Defaults to a
        # generic outgoing message so send tests need not supply one.
        self._sent_message = (
            sent_message if sent_message is not None else FakeSentMessage()
        )
        # Media fixtures. ``send_file`` resolves to ``_sent_message`` like
        # ``send_message`` does; ``download_media`` writes ``downloaded_bytes``
        # to disk (so file-metadata assertions have a real file), unless
        # scripted to fail or to return ``None`` (no downloadable media).
        self._send_file_error = send_file_error
        self._download_media_error = download_media_error
        self._downloaded_bytes = (
            downloaded_bytes if downloaded_bytes is not None else b"fake-bytes"
        )
        self._download_media_returns_none = download_media_returns_none
        # Contacts fixtures. ``contacts`` is the saved-contact list the raw
        # ``contacts.GetContacts`` request resolves to; ``search_users`` is the
        # users the raw ``contacts.Search`` people-search request resolves to.
        # Both requests, like contact-mutation and block requests, go through
        # the callable client and are scripted to fail via the matching error
        # kwargs.
        self._contacts = contacts or []
        self._search_users = search_users or []
        self._get_contacts_error = get_contacts_error
        self._contact_mutation_error = contact_mutation_error
        self._block_error = block_error
        # Call counters / argument captures for assertions.
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.get_entity_calls: list[object] = []
        self.get_messages_calls: list[dict[str, object]] = []
        self.read_calls: list[dict[str, object]] = []
        self.request_calls: list[object] = []
        self.send_message_calls: list[dict[str, object]] = []
        self.delete_messages_calls: list[dict[str, object]] = []
        self.send_file_calls: list[dict[str, object]] = []
        self.download_media_calls: list[dict[str, object]] = []

    async def connect(self) -> None:
        self.connect_calls += 1
        if self._connect_error is not None:
            raise self._connect_error
        self._connected = True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    async def is_user_authorized(self) -> bool:
        if self._authorized_error is not None:
            raise self._authorized_error
        return self._authorized

    async def get_me(self) -> FakeUser | None:
        if self._get_me_error is not None:
            raise self._get_me_error
        return self._me if self._authorized else None

    async def get_entity(self, ref: object) -> object:
        self.get_entity_calls.append(ref)
        if self._get_entity_error is not None:
            raise self._get_entity_error
        if ref in self._entities:
            return self._entities[ref]
        # Telethon raises a plain ``ValueError`` when it cannot resolve a
        # reference offline; mirror that so the resolver's mapping is exercised.
        raise ValueError("Cannot find any entity corresponding to the reference")

    async def iter_dialogs(self, *, limit: int | None = None):
        """Async-generator stand-in for Telethon's ``iter_dialogs``."""
        if self._iter_dialogs_error is not None:
            raise self._iter_dialogs_error
        count = 0
        for dialog in self._dialogs:
            if limit is not None and count >= limit:
                break
            count += 1
            yield dialog

    async def get_messages(
        self,
        entity: object,
        *,
        limit: int | None = None,
        add_offset: int = 0,
        offset_id: int = 0,
        search: str | None = None,
        ids: object | None = None,
    ) -> object:
        """Stand-in for Telethon's ``get_messages``.

        Mirrors the relevant Telethon behaviors used by the manager: ``ids``
        fetches one message by id (returning ``None`` when absent), ``search``
        filters by substring, ``offset_id`` returns messages strictly older
        than that id, and ``add_offset``/``limit`` page a newest-first list.
        """
        self.get_messages_calls.append(
            {
                "entity": entity,
                "limit": limit,
                "add_offset": add_offset,
                "offset_id": offset_id,
                "search": search,
                "ids": ids,
            }
        )
        if self._get_messages_error is not None:
            raise self._get_messages_error
        if ids is not None:
            match = next(
                (m for m in self._messages if getattr(m, "id", None) == ids),
                None,
            )
            return match
        # Newest-first ordering: the fixture list is taken as already sorted
        # newest-first.
        pool = list(self._messages)
        if search is not None:
            needle = search.lower()
            pool = [
                m
                for m in pool
                if needle in str(getattr(m, "message", "") or "").lower()
            ]
        if offset_id:
            pool = [
                m for m in pool if (getattr(m, "id", 0) or 0) < offset_id
            ]
        if add_offset:
            pool = pool[add_offset:]
        if limit is not None:
            pool = pool[:limit]
        return pool

    async def send_read_acknowledge(
        self, entity: object, *, max_id: int | None = None
    ) -> bool:
        """Stand-in for Telethon's ``send_read_acknowledge``."""
        self.read_calls.append({"entity": entity, "max_id": max_id})
        if self._read_error is not None:
            raise self._read_error
        return True

    async def send_message(
        self,
        entity: object,
        message: str,
        *,
        parse_mode: str | None = None,
        silent: bool = False,
        reply_to: int | None = None,
    ) -> object:
        """Stand-in for Telethon's ``send_message``.

        Records the call arguments for assertions and returns a *fresh*
        ``Message`` per call, mirroring how the real client resolves each send
        to a distinct newly created message. The scripted ``_sent_message``
        supplies the message id/body/out flag; ``reply_to`` is threaded onto
        the per-call copy so a reply's ``reply_to_message_id`` serializes
        correctly without leaking the marker into a later non-reply send.
        """
        self.send_message_calls.append(
            {
                "entity": entity,
                "message": message,
                "parse_mode": parse_mode,
                "silent": silent,
                "reply_to": reply_to,
            }
        )
        if self._send_message_error is not None:
            raise self._send_message_error
        template = self._sent_message
        # Build a fresh result per call from the scripted template so repeated
        # sends in one test never cross-contaminate (especially ``reply_to``).
        existing_reply = getattr(template, "reply_to", None)
        existing_reply_id = getattr(existing_reply, "reply_to_msg_id", None)
        return FakeSentMessage(
            message_id=getattr(template, "id", 1001),
            message=getattr(template, "message", "hello"),
            out=getattr(template, "out", True),
            reply_to_msg_id=(
                reply_to if reply_to is not None else existing_reply_id
            ),
        )

    async def delete_messages(
        self,
        entity: object,
        message_ids: list[int],
        *,
        revoke: bool = True,
    ) -> object:
        """Stand-in for Telethon's ``delete_messages``.

        The real client returns a list of ``messages.AffectedMessages``; the
        manager only checks truthiness, so a non-empty list is enough.
        """
        self.delete_messages_calls.append(
            {"entity": entity, "message_ids": message_ids, "revoke": revoke}
        )
        if self._delete_messages_error is not None:
            raise self._delete_messages_error
        return [object()]

    async def send_file(
        self,
        entity: object,
        file: object,
        *,
        caption: str | None = None,
        parse_mode: str | None = None,
        silent: bool = False,
    ) -> object:
        """Stand-in for Telethon's ``send_file``.

        Records the call for assertions and resolves to a fresh ``Message``
        from the scripted ``_sent_message`` template, mirroring how the real
        client resolves a media send to a newly created message.
        """
        self.send_file_calls.append(
            {
                "entity": entity,
                "file": file,
                "caption": caption,
                "parse_mode": parse_mode,
                "silent": silent,
            }
        )
        if self._send_file_error is not None:
            raise self._send_file_error
        template = self._sent_message
        return FakeSentMessage(
            message_id=getattr(template, "id", 1001),
            message=getattr(template, "message", caption),
            out=getattr(template, "out", True),
        )

    async def download_media(self, message: object, file: object) -> object:
        """Stand-in for Telethon's ``download_media``.

        Mirrors the relevant real behavior: ``file`` may be a directory (the
        client picks a name) or a full path; the written path is returned, and
        ``None`` is returned when the message has no downloadable media. The
        double actually writes ``_downloaded_bytes`` so the manager's
        file-metadata read operates on a real file.
        """
        self.download_media_calls.append({"message": message, "file": file})
        if self._download_media_error is not None:
            raise self._download_media_error
        if self._download_media_returns_none:
            return None
        path = str(file)
        if os.path.isdir(path):
            # Telethon picks a name when handed a directory; the double uses a
            # fixed one so tests can assert on it deterministically.
            path = os.path.join(path, "downloaded.bin")
        with open(path, "wb") as handle:
            handle.write(self._downloaded_bytes)
        return path

    async def __call__(self, request: object) -> object:
        """Stand-in for invoking a raw Telethon request.

        The manager invokes several kinds of raw request through the callable
        client: the contacts-list (``contacts.GetContacts``) request, the
        contacts-search (``contacts.Search``) request, the common-chats
        request, the reaction request, contact add/delete requests, and
        block/unblock requests. The test sentinels are plain dicts; this
        dispatches on a marker key so each path can be scripted independently
        while staying fully offline. Telethon's high-level client has no
        ``get_contacts`` helper, so there is deliberately no such method here:
        the contacts list and search go strictly through raw requests, exactly
        as the real adapter does.
        """
        self.request_calls.append(request)
        if isinstance(request, dict) and request.get("kind") == "get_contacts":
            if self._get_contacts_error is not None:
                raise self._get_contacts_error
            # The real ``contacts.GetContacts`` resolves to a
            # ``contacts.Contacts`` carrying ``.users``.
            return FakeContacts(list(self._contacts))
        if isinstance(request, dict) and request.get("kind") == "search_contacts":
            if self._get_contacts_error is not None:
                raise self._get_contacts_error
            # The real ``contacts.Search`` resolves to a ``contacts.Found``
            # carrying ``.users``.
            return FakeContactsFound(list(self._search_users))
        if isinstance(request, dict) and request.get("kind") == "reaction":
            if self._reaction_error is not None:
                raise self._reaction_error
            # The real ``SendReaction`` resolves to an ``Updates`` object; the
            # manager ignores the value, so any truthy object suffices.
            return object()
        if isinstance(request, dict) and request.get("kind") == "contact":
            if self._contact_mutation_error is not None:
                raise self._contact_mutation_error
            # The real ``AddContact``/``DeleteContacts`` resolve to ``Updates``;
            # the manager ignores the value, so any truthy object suffices.
            return object()
        if isinstance(request, dict) and request.get("kind") == "block":
            if self._block_error is not None:
                raise self._block_error
            # The real ``Block``/``Unblock`` resolve to a bare ``True``.
            return True
        if self._common_chats_error is not None:
            raise self._common_chats_error
        return FakeCommonChats(list(self._common_chats))


@pytest.fixture()
def valid_settings():
    """Settings built from a syntactically valid fake credential pair."""
    return load_settings(env=dict(VALID_ENV))


@pytest.fixture()
def client() -> TestClient:
    """A FastAPI TestClient bound to a freshly built application."""
    return TestClient(create_app())

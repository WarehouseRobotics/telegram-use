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


class FakeReactionEmoji:
    """A minimal stand-in for Telethon's ``ReactionEmoji``."""

    def __init__(self, emoticon: str | None) -> None:
        self.emoticon = emoticon


class FakeReactionCustomEmoji:
    """A minimal stand-in for Telethon's ``ReactionCustomEmoji``."""

    def __init__(self, document_id: int | object) -> None:
        self.document_id = document_id


class FakeReactionCount:
    """A minimal stand-in for Telethon's ``ReactionCount``."""

    def __init__(self, reaction: object, count: int | object) -> None:
        self.reaction = reaction
        self.count = count


class FakeMessageReactions:
    """A minimal stand-in for Telethon's ``MessageReactions``."""

    def __init__(
        self,
        results: list[object] | None = None,
        *,
        recent_reactions: list[object] | None = None,
        top_reactors: list[object] | None = None,
    ) -> None:
        self.results = results or []
        self.recent_reactions = recent_reactions
        self.top_reactors = top_reactors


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
        reactions: object | None = None,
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
        self.reactions = reactions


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


class FakeParticipant:
    """A stand-in for a Telethon channel/chat participant object.

    The manager's ``participant_to_dict`` derives a member's role structurally
    from the participant object's class name (``creator``/``admin``/
    ``banned``/...). Real ``get_participants`` yields ``User`` objects that
    carry the underlying participant on ``.participant``; :class:`FakeMember`
    mirrors that, wrapping one of these. The class name is chosen so the
    structural ``role`` check fires the same way it does against Telethon's
    real ``ChannelParticipant*`` types.
    """

    def __init__(
        self, *, kind: str = "member", view_messages: bool = True
    ) -> None:
        # ``kind`` picks the simulated Telethon class name; the instance's
        # ``__class__.__name__`` is rewritten so ``participant_role`` classifies
        # it without importing Telethon's participant types.
        names = {
            "creator": "ChannelParticipantCreator",
            "admin": "ChannelParticipantAdmin",
            "banned": "ChannelParticipantBanned",
            "member": "ChannelParticipant",
        }
        self.__class__ = type(names.get(kind, "ChannelParticipant"), (object,), {})
        if kind == "banned":
            # A banned participant carries ``banned_rights``; ``view_messages``
            # distinguishes a full ban from a restriction.
            self.banned_rights = type(
                "FakeBannedRights", (), {"view_messages": view_messages}
            )()


class FakeMember:
    """A stand-in for a ``User`` yielded by Telethon's ``get_participants``.

    Telethon's high-level ``get_participants`` returns ``User`` objects, each
    with the underlying ``ChannelParticipant`` attached on ``.participant``.
    This double carries the user identity fields ``user_to_dict`` reads plus a
    ``.participant`` so ``participant_to_dict`` can derive the role.
    """

    def __init__(
        self,
        *,
        user_id: int = 1,
        username: str | None = "member",
        first_name: str | None = "Member",
        role: str = "member",
    ) -> None:
        self.id = user_id
        self.username = username
        self.first_name = first_name
        self.last_name = None
        self.bot = False
        self.premium = False
        self.phone = None
        self.contact = False
        self.participant = FakeParticipant(kind=role)


class FakeForumTopic:
    """A minimal stand-in for a Telethon ``ForumTopic`` object.

    ``topic_to_dict`` reads the id, title, and the ``closed``/``hidden`` flags.
    """

    def __init__(
        self,
        *,
        topic_id: int = 1,
        title: str | None = "General",
        closed: bool = False,
        hidden: bool = False,
    ) -> None:
        self.id = topic_id
        self.title = title
        self.closed = closed
        self.hidden = hidden
        self.icon_color = None
        self.top_message = None


class FakeForumTopics:
    """A stand-in for a Telethon ``messages.ForumTopics`` response.

    The real ``messages.GetForumTopics`` request resolves to an object carrying
    the topics on ``.topics``; the manager reads that attribute.
    """

    def __init__(self, topics: list[object]) -> None:
        self.topics = topics


class FakeExportedInvite:
    """A stand-in for a Telethon ``ChatInviteExported`` object.

    ``invite_link_to_dict`` reads the ``.link`` string plus the
    ``revoked``/``usage_limit``/``title`` fields.
    """

    def __init__(
        self,
        *,
        link: str = "https://t.me/+fakehash",
        revoked: bool = False,
        usage_limit: int | None = None,
        title: str | None = None,
        permanent: bool = True,
    ) -> None:
        self.link = link
        self.revoked = revoked
        self.usage_limit = usage_limit
        self.usage = None
        self.expire_date = None
        self.title = title
        self.permanent = permanent


class FakeExportedInvites:
    """A stand-in for a Telethon ``messages.ExportedChatInvites`` response.

    The real ``messages.GetExportedChatInvites`` request resolves to an object
    carrying the invites on ``.invites``; the manager reads that attribute.
    """

    def __init__(self, invites: list[object]) -> None:
        self.invites = invites


class FakeCreatedChats:
    """A stand-in for the ``Updates`` returned by create-chat/channel requests.

    The real ``CreateChat``/``CreateChannel`` requests resolve to an ``Updates``
    object carrying the new peer on ``.chats``; the manager reads that
    attribute. ``join``-by-invite responses are also ``Updates`` with a
    ``.chats`` list, so this double serves both.
    """

    def __init__(self, chats: list[object]) -> None:
        self.chats = chats


class FakeUpdateMessageID:
    """A stand-in for a Telethon ``UpdateMessageID``.

    Telegram echoes the id of a freshly created message (including the
    service message that opens a forum topic) inside ``Updates.updates`` as
    an ``UpdateMessageID`` carrying ``id`` and the ``random_id`` from the
    originating request.
    """

    def __init__(self, *, id: int, random_id: int) -> None:
        self.id = id
        self.random_id = random_id


class FakeCreatedTopic:
    """A stand-in for the ``Updates`` returned by ``CreateForumTopic``.

    The real request resolves to an ``Updates`` object with no top-level id;
    the new topic's id surfaces inside the ``.updates`` list as an
    ``UpdateMessageID``. The manager matches that update by ``random_id``.
    """

    def __init__(self, updates: list[object]) -> None:
        self.updates = updates


class FakeTextWithEntities:
    """A stand-in for a Telethon ``TextWithEntities``.

    Newer Telethon versions model a ``DialogFilter.title`` as a styled-text
    object carrying the string on ``.text``; ``folder_to_dict`` reads that
    attribute and tolerates a bare string too.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.entities: list[object] = []


class FakeDialogFilter:
    """A minimal stand-in for a Telethon ``DialogFilter`` (a real folder).

    ``folder_to_dict`` reads the id, the title (a ``TextWithEntities`` or a
    bare string), the ``emoticon``, and the include/exclude/pinned peer lists.
    The class name is exactly ``DialogFilter`` so the serializer's structural
    ``DialogFilterDefault`` check does not misfire against it.
    """

    def __init__(
        self,
        *,
        folder_id: int = 2,
        title: str | None = "Work",
        emoticon: str | None = None,
        include_peers: list[object] | None = None,
        exclude_peers: list[object] | None = None,
        pinned_peers: list[object] | None = None,
        contacts: bool = False,
        non_contacts: bool = False,
        groups: bool = False,
        broadcasts: bool = False,
        bots: bool = False,
        exclude_muted: bool = False,
        exclude_read: bool = False,
        exclude_archived: bool = False,
    ) -> None:
        self.id = folder_id
        # Mirror newer Telethon: the title is a styled-text object.
        self.title = (
            FakeTextWithEntities(title) if title is not None else None
        )
        self.emoticon = emoticon
        self.include_peers = include_peers or []
        self.exclude_peers = exclude_peers or []
        self.pinned_peers = pinned_peers or []
        self.contacts = contacts
        self.non_contacts = non_contacts
        self.groups = groups
        self.broadcasts = broadcasts
        self.bots = bots
        self.exclude_muted = exclude_muted
        self.exclude_read = exclude_read
        self.exclude_archived = exclude_archived


class DialogFilterDefault:
    """A stand-in for a Telethon ``DialogFilterDefault``.

    The implicit, un-editable "All chats" folder. It carries no id or title;
    ``folder_to_dict`` and the manager detect it structurally by class name,
    so this class is named exactly ``DialogFilterDefault`` (matching the real
    Telethon type) for the ``type(...).__name__`` check to fire.
    """

    def __init__(self) -> None:  # noqa: D401 - simple marker object
        pass


# Descriptive alias used by tests so call sites read clearly while the class
# name stays exactly ``DialogFilterDefault`` for the structural check above.
FakeDialogFilterDefault = DialogFilterDefault


class FakeDialogFilters:
    """A stand-in for a Telethon ``messages.DialogFilters`` response.

    The real ``messages.GetDialogFilters`` request resolves to an object
    carrying the folders on ``.filters``; the manager reads that attribute and
    tolerates a bare list too.
    """

    def __init__(self, filters: list[object]) -> None:
        self.filters = filters


class FakePeer:
    """A stand-in for a Telethon ``PeerUser``/``PeerChat``/``PeerChannel``.

    ``GetAllDrafts`` pairs each draft with a ``Peer``; the manager's
    ``_peer_id`` reads whichever id attribute is set. This double carries one
    of ``user_id``/``chat_id``/``channel_id`` depending on ``kind``.
    """

    def __init__(self, *, peer_id: int, kind: str = "user") -> None:
        attr = {
            "user": "user_id",
            "chat": "chat_id",
            "channel": "channel_id",
        }.get(kind, "user_id")
        setattr(self, attr, peer_id)


class FakeDraftMessage:
    """A minimal stand-in for a Telethon ``DraftMessage``.

    ``draft_to_dict`` reads the ``message`` body, the ``date``, and the
    nested ``reply_to.reply_to_msg_id``.
    """

    def __init__(
        self,
        *,
        message: str | None = "draft body",
        reply_to_msg_id: int | None = None,
    ) -> None:
        self.message = message
        self.date = None
        if reply_to_msg_id is not None:
            self.reply_to = type(
                "FakeReplyTo", (), {"reply_to_msg_id": reply_to_msg_id}
            )()
        else:
            self.reply_to = None


class FakeUpdateDraftMessage:
    """A stand-in for a Telethon ``UpdateDraftMessage``.

    ``messages.GetAllDrafts`` resolves to an ``Updates`` whose ``.updates``
    list carries ``UpdateDraftMessage`` items, each pairing a ``peer`` with a
    ``draft``; the manager reads those two attributes.
    """

    def __init__(self, peer: object, draft: object) -> None:
        self.peer = peer
        self.draft = draft


class FakeAllDrafts:
    """A stand-in for the ``Updates`` returned by ``messages.GetAllDrafts``.

    The real request resolves to an ``Updates`` object carrying the per-chat
    draft updates on ``.updates``; the manager reads that attribute and
    tolerates a bare list too.
    """

    def __init__(self, updates: list[object]) -> None:
        self.updates = updates


class FakeGlobalPrivacySettings:
    """A stand-in for a Telethon ``GlobalPrivacySettings`` object.

    The manager's ``get_privacy`` reads the account-wide privacy flags off
    this object; only the flags it consults are modeled here.
    """

    def __init__(
        self,
        *,
        archive_and_mute_new_noncontact_peers: bool = False,
        keep_archived_unmuted: bool = False,
        keep_archived_folders: bool = False,
    ) -> None:
        self.archive_and_mute_new_noncontact_peers = (
            archive_and_mute_new_noncontact_peers
        )
        self.keep_archived_unmuted = keep_archived_unmuted
        self.keep_archived_folders = keep_archived_folders


class FakeUserFull:
    """A stand-in for a Telethon ``UserFull`` (the full-user record).

    The real ``users.GetFullUser`` request resolves to a ``users.UserFull``
    object carrying the full record on ``.full_user``; that record's ``.about``
    holds the account's bio. The bio is NOT present on the plain ``User`` that
    ``get_me`` returns, so the profile surface must fetch this record to read
    it back. :class:`FakeUserFullResponse` wraps this on ``.full_user``.
    """

    def __init__(self, *, about: str | None = None) -> None:
        self.about = about


class FakeUserFullResponse:
    """A stand-in for a Telethon ``users.UserFull`` response wrapper.

    The real ``users.GetFullUser`` request resolves to this wrapper, which
    carries the full-user record on ``.full_user``; the manager reads that
    attribute (and tolerates a bare object exposing ``.about`` directly).
    """

    def __init__(self, full_user: object) -> None:
        self.full_user = full_user


class FakeProfilePhoto:
    """A stand-in for a Telethon ``Photo`` from ``get_profile_photos``.

    The manager only needs an opaque object to hand to the delete-photos
    request; the real ``Photo`` carries an ``id``/``access_hash`` that the
    manager never reads.
    """

    def __init__(self, *, photo_id: int = 1) -> None:
        self.id = photo_id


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
        participants: list[object] | None = None,
        get_participants_error: BaseException | None = None,
        topics: list[object] | None = None,
        invite_links: list[object] | None = None,
        created_chats: list[object] | None = None,
        created_topic_id: int | None = 4242,
        admin_error: BaseException | None = None,
        dialog_filters: list[object] | None = None,
        drafts: list[object] | None = None,
        privacy_settings: object | None = None,
        profile_photos: list[object] | None = None,
        full_user_about: str | None = None,
        profile_error: BaseException | None = None,
        upload_file_error: BaseException | None = None,
        get_input_entity_error: BaseException | None = None,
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
        # Group/channel administration fixtures. ``participants`` is what the
        # high-level ``get_participants`` helper yields; ``topics``,
        # ``invite_links``, and ``created_chats`` are what the matching raw
        # requests resolve to. ``admin_error`` is raised from every raw admin
        # request so a single kwarg can script a permission/flood failure for
        # any admin write.
        self._participants = participants or []
        self._get_participants_error = get_participants_error
        self._topics = topics or []
        self._invite_links = invite_links or []
        self._created_chats = created_chats or []
        # The topic id the fake ``CreateForumTopic`` result reports back via a
        # matching ``UpdateMessageID``; ``None`` scripts the no-match path.
        self._created_topic_id = created_topic_id
        self._admin_error = admin_error
        # Profile/folders/drafts fixtures. ``dialog_filters`` is what the raw
        # ``messages.GetDialogFilters`` request resolves to; ``drafts`` is the
        # ``UpdateDraftMessage`` list the raw ``messages.GetAllDrafts`` request
        # resolves to; ``privacy_settings`` is the
        # ``account.GetGlobalPrivacySettings`` result; ``profile_photos`` is
        # what the high-level ``get_profile_photos`` helper yields.
        # ``profile_error`` is raised from every raw profile/folder/draft
        # request so a single kwarg can script a permission/flood failure for
        # any such write or read.
        self._dialog_filters = dialog_filters or []
        self._drafts = drafts or []
        self._privacy_settings = (
            privacy_settings
            if privacy_settings is not None
            else FakeGlobalPrivacySettings()
        )
        self._profile_photos = profile_photos or []
        # The account's own ``about``/bio text the fake ``users.GetFullUser``
        # request resolves to. The bio lives only on the full-user record, not
        # on the ``get_me`` ``User``; ``None`` models an account with no bio.
        self._full_user_about = full_user_about
        self._profile_error = profile_error
        self._upload_file_error = upload_file_error
        self._get_input_entity_error = get_input_entity_error
        # Call counters / argument captures for assertions.
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.get_entity_calls: list[object] = []
        self.get_input_entity_calls: list[object] = []
        self.get_messages_calls: list[dict[str, object]] = []
        self.read_calls: list[dict[str, object]] = []
        self.request_calls: list[object] = []
        self.send_message_calls: list[dict[str, object]] = []
        self.delete_messages_calls: list[dict[str, object]] = []
        self.send_file_calls: list[dict[str, object]] = []
        self.download_media_calls: list[dict[str, object]] = []
        self.upload_file_calls: list[object] = []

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

    async def get_input_entity(self, ref: object) -> object:
        """Stand-in for Telethon's ``get_input_entity`` helper.

        Folder membership is expressed as input peers; the manager resolves
        each reference through this helper. The double resolves against the
        same injected ``entities`` map as ``get_entity`` and mirrors
        Telethon's plain ``ValueError`` for an unknown reference.
        """
        self.get_input_entity_calls.append(ref)
        if self._get_input_entity_error is not None:
            raise self._get_input_entity_error
        if ref in self._entities:
            return self._entities[ref]
        raise ValueError("Cannot find any entity corresponding to the reference")

    async def get_profile_photos(self, entity: object) -> list[object]:
        """Stand-in for Telethon's high-level ``get_profile_photos`` helper.

        This helper genuinely exists on ``telethon.TelegramClient`` (verified
        by introspection). The manager calls it with ``"me"`` to find the
        account's current profile photo before deleting it; the double yields
        the scripted ``profile_photos`` list.
        """
        if self._profile_error is not None:
            raise self._profile_error
        return list(self._profile_photos)

    async def upload_file(self, file: object) -> object:
        """Stand-in for Telethon's high-level ``upload_file`` helper.

        This helper genuinely exists on ``telethon.TelegramClient`` (verified
        by introspection). The profile-photo path uploads the local file with
        it before applying the photo. The double records the call and returns
        an opaque handle the manager passes straight to the upload-photo
        request.
        """
        self.upload_file_calls.append(file)
        if self._upload_file_error is not None:
            raise self._upload_file_error
        return type("FakeInputFile", (), {"name": str(file)})()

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

    async def get_participants(
        self,
        entity: object,
        *,
        limit: int | None = None,
        search: str = "",
        filter: object | None = None,
        aggressive: bool = False,
    ) -> list[object]:
        """Stand-in for Telethon's high-level ``get_participants`` helper.

        This helper genuinely exists on ``telethon.TelegramClient`` (verified
        by introspection), so the manager calls it directly rather than going
        through a raw request. The double yields the scripted member list,
        applying the optional name ``search`` filter and the ``limit`` the same
        way the real helper does.
        """
        if self._get_participants_error is not None:
            raise self._get_participants_error
        pool = list(self._participants)
        if search:
            needle = search.lower()
            pool = [
                p
                for p in pool
                if needle in str(getattr(p, "first_name", "") or "").lower()
                or needle in str(getattr(p, "username", "") or "").lower()
            ]
        if limit is not None:
            pool = pool[:limit]
        return pool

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
        if isinstance(request, dict) and request.get("kind") == "profile":
            # All profile/folders/drafts raw requests are dispatched here.
            # ``op`` selects which kind of result the real Telethon request
            # would resolve to. ``_profile_error`` scripts a single failure
            # point for any profile/folder/draft read or write so
            # permission/flood cases can be exercised offline.
            if self._profile_error is not None:
                raise self._profile_error
            op = request.get("op")
            if op == "get_dialog_filters":
                # ``GetDialogFilters`` resolves to ``messages.DialogFilters``.
                return FakeDialogFilters(list(self._dialog_filters))
            if op == "get_all_drafts":
                # ``GetAllDrafts`` resolves to an ``Updates`` carrying the
                # per-chat draft updates on ``.updates``.
                return FakeAllDrafts(list(self._drafts))
            if op == "get_global_privacy":
                # ``GetGlobalPrivacySettings`` resolves to a
                # ``GlobalPrivacySettings`` object.
                return self._privacy_settings
            if op == "get_full_user":
                # ``users.GetFullUser`` resolves to a ``users.UserFull``
                # wrapper carrying the full record (with the ``about``/bio) on
                # ``.full_user``.
                return FakeUserFullResponse(
                    FakeUserFull(about=self._full_user_about)
                )
            # Every other profile/folder/draft op (update_profile,
            # update_username, upload_profile_photo, delete_photos,
            # update_dialog_filter, reorder_dialog_filters, save_draft)
            # resolves to an ``Updates``/bare value the manager ignores; a
            # truthy object suffices.
            return object()
        if isinstance(request, dict) and request.get("kind") == "admin":
            # All group/channel administration raw requests are dispatched
            # here. ``op`` selects which kind of result the real Telethon
            # request would resolve to. ``_admin_error`` scripts a single
            # failure point for any admin write so permission/flood cases can
            # be exercised offline.
            if self._admin_error is not None:
                raise self._admin_error
            op = request.get("op")
            if op in ("create_channel", "create_chat", "join", "import_invite"):
                # ``CreateChat``/``CreateChannel``/``ImportChatInvite`` resolve
                # to an ``Updates`` carrying the new/joined peer on ``.chats``.
                return FakeCreatedChats(list(self._created_chats))
            if op == "get_topics":
                # ``GetForumTopics`` resolves to ``messages.ForumTopics``.
                return FakeForumTopics(list(self._topics))
            if op == "get_invites":
                # ``GetExportedChatInvites`` resolves to
                # ``messages.ExportedChatInvites``.
                return FakeExportedInvites(list(self._invite_links))
            if op == "export_invite":
                # ``ExportChatInvite`` resolves to a ``ChatInviteExported``;
                # the scripted single link (if any) is returned.
                return (
                    self._invite_links[0]
                    if self._invite_links
                    else FakeExportedInvite()
                )
            if op == "create_topic":
                # ``CreateForumTopic`` resolves to an ``Updates`` whose
                # ``.updates`` list carries an ``UpdateMessageID`` echoing the
                # request's ``random_id``; the manager matches on it to learn
                # the new topic's id. ``_created_topic_id`` lets a test script
                # the id (or ``None`` to exercise the no-match path).
                if self._created_topic_id is None:
                    return FakeCreatedTopic([])
                return FakeCreatedTopic(
                    [
                        FakeUpdateMessageID(
                            id=self._created_topic_id,
                            random_id=request.get("random_id"),
                        )
                    ]
                )
            # Every other admin op (leave, invite, edit_admin, edit_chat_admin,
            # edit_banned, default_permissions, slow_mode, delete_chat_user,
            # add_chat_user) resolves to an ``Updates``/bare value the manager
            # ignores; a truthy object suffices.
            return object()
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

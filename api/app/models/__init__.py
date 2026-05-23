"""Typed response and request models for the Telegram Client API.

These Pydantic models define the v1 response contract and drive the OpenAPI
schema at ``/openapi.json`` and ``/docs``. The package re-exports every public
model and helper so existing ``from app.models import ...`` imports remain
stable while the implementations live in focused submodules.
"""

from __future__ import annotations

from .accounts import AccountSummary, AccountUser, ConnectionState
from .chats import (
    ChatSummary,
    MessageDeletion,
    MessageLink,
    MessageSummary,
    ReactionResult,
    ReadReceipt,
    SendMessageRequest,
    SentMessage,
    SetReactionRequest,
)
from .common import (
    ErrorDetail,
    ErrorEnvelope,
    PaginationMeta,
    SuccessEnvelope,
    paginated,
    success,
)
from .contacts import AddContactRequest, ContactMutation, DirectChat, UserSummary
from .drafts import Draft, DraftChange, SaveDraftRequest
from .folders import (
    CreateFolderRequest,
    Folder,
    FolderChange,
    ReorderFoldersRequest,
    UpdateFolderRequest,
)
from .groups import (
    AdminChange,
    AdminRights,
    BanChange,
    BanUserRequest,
    ChatCreated,
    ChatMember,
    ChatPermissions,
    CreateChatRequest,
    CreateInviteLinkRequest,
    CreateTopicRequest,
    ForumTopic,
    InviteLink,
    InviteLinkCreated,
    InviteMembersRequest,
    InviteResult,
    MembershipChange,
    PermissionsChange,
    SetAdminRequest,
    SetPermissionsRequest,
    SlowModeChange,
    SlowModeRequest,
    TopicCreated,
)
from .media import (
    DownloadedMedia,
    MediaSummary,
    MediaUploadRef,
    MediaUploadRequest,
    SendMediaRequest,
    SentMedia,
)
from .profile import (
    AccountProfile,
    PrivacySettings,
    ProfileUpdate,
    SetProfilePhotoRequest,
    SetUsernameRequest,
    UpdateProfileRequest,
)
from .system import HealthData

__all__ = [
    "AccountProfile",
    "AccountSummary",
    "AccountUser",
    "AddContactRequest",
    "AdminChange",
    "AdminRights",
    "BanChange",
    "BanUserRequest",
    "ChatCreated",
    "ChatMember",
    "ChatPermissions",
    "ChatSummary",
    "ConnectionState",
    "ContactMutation",
    "CreateChatRequest",
    "CreateFolderRequest",
    "CreateInviteLinkRequest",
    "CreateTopicRequest",
    "DirectChat",
    "DownloadedMedia",
    "Draft",
    "DraftChange",
    "ErrorDetail",
    "ErrorEnvelope",
    "Folder",
    "FolderChange",
    "ForumTopic",
    "HealthData",
    "InviteLink",
    "InviteLinkCreated",
    "InviteMembersRequest",
    "InviteResult",
    "MediaSummary",
    "MediaUploadRef",
    "MediaUploadRequest",
    "MembershipChange",
    "MessageDeletion",
    "MessageLink",
    "MessageSummary",
    "PaginationMeta",
    "PermissionsChange",
    "PrivacySettings",
    "ProfileUpdate",
    "ReactionResult",
    "ReadReceipt",
    "ReorderFoldersRequest",
    "SaveDraftRequest",
    "SendMediaRequest",
    "SendMessageRequest",
    "SentMedia",
    "SentMessage",
    "SetAdminRequest",
    "SetPermissionsRequest",
    "SetProfilePhotoRequest",
    "SetReactionRequest",
    "SetUsernameRequest",
    "SlowModeChange",
    "SlowModeRequest",
    "SuccessEnvelope",
    "TopicCreated",
    "UpdateFolderRequest",
    "UpdateProfileRequest",
    "UserSummary",
    "paginated",
    "success",
]

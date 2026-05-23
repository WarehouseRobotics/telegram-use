"""Telegram dialog-folder models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CreateFolderRequest(BaseModel):
    """Body for creating a new Telegram dialog folder.

    ``title`` is the agent-supplied folder name, sanitized before it crosses
    into the Telegram action. ``include`` and ``exclude`` are optional lists of
    chat references that seed the folder's inclusion/exclusion sets. The
    optional structural flags mirror Telegram's dialog-filter flags. The
    request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        ...,
        min_length=1,
        max_length=12,
        description="Title for the new folder. 1-12 characters.",
    )
    include: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Chat references to include in the folder.",
    )
    exclude: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Chat references to exclude from the folder.",
    )
    contacts: bool = Field(
        default=False, description="Include all chats with contacts."
    )
    non_contacts: bool = Field(
        default=False, description="Include all chats with non-contacts."
    )
    groups: bool = Field(default=False, description="Include all group chats.")
    broadcasts: bool = Field(
        default=False, description="Include all broadcast channels."
    )
    bots: bool = Field(default=False, description="Include all bot chats.")
    exclude_muted: bool = Field(
        default=False, description="Exclude muted chats from the folder."
    )
    exclude_read: bool = Field(
        default=False, description="Exclude fully-read chats from the folder."
    )
    exclude_archived: bool = Field(
        default=False, description="Exclude archived chats from the folder."
    )


class UpdateFolderRequest(BaseModel):
    """Body for updating an existing Telegram dialog folder.

    Every field is optional; only the fields that are present are changed. A
    folder's full inclusion/exclusion set is replaced when ``include`` /
    ``exclude`` is provided. The request is rejected for any unknown field and
    for a body that sets no field at all.
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=12,
        description="New folder title; omit to leave it unchanged.",
    )
    include: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "Replacement set of included chat references; omit to leave the "
            "current set unchanged."
        ),
    )
    exclude: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "Replacement set of excluded chat references; omit to leave the "
            "current set unchanged."
        ),
    )


class ReorderFoldersRequest(BaseModel):
    """Body for reordering the account's dialog folders.

    ``order`` is the complete list of folder ids in their new display order.
    The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    order: list[int] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Folder ids in their new display order.",
    )


class Folder(BaseModel):
    """A normalized Telegram dialog folder.

    Mirrors the dict produced by :func:`app.normalize.folder_to_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth. The implicit "All chats" folder is reported with
    ``id`` 0 and ``is_default`` true.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable folder id.")
    title: str | None = Field(
        default=None,
        description="Folder title, sanitized; null for the default folder.",
    )
    is_default: bool = Field(
        default=False,
        description="True for the implicit, un-editable 'All chats' folder.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class FolderChange(BaseModel):
    """Result of creating, updating, reordering, or deleting a folder.

    Names the action and carries the affected folder id(s) so a CLI/skill can
    confirm the change.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'folder_created', 'folder_updated', "
            "'folders_reordered', or 'folder_deleted'."
        ),
    )
    folder_id: int | None = Field(
        default=None,
        description="Stable id of the affected folder, when a single one.",
    )
    folder: Folder | None = Field(
        default=None,
        description="Normalized metadata for the affected folder, when available.",
    )
    order: list[int] | None = Field(
        default=None,
        description="The folder id order now in effect, for a reorder action.",
    )

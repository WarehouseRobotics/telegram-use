"""Contact and direct-chat models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class UserSummary(BaseModel):
    """A normalized Telegram user.

    Mirrors the dict produced by :func:`app.normalize.user_to_dict`.
    ``extra="allow"`` keeps the model permissive: it is a documentation aid for
    the OpenAPI schema rather than a strict validator, since the serializer is
    the single source of truth. No phone number is ever included.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable Telegram user id.")
    type: str | None = Field(
        default=None, description="Always 'user' for a user object."
    )
    username: str | None = Field(
        default=None, description="Public username, sanitized; null when unset."
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class AddContactRequest(BaseModel):
    """Body for adding a Telegram contact.

    ``user_ref`` identifies the user to add — a numeric id, an ``@username``, a
    ``t.me`` link, or a phone number. ``first_name`` is required because
    Telegram's add-contact API stores the contact under a name the account
    chooses; ``last_name`` is optional. Both names are agent-supplied and are
    sanitized before they cross into the Telegram action. The request is
    rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    user_ref: str = Field(
        ...,
        min_length=1,
        description=(
            "Reference to the user to add as a contact: a numeric id, an "
            "@username, a t.me link, or a phone number."
        ),
    )
    first_name: str = Field(
        ...,
        min_length=1,
        max_length=256,
        description="First name to store the contact under. 1-256 characters.",
    )
    last_name: str | None = Field(
        default=None,
        max_length=256,
        description="Optional last name to store the contact under.",
    )


class ContactMutation(BaseModel):
    """Result of an add/delete/block/unblock contact action.

    Names the action and returns the resolved, stable user id so a CLI/skill
    can confirm the externally visible effect. The optional ``user`` carries a
    normalized copy of the affected user when Telegram returned one.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'contact_added', 'contact_deleted', "
            "'user_blocked', or 'user_unblocked'."
        ),
    )
    user_id: int | None = Field(
        default=None, description="Stable id of the affected Telegram user."
    )
    user: UserSummary | None = Field(
        default=None,
        description="Normalized copy of the affected user, when available.",
    )


class DirectChat(BaseModel):
    """Metadata for the one-to-one direct chat with a contact.

    The direct chat between the account and a user is the user peer itself, so
    this carries the resolved user id alongside the normalized peer object.
    """

    model_config = ConfigDict(extra="allow")

    user_id: int | None = Field(
        default=None, description="Stable id of the user the chat is with."
    )
    chat: UserSummary | None = Field(
        default=None,
        description="Normalized user peer for the direct chat.",
    )
    is_contact: bool = Field(
        default=False,
        description="True when the user is in the account's contact list.",
    )

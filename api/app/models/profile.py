"""Account profile and privacy models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class UpdateProfileRequest(BaseModel):
    """Body for updating the authenticated account's own profile.

    Every field is optional; only the fields that are present are changed.
    ``first_name``, ``last_name``, and ``bio`` are agent-supplied free text,
    sanitized before they cross into the Telegram action. The request is
    rejected for any unknown field, and for a body that sets no field at all.
    """

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = Field(
        default=None,
        max_length=64,
        description="New first name; omit to leave it unchanged.",
    )
    last_name: str | None = Field(
        default=None,
        max_length=64,
        description="New last name; omit to leave it unchanged.",
    )
    bio: str | None = Field(
        default=None,
        max_length=70,
        description=(
            "New bio/about text, up to 70 characters; omit to leave it "
            "unchanged."
        ),
    )

    @field_validator("first_name", "last_name", "bio")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        """Reject a field that is present but empty/whitespace-only.

        Sending a present-but-blank field is almost always a mistake; an
        omitted field (``None``) is the way to leave a value unchanged.
        ``first_name``/``last_name`` may be cleared deliberately, so an empty
        string is allowed to pass through and is treated as a clear by the
        manager; only stray whitespace is rejected here.
        """
        if value is None:
            return None
        if value and not value.strip():
            raise ValueError(
                "Field must not be whitespace-only; omit it to leave it "
                "unchanged."
            )
        return value


class SetUsernameRequest(BaseModel):
    """Body for setting or clearing the account's public username.

    ``username`` is the new public username, without a leading ``@``. An empty
    string clears the username. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    username: str = Field(
        ...,
        max_length=32,
        description=(
            "New public username without a leading '@'. Pass an empty string "
            "to remove the current username."
        ),
    )


class SetProfilePhotoRequest(BaseModel):
    """Body for setting the account's profile photo from a local file.

    ``path`` is a path to an image file the API process can read; it is
    resolved and confined inside the container's data directory before any IO,
    exactly like the media-upload surface. The request is rejected for any
    unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        ...,
        min_length=1,
        description=(
            "Path to a local image file to set as the profile photo. "
            "Resolved inside the API data directory; absolute paths outside "
            "it and parent-directory traversal are rejected."
        ),
    )


class AccountProfile(BaseModel):
    """The authenticated account's own profile, with safe fields only.

    Mirrors the dict produced by :func:`app.normalize.me_to_safe_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth. ``bio`` is present only when the profile was
    fetched as a full user. No phone number is ever included.
    """

    model_config = ConfigDict(extra="allow")

    id: int = Field(..., description="Stable Telegram user id.")
    username: str | None = Field(
        default=None, description="Public username, sanitized; null when unset."
    )
    first_name: str | None = Field(
        default=None, description="First name, sanitized; null when unset."
    )
    last_name: str | None = Field(
        default=None, description="Last name, sanitized; null when unset."
    )
    bio: str | None = Field(
        default=None,
        description="Bio/about text, sanitized; null when unset or unknown.",
    )
    is_bot: bool = Field(
        default=False, description="True when the account is a bot account."
    )
    is_premium: bool = Field(
        default=False, description="True when the account has Telegram Premium."
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class ProfileUpdate(BaseModel):
    """Result of updating the account's profile or username.

    Names the action and carries the account's profile after the change so a
    CLI/skill can confirm the externally visible effect.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'profile_updated', 'username_updated', "
            "'profile_photo_updated', or 'profile_photo_deleted'."
        ),
    )
    profile: AccountProfile | None = Field(
        default=None,
        description="The account's profile after the change, when available.",
    )


class PrivacySettings(BaseModel):
    """A read-only summary of the account's global privacy settings.

    A privacy-facing read helper for agents. The fields mirror Telegram's
    ``GlobalPrivacySettings`` flags; they describe account-wide privacy
    behavior and contain no secrets.
    """

    model_config = ConfigDict(extra="allow")

    archive_and_mute_new_noncontact_peers: bool | None = Field(
        default=None,
        description=(
            "True when new chats from non-contacts are auto-archived and "
            "muted."
        ),
    )
    keep_archived_unmuted: bool | None = Field(
        default=None,
        description="True when unmuted chats are kept out of the archive.",
    )
    keep_archived_folders: bool | None = Field(
        default=None,
        description="True when archived folders are kept archived.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks the payload as derived from safe, secret-free data.",
    )

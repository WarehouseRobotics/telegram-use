# API Specification

## General Contract

The API is a FastAPI application served from the Docker container on port `8000`
and exposed on the host at `http://localhost:8108`.

All stable endpoints should:

- Return JSON.
- Use predictable resource-oriented paths.
- Include an optional `account` query parameter where account routing is useful.
- Normalize Telethon objects into JSON-safe dictionaries.
- Sanitize Telegram user-controlled text fields before returning them.
- Return structured errors instead of raw tracebacks.
- When `API_KEY` is configured, require `X-API-Key` on every route, including
  `/health`, `/docs`, and `/openapi.json`.

## Response Envelope

Use a simple, consistent envelope:

```json
{
  "ok": true,
  "account": "default",
  "data": {},
  "meta": {}
}
```

For list endpoints, include pagination metadata under `meta`:

```json
{
  "ok": true,
  "account": "default",
  "data": [],
  "meta": {
    "limit": 50,
    "offset": 0,
    "has_more": false,
    "count": 0
  }
}
```

For errors:

```json
{
  "ok": false,
  "error": {
    "code": "telegram_auth_required",
    "message": "Telegram account is not authenticated.",
    "details": {}
  }
}
```

Error messages must be safe to show to an agent. Do not include secrets,
authorization codes, session strings, raw request headers, or unredacted
Telegram exceptions when they contain sensitive values.

The envelope models and helpers are implemented in `api/app/models/`
(`SuccessEnvelope[T]`, `PaginationMeta`, `ErrorEnvelope`, `ErrorDetail`, and the
`success`/`paginated` builders). The exception handlers in `api/app/main.py`
guarantee that every failure path — `ApiError`, request validation, HTTP
404/405, and unhandled exceptions — yields the error envelope. Unhandled
exceptions are logged server-side and returned as a generic `internal_error`
with no traceback.

## Error Codes

The `error.code` field uses a stable enum (`api/app/errors.py`, `ErrorCode`).
Values are part of the contract and must not change once published:

- `not_found`, `validation_error`, `method_not_allowed`, `bad_request`,
  `api_key_required`
- `config_invalid`, `credentials_missing`
- `telegram_auth_required`, `telegram_unauthorized`, `telegram_flood_wait`,
  `telegram_entity_not_found`, `telegram_permission_denied`, `telegram_error`
- `internal_error`

Raise `app.errors.ApiError` from request handling to return a structured error;
the registered handler maps it to an `ErrorEnvelope` with the right status code.

## Core Endpoints

- `GET /health`: process liveness and safe config summary.
- `GET /accounts`: configured accounts and authentication status.
- `GET /accounts/{account}/me`: authenticated user's own account info.
- `POST /accounts/{account}/connect`: connect or reconnect the Telethon client.
- `POST /accounts/{account}/disconnect`: disconnect the Telethon client.

`/health` returns the standard success envelope and remains safe and available
before credentials are configured. The `data` payload (`HealthData`) carries
only secret-free derived status:

```json
{
  "ok": true,
  "account": "default",
  "data": {
    "status": "ok",
    "credentials_configured": true,
    "session_mode": "file",
    "config_valid": true,
    "config_errors": [],
    "api_version": "0.1.0"
  },
  "meta": {}
}
```

When configuration is invalid (for example a non-numeric `TELEGRAM_APP_ID`),
`/health` still responds `200` with `config_valid: false` and a list of
secret-free `config_errors`; the offending values are never echoed back.

If `API_KEY` is set, `/health` requires `X-API-Key` like every other route.
Direct callers should send:

```sh
curl -s -H "X-API-Key: <api_key>" http://localhost:8108/health
```

## Account Endpoints

The account routes are implemented in `api/app/accounts.py` and delegate all
Telegram connectivity to `TelegramClientManager` (`api/app/telegram.py`). v1
exposes a single `default` account, but every route is keyed by an `account`
path label so multi-account support can be added without breaking callers.

`GET /accounts` returns a secret-free `AccountSummary` per configured account.
It is strictly **side-effect-free**: listing accounts never builds or connects
a client. `connected` reflects a live client only when one already exists;
`authorized` is reported only when the client is already connected, otherwise
`false`. The listing never fails for not-configured or not-authenticated
states — those are reported as flags.

```json
{
  "ok": true,
  "account": "default",
  "data": [
    {
      "account": "default",
      "session_mode": "file",
      "credentials_configured": true,
      "connected": false,
      "authorized": false
    }
  ],
  "meta": { "count": 1 }
}
```

`POST /accounts/{account}/connect` builds the Telethon client on first use and
connects it, reusing an existing connection when already connected (idempotent,
no interactive login). `POST /accounts/{account}/disconnect` disconnects the
client and is also idempotent — disconnecting an account with no active client
succeeds as a no-op. Both return a `ConnectionState` payload:

```json
{
  "ok": true,
  "account": "default",
  "data": {
    "account": "default",
    "connected": true,
    "authorized": false,
    "session_mode": "file"
  },
  "meta": {}
}
```

`GET /accounts/{account}/me` returns the signed-in account's own user as an
`AccountUser` (id, sanitized username/display name, `is_bot`, `is_premium`,
`sanitized: true`). The phone number is never read or returned. It requires an
authenticated session and fails with `telegram_auth_required` (`401`) when the
session is not logged in. An unknown account label yields `not_found` (`404`).

## Chats and Groups

Recommended endpoints:

- `GET /chats`: list dialogs/chats.
- `GET /chats/{chat_ref}`: chat metadata and permissions visible to the user.
- `POST /chats`: create group/channel when supported by Telethon.
- `POST /chats/{chat_ref}/join`: join by username or invite link.
- `POST /chats/{chat_ref}/leave`: leave a chat.
- `GET /chats/{chat_ref}/members`: list members when permitted.
- `POST /chats/{chat_ref}/invite`: invite users.
- `POST /chats/{chat_ref}/admins`: add or update admin rights.
- `DELETE /chats/{chat_ref}/admins/{user_ref}`: remove admin rights.
- `POST /chats/{chat_ref}/bans`: ban or restrict a user.
- `DELETE /chats/{chat_ref}/bans/{user_ref}`: unban or unrestrict a user.
- `PATCH /chats/{chat_ref}/permissions`: default permissions.
- `PATCH /chats/{chat_ref}/slow-mode`: slow mode setting.
- `GET /chats/{chat_ref}/topics`: list forum topics where available.
- `POST /chats/{chat_ref}/topics`: create topic where available.
- `GET /chats/{chat_ref}/invite-links`: list invite links when permitted.
- `POST /chats/{chat_ref}/invite-links`: create invite link.
- `GET /users/{user_ref}/common-chats`: common chats with a user.

Use `chat_ref` and `user_ref` to mean an ID, username, invite link, phone
number, or other Telethon-resolvable reference. Responses must include resolved
stable IDs where available.

Reference parsing and resolution are centralized in `api/app/normalize.py`.
`parse_entity_ref` classifies a raw token into an `EntityRef` of kind `id`,
`username`, `invite_link`, `phone`, or `me` (the `me` / `self` self-reference);
an unparseable token raises `validation_error` (`400`) without echoing the raw
token. `resolve_entity` resolves the parsed token against the Telethon client
and maps a resolution failure to `telegram_entity_not_found` (`404`). Route
handlers should use these helpers rather than re-implementing ref handling.

### Implemented: chat discovery and common chats (read-only)

The read-first slice of this surface is implemented in `api/app/chats.py`
(router prefix `/chats`, plus a `/users` router for common chats) and the
matching `TelegramClientManager` methods in `api/app/telegram.py`. All routes
require an authenticated session via `require_authorized` and map every
Telethon/transport fault through `map_telegram_error`.

- `GET /chats` lists the account's dialogs as `ChatSummary` objects. Paginated
  via `limit` (1-100, default 50) and `offset`; `meta.has_more` is computed by
  fetching one extra dialog. A private dialog's peer is serialized as a user
  object, so identity fields may appear in place of `type`/`title`.
- `GET /chats/{chat_ref}` resolves a reference and returns the chat's
  normalized metadata. An unknown reference yields `telegram_entity_not_found`
  (`404`).
- `GET /users/{user_ref}/common-chats` lists chats the account has in common
  with a user. v1 returns only the first page (up to `limit`) and exposes
  `meta.count` rather than a `has_more` cursor.

### Implemented: group and channel administration

The administration slice of this surface is implemented in `api/app/groups.py`
(router prefix `/chats`, tag `groups`) and the matching `TelegramClientManager`
methods. All routes require an authenticated session via `require_authorized`
and map every Telethon/transport fault through `map_telegram_error`; an
account that lacks admin rights surfaces as `telegram_permission_denied`
(`403`), an unresolvable chat/user as `telegram_entity_not_found` (`404`).

Telethon API note: only `get_participants` is a real high-level convenience
method and is used directly for `GET …/members`. Every other operation goes
through a raw `functions.channels.*` / `functions.messages.*` request built by
an injectable factory (`_build_admin_request`), so admin writes stay
offline-testable and no non-existent client method is invented.

- `POST /chats` creates a basic group, supergroup, or broadcast channel and
  returns `201` with the new chat's metadata. A basic group requires at least
  one seed member.
- `POST /chats/{chat_ref}/join` joins by public username/link or by a private
  `+hash` invite link (the latter via `ImportChatInvite`).
- `POST /chats/{chat_ref}/leave` leaves a chat (basic groups via
  `DeleteChatUser`, supergroups/channels via `LeaveChannel`).
- `GET /chats/{chat_ref}/members` lists members as objects carrying the user
  and a `role` (creator/admin/member/restricted/banned), paginated.
- `POST /chats/{chat_ref}/invite` invites users; the response carries the
  resolved invited user ids.
- `POST /chats/{chat_ref}/admins` promotes a user / updates admin rights;
  `DELETE /chats/{chat_ref}/admins/{user_ref}` demotes an admin.
- `POST /chats/{chat_ref}/bans` bans (full removal) or restricts (partial)
  a user; `DELETE /chats/{chat_ref}/bans/{user_ref}` lifts every restriction.
  Bans are a supergroup/channel feature and are rejected for basic groups.
- `PATCH /chats/{chat_ref}/permissions` sets default member permissions;
  `PATCH /chats/{chat_ref}/slow-mode` sets the slow-mode delay (supergroups
  only).
- `GET /chats/{chat_ref}/topics` lists forum topics; `POST` creates one.
  Topics exist only in forum-enabled supergroups.
- `GET /chats/{chat_ref}/invite-links` lists the account's invite links;
  `POST` creates one, optionally bounded by an expiry and a usage limit.

Every administrative endpoint performs a write or destructive action, so each
response names the `action` it performed and returns the resolved stable ids
(chat id, affected user id) so a CLI/skill can drive a human confirmation
flow. Agent-supplied text (titles, ranks, topic names, link labels) is
sanitized before it crosses into a real Telegram action.

## Messages

Recommended endpoints:

- `GET /chats/{chat_ref}/messages`: list recent messages.
- `GET /chats/{chat_ref}/messages/search`: search messages.
- `GET /chats/{chat_ref}/messages/{message_id}`: inspect one message.
- `GET /chats/{chat_ref}/messages/{message_id}/context`: messages around a
  target message.
- `POST /chats/{chat_ref}/messages`: send a message.
- `POST /chats/{chat_ref}/messages/{message_id}/reply`: reply to a message.
- `DELETE /chats/{chat_ref}/messages/{message_id}`: delete a message.
- `POST /chats/{chat_ref}/messages/{message_id}/reactions`: set reaction.
- `DELETE /chats/{chat_ref}/messages/{message_id}/reactions`: clear reaction.
- `POST /chats/{chat_ref}/read`: mark messages read.
- `GET /chats/{chat_ref}/messages/{message_id}/link`: get message link when
  available.

Send/reply requests should support text, parse mode, reply markup only if
explicitly implemented, optional silent/background flags, and optional media
references produced by upload endpoints.

### Implemented: message reads and writes

The message read and write endpoints are implemented in `api/app/chats.py` and
the matching `TelegramClientManager` methods. All require an authenticated
session and map every Telethon/transport fault through `map_telegram_error`.

- `GET /chats/{chat_ref}/messages` lists recent messages, newest first, as
  `MessageSummary` objects. Paginated via `limit` (1-100, default 50) and
  `offset`; `offset` skips that many of the most recent messages
  (`add_offset`), and `meta.has_more` is computed by fetching one extra
  message. When Telegram provides reaction metadata, each message includes
  aggregate per-reaction counts under `reactions.counts`, without reactor
  identities.
- `GET /chats/{chat_ref}/messages/search` searches a chat's messages for a
  required `q` text query, newest match first, with the same pagination and
  `MessageSummary` shape, including aggregate reaction counts when Telegram
  provides them.
- `GET /chats/{chat_ref}/messages/{message_id}` inspects one message. A missing
  message (`get_messages` returns `None`) **or a deleted message** (Telethon
  returns a `MessageEmpty` object, not `None`) yields
  `telegram_entity_not_found` (`404`) rather than a bogus null-text success.
- `GET /chats/{chat_ref}/messages/{message_id}/context` returns the target
  message plus a best-effort window of up to `radius` (1-50, default 5)
  messages on each side, oldest first, under `data.target` and
  `data.messages`. Near a chat boundary the window is asymmetric but never
  wider than requested; `MessageEmpty` entries are dropped from the window.
- `GET /chats/{chat_ref}/messages/{message_id}/link` returns a `MessageLink`:
  a `t.me/<username>/<id>` link when the chat has a public username, or `link:
  null` for a private chat while still returning the resolved `chat_id` and
  `message_id`.
- `POST /chats/{chat_ref}/read` marks a chat's messages read up to an optional
  `max_id` (all messages when omitted) and returns a `ReadReceipt`. This is a
  read-receipt operation only: it updates the account's own unread marker and
  never modifies message content or membership.

The write and reaction endpoints below perform externally visible Telegram
actions. Each response names the action it performed and returns stable ids so
a CLI/skill can drive a human confirmation flow. Agent-supplied text is
sanitized before it crosses into a real Telegram action.

- `POST /chats/{chat_ref}/messages` sends a new message and returns `201` with a
  `SentMessage`. The body is a `SendMessageRequest`: `text` (required, 1-4096
  characters), optional `parse_mode` (`markdown`, `md`, or `html`; omit to send
  verbatim), and `silent` (suppress the recipient's notification). Unknown
  fields are rejected. Text that is empty after sanitization yields
  `validation_error` (`400`).
- `POST /chats/{chat_ref}/messages/{message_id}/reply` sends a reply threaded
  under an existing message; same `SendMessageRequest` body, `201` response, and
  a `SentMessage` whose `reply_to_message_id` records the target.
- `DELETE /chats/{chat_ref}/messages/{message_id}` deletes a message and returns
  a `MessageDeletion`. The `revoke` query flag defaults to `true` (delete for
  everyone); set it `false` to delete only the account's own copy. `deleted`
  reports that Telegram *accepted* the request — Telegram's delete API does not
  error on an unknown message id, so deleting a non-existent id still yields
  `deleted: true`.
- `POST /chats/{chat_ref}/messages/{message_id}/reactions` sets a single emoji
  reaction, replacing any reaction the account previously placed, and returns a
  `ReactionResult` with `action: "reaction_set"`. The body is a
  `SetReactionRequest`: `emoji` (required, 1-32 characters so skin-tone/ZWJ
  sequences fit) and `big` (play a large animation). Unknown fields are
  rejected.
- `DELETE /chats/{chat_ref}/messages/{message_id}/reactions` clears any reaction
  the account placed on the message and returns a `ReactionResult` with
  `action: "reaction_cleared"` and `emoji: null`. It takes no body.

Response models `ChatSummary`, `MessageSummary`, `MessageLink`, `ReadReceipt`,
`SentMessage`, `MessageDeletion`, and `ReactionResult`, and request models
`SendMessageRequest` and `SetReactionRequest`, live in `api/app/models/`. The
summary models use `extra="allow"` and act as OpenAPI documentation aids; the
`normalize.py` serializers remain the single source of truth for the actual
payload shape, including read-only aggregate reaction counts. The request
models use `extra="forbid"` so unknown fields are rejected.

## Contacts

Recommended endpoints:

- `GET /contacts`: list contacts.
- `GET /contacts/search`: search known contacts/users.
- `POST /contacts`: add contact.
- `DELETE /contacts/{user_ref}`: delete contact.
- `POST /contacts/{user_ref}/block`: block user.
- `POST /contacts/{user_ref}/unblock`: unblock user.
- `GET /contacts/{user_ref}/chat`: direct chat metadata.
- `GET /contacts/recent-interactions`: recent direct-contact interactions.

### Implemented: contacts and direct chats

The contacts surface is implemented in `api/app/contacts.py` (router prefix
`/contacts`) and the matching `list_contacts`/`search_contacts`/`add_contact`/
`delete_contact`/`set_block`/`direct_chat`/`recent_interactions` methods on
`TelegramClientManager`. All routes carry the `contacts` OpenAPI tag, require an
authenticated session via `require_authorized`, and map every Telethon/transport
fault through `map_telegram_error`. The contacts surface operates on **user
peers only**: a `user_ref` that resolves to a group or channel yields
`telegram_entity_not_found` (`404`) via the shared `looks_like_user` check, since
there is no contact relationship, block state, or direct chat for a non-user
peer. The phone number is never read or returned on any of these routes.

- `GET /contacts` lists the account's saved contacts as `UserSummary` objects.
  Telethon's high-level client has no `get_contacts` helper, so contacts are
  fetched through the raw `contacts.GetContacts` request. Telegram returns the
  full contact list in one call (it has no server-side contact pagination), so
  `limit` (1-100, default 50) / `offset` pagination is applied client-side and
  `meta.has_more` is computed by slicing one extra entry.
- `GET /contacts/search` searches the users the account already knows — saved
  contacts and prior correspondents — for a required `q` text query via the raw
  `contacts.Search` request. `limit` (1-100, default 50) is passed upstream so
  Telegram bounds the result set; only user peers are kept and `meta.count`
  reports the match count.
- `GET /contacts/recent-interactions` lists the account's most recent one-to-one
  direct chats, newest first, as `UserSummary` objects. Group, supergroup, and
  channel dialogs are excluded so the result is direct-contact conversations
  only. `limit` (1-100, default 50) bounds the result; the dialog scan stops
  early once `limit` direct chats are found and is capped overall so a
  group-heavy account cannot make the scan unbounded.
- `GET /contacts/{user_ref}/chat` resolves a `user_ref` and returns a
  `DirectChat`: the resolved stable `user_id`, the normalized user peer as
  `chat`, and `is_contact` (whether the user is a saved contact). The
  one-to-one chat with a user *is* that user peer.

The mutation endpoints below perform externally visible Telegram actions. Each
returns a `ContactMutation` that names the action and carries the resolved
stable user id so a CLI/skill can drive a human confirmation flow.

- `POST /contacts` adds a user to the account's contacts and returns `201` with
  a `ContactMutation` (`action: "contact_added"`). The body is an
  `AddContactRequest`: `user_ref` (required) plus `first_name` (required,
  1-256 chars — Telegram stores the contact under a name the account chooses)
  and optional `last_name`. Both names are sanitized as short identity fields
  before they cross into the action; unknown fields are rejected, and a
  `first_name` empty after sanitization yields `validation_error` (`400`).
- `DELETE /contacts/{user_ref}` removes a user from the account's contacts and
  returns a `ContactMutation` (`action: "contact_deleted"`). This only deletes
  the contact entry — it does not block the user or delete any conversation.
- `POST /contacts/{user_ref}/block` blocks a user and returns a
  `ContactMutation` (`action: "user_blocked"`);
  `POST /contacts/{user_ref}/unblock` reverses it (`action: "user_unblocked"`).

Response models `UserSummary`, `ContactMutation`, and `DirectChat`
(`extra="allow"`) and the request model `AddContactRequest` (`extra="forbid"`)
live in `api/app/models/`. The summary models act as OpenAPI documentation
aids; the `normalize.py` serializers remain the single source of truth for the
user payload shape.

## Media

Recommended endpoints:

- `POST /media/uploads`: upload a local file path for later sending.
- `POST /chats/{chat_ref}/media`: send media to a chat.
- `GET /chats/{chat_ref}/messages/{message_id}/media`: inspect media metadata.
- `POST /chats/{chat_ref}/messages/{message_id}/media/download`: download media
  to a project-controlled path.

Media responses should include type, MIME type, size where known, safe filename,
download path when applicable, and source message metadata. Do not automatically
open downloaded files.

### Implemented: media upload, send, inspect, and download

The media surface is implemented in `api/app/media.py` (two routers: a `/media`
router for upload registration and a `/chats`-scoped router for the chat media
routes) and the matching `register_upload`/`send_media`/`inspect_media`/
`download_media` methods on `TelegramClientManager`. All four routes carry the
`media` OpenAPI tag.

- `POST /media/uploads` validates a local file path and returns a reusable
  `MediaUploadRef` (`201`). The path is confined inside the data directory; a
  path that escapes it, does not exist, or is not a regular readable file is
  rejected with a structured file error. The response carries an `upload_ref`
  (the data-directory-relative path), the path-free `filename`, `size`, and
  guessed `mime_type`. This performs **no** Telegram action, so it does not
  require an authenticated session — only valid configuration.
- `POST /chats/{chat_ref}/media` sends a local file as media and returns `201`
  with a `SentMedia`. The `SendMediaRequest` body must carry **exactly one** of
  `upload_ref` (from `POST /media/uploads`) or `path`; both or neither yields
  `validation_error` (`400`). The chosen reference is re-confined and
  re-validated inside the data directory before sending, so an upload reference
  cannot be replayed to read an arbitrary host file. The optional `caption`
  (up to 1024 chars) is sanitized as free text; an empty caption is sent as no
  caption rather than rejected — a deliberate divergence from
  `POST /chats/{chat_ref}/messages`, where empty text is invalid. `parse_mode`
  and `silent` behave as on the message send routes. This is an externally
  visible action: `SentMedia` names the action and returns the resolved
  `chat_id`, the new `message_id`, and a normalized `message`.
- `GET /chats/{chat_ref}/messages/{message_id}/media` inspects a message's
  attached media and returns a `MediaSummary` (kind, MIME type, size, path-free
  sanitized filename). A missing or deleted message yields
  `telegram_entity_not_found` (`404`); a message that exists but carries no
  media yields `not_found` (`404`) so the two cases are distinguishable. This
  is read-only.
- `POST /chats/{chat_ref}/messages/{message_id}/media/download` downloads a
  message's media into `<DATA_DIR>/downloads` (created if missing) and returns
  `201` with a `DownloadedMedia`. An optional `filename` query parameter
  overrides the destination name and is reduced to a path-free basename so it
  cannot redirect the write. A message without media yields `not_found`; an
  unwritable downloads directory yields a structured file error (`500`). The
  downloaded file is never opened or executed — `opened` is always `false` and
  the response only reports the resolved `path` and metadata.

All caller-supplied file paths flow through `confine_to_data_dir`
(`api/app/normalize.py`), which resolves the path — interpreting a relative
path against the data directory and collapsing `..`/symlinks via `realpath` —
and rejects anything that escapes the data directory via an absolute prefix or
traversal. File-path faults are raised as `file_error`, a structured error with
the `validation_error` code (load-bearing for the CLI file-error exit-code
mapping) and fixed, secret-free text that never echoes an absolute host path.

`send_media`/`inspect_media`/`download_media` require an authenticated session
via `require_authorized` and map Telethon faults through `map_telegram_error`;
`register_upload` carries its own explicit config guard since it never connects.

Request models `MediaUploadRequest` and `SendMediaRequest` (`extra="forbid"`)
and response models `MediaUploadRef`, `MediaSummary`, `SentMedia`, and
`DownloadedMedia` (`extra="allow"`) live in `api/app/models/`.

## Profile, Folders, and Drafts

Recommended endpoints:

- `GET /me`: authenticated account profile.
- `GET /folders`: list Telegram dialog folders.
- `POST /folders`: create folder.
- `PATCH /folders/{folder_id}`: update folder.
- `POST /folders/reorder`: reorder folders.
- `DELETE /folders/{folder_id}`: delete folder.
- `GET /drafts`: list drafts.
- `PUT /chats/{chat_ref}/draft`: save draft.
- `DELETE /chats/{chat_ref}/draft`: clear draft.

### Implemented: profile, folders, and drafts

The profile/folders/drafts surface is implemented in `api/app/profile.py`
(three routers — `profile`, `folders`, and `drafts` tags) and the matching
`TelegramClientManager` methods. All routes require an authenticated session
via `require_authorized` and map every Telethon/transport fault through
`map_telegram_error`.

Telethon API note: the high-level client exposes no convenience method for
these operations, so each goes through a raw `functions.account.*` /
`functions.photos.*` / `functions.messages.*` / `functions.users.*` request
built by an injectable factory (`_build_profile_request`), so profile/folder/
draft writes stay offline-testable and no non-existent client method is
invented. `get_me`, `get_profile_photos`, `upload_file`, and `get_input_entity`
are genuine high-level helpers and are used directly.

Profile endpoints:

- `GET /me` returns the signed-in account's own profile as an `AccountProfile`
  (id, sanitized username/display name, `bio`, `is_bot`, `is_premium`,
  `sanitized: true`). The `bio`/about text is **not** present on the `User`
  that `get_me` returns, so this route additionally issues a
  `users.GetFullUser` request and merges the `about` text from the full-user
  record. This is the richer profile surface; `GET /accounts/{account}/me` is
  the leaner account-lifecycle view of the same user and carries no `bio`. The
  phone number is never read or returned.
- `PATCH /me` updates the account's `first_name`, `last_name`, and/or `bio`;
  only the fields present in the body change. An empty-string name is a
  deliberate clear; an omitted field is left unchanged.
- `PUT /me/username` sets the account's public username, or clears it when an
  empty string is supplied.
- `GET /me/privacy` returns the account's global privacy settings
  (`account.GetGlobalPrivacySettings`) as a secret-free `PrivacySettings`
  summary — a read-only helper for agents.
- `PUT /me/photo` sets the profile photo from a local image file; the path is
  confined inside the data directory exactly like the media surface.
  `DELETE /me/photo` removes the current profile photo, reporting a no-op as
  `deleted: false` when the account has none.

Folder endpoints (Telegram "dialog filters"):

- `GET /folders` lists the account's folders as `Folder` objects with stable
  ids and sanitized titles. The implicit "All chats" folder is included with
  `id` 0 and `is_default` true.
- `POST /folders` creates a folder (`201`) with a title, optional include/
  exclude chat-reference sets, and the structural dialog-filter flags. A fresh,
  collision-free folder id is chosen from the current folder list.
- `PATCH /folders/{folder_id}` updates a folder's title and/or membership;
  omitted fields are carried forward unchanged. `POST /folders/reorder` sets
  the folders' display order from a complete list of ids.
- `DELETE /folders/{folder_id}` deletes a folder. An unknown folder id yields
  `telegram_entity_not_found` (`404`); the default "All chats" folder cannot be
  edited, reordered, or deleted.

Draft endpoints:

- `GET /drafts` lists the account's saved message drafts as `Draft` objects,
  each carrying the chat id and sanitized body; empty drafts are omitted.
- `PUT /chats/{chat_ref}/draft` saves a draft in a chat, replacing any
  existing one, with an optional `reply_to` target.
  `DELETE /chats/{chat_ref}/draft` clears a chat's draft.

The profile-update, photo, folder-mutation, and draft-mutation endpoints
perform externally visible Telegram actions, so each response names the
`action` it performed (`profile_updated`, `username_updated`,
`profile_photo_updated`, `profile_photo_deleted`, `folder_created`,
`folder_updated`, `folders_reordered`, `folder_deleted`, `draft_saved`,
`draft_cleared`) and returns the resolved stable ids so a CLI/skill can drive a
human confirmation flow. Agent-supplied text (names, bio, folder titles, draft
bodies) is sanitized before it crosses into a real Telegram action.

Request models `UpdateProfileRequest`, `SetUsernameRequest`,
`SetProfilePhotoRequest`, `CreateFolderRequest`, `UpdateFolderRequest`,
`ReorderFoldersRequest`, and `SaveDraftRequest` (`extra="forbid"`) and response
models `AccountProfile`, `ProfileUpdate`, `PrivacySettings`, `Folder`,
`FolderChange`, `Draft`, and `DraftChange` (`extra="allow"`) live in
`api/app/models/`. The response models act as OpenAPI documentation aids; the
`normalize.py` serializers remain the single source of truth for the payload
shape.

## Sanitization and Serialization

Every text field controlled by Telegram users is returned in a sanitized form
suitable for an LLM tool result. Sanitization preserves useful content while
neutralizing obvious prompt-injection framing. The shared implementation lives
in `api/app/normalize.py`; route handlers must serialize Telethon objects
through it rather than building dicts by hand.

`sanitize_text` strips control characters and length-caps the value (256 chars
for short identity fields, 4096 for free text with `multiline=True`), returning
`null` for empty input. `sanitize_filename` reduces a document name to a
path-free basename, stripping directory components and `..`. These cover at
minimum:

- Message text and captions.
- Chat titles and user display names.
- Usernames and bios/about text.
- Filenames and document attributes.
- Forwarded headers (origin name, post author).
- Reaction emoji text.
- Poll/question text and option labels.

The serializers `user_to_dict`, `chat_to_dict`, `message_to_dict`,
`media_to_dict`, `forward_to_dict`, `me_to_safe_dict`, `folder_to_dict`, and
`draft_to_dict` produce JSON-safe dicts that each carry a `"sanitized": true`
marker making the trust boundary explicit. `me_to_safe_dict` accepts an
optional `about` keyword so the caller that has fetched the full user can add
the sanitized `bio`. Phone numbers are never read or returned, even when
present on the underlying Telethon object.

## OpenAPI

FastAPI exposes `/docs` and `/openapi.json`. Endpoint summaries, descriptions,
request models, response models, and error responses should be complete enough
for an agent to discover behavior automatically. Every route advertises the
common error responses — `422`, `500`, and `503` — backed by the `ErrorEnvelope`
model, so failure shapes are discoverable from the schema.

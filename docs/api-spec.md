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

The envelope models and helpers are implemented in `api/app/models.py`
(`SuccessEnvelope[T]`, `PaginationMeta`, `ErrorEnvelope`, `ErrorDetail`, and the
`success`/`paginated` builders). The exception handlers in `api/app/main.py`
guarantee that every failure path — `ApiError`, request validation, HTTP
404/405, and unhandled exceptions — yields the error envelope. Unhandled
exceptions are logged server-side and returned as a generic `internal_error`
with no traceback.

## Error Codes

The `error.code` field uses a stable enum (`api/app/errors.py`, `ErrorCode`).
Values are part of the contract and must not change once published:

- `not_found`, `validation_error`, `method_not_allowed`, `bad_request`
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
- Poll/question text and option labels.

The serializers `user_to_dict`, `chat_to_dict`, `message_to_dict`,
`media_to_dict`, `forward_to_dict`, and `me_to_safe_dict` produce JSON-safe
dicts that each carry a `"sanitized": true` marker making the trust boundary
explicit. Phone numbers are never read or returned, even when present on the
underlying Telethon object.

## OpenAPI

FastAPI exposes `/docs` and `/openapi.json`. Endpoint summaries, descriptions,
request models, response models, and error responses should be complete enough
for an agent to discover behavior automatically. Every route advertises the
common error responses — `422`, `500`, and `503` — backed by the `ErrorEnvelope`
model, so failure shapes are discoverable from the schema.

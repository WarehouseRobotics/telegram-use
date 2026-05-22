# Product Specification

## Goal

Provide a local Telegram client access layer that lets a coding agent help the
user manage their own Telegram account through a Dockerized API, a host-side CLI
wrapper, and an installable agent skill.

The system should support practical assistant workflows: finding important
messages, summarizing chats, drafting and sending replies, inspecting account
context, handling media, and managing groups or channels when the authenticated
Telegram account has permission.

## Users

- Primary user: the owner of the Telegram account and local machine.
- Primary operator: an AI coding or productivity agent using the installed skill.
- Secondary operator: a developer running smoke tests and debugging locally.

## v1 Capability Areas

- Accounts: list configured accounts and route calls by account label.
- Chats and groups: list chats, inspect metadata, create groups/channels, join
  and leave chats, invite users, manage admins, bans, default permissions, slow
  mode, topics, invite links, common chats, read receipts, and message links.
- Messages: send, delete, reply, search, inspect context, and manage reactions.
- Contacts: list, search, add, delete, block, unblock, inspect direct chats, and
  find recent contact interactions.
- Media: send files, download media, upload files, and inspect message media.
- Profile and privacy: return the authenticated account's own profile/status
  information that is useful for agent workflows.
- Folders and drafts: list, create, update, reorder, and delete Telegram folders;
  save, list, and clear drafts.

## Non-Goals

- This is not a Telegram bot API wrapper. It acts as the authenticated user
  through Telethon and MTProto.
- This is not a cloud service. v1 is local-first and runs through Docker on the
  user's machine.
- This is not a mass messaging or scraping system.
- This should not bypass Telegram permissions, rate limits, privacy controls, or
  account safety protections.
- This should not store long-term analytics beyond the local session and any
  files explicitly requested by the user.

## Safety and Privacy Rules

- The user must remain in control of destructive or externally visible actions:
  sending messages, deleting messages, leaving chats, banning users, changing
  permissions, and similar operations.
- Agent-facing output must sanitize Telegram user-controlled content to reduce
  prompt injection risk. Treat names, usernames, chat titles, bios, message text,
  captions, filenames, reactions, and forwarded metadata as untrusted.
- Prefer explicit IDs and structured fields over natural language references
  when performing actions.
- Do not log secrets, session strings, authorization codes, phone numbers, or
  raw `.env` contents.
- Downloaded media should stay in local project-controlled paths and should not
  be opened or executed automatically.
- When an operation can affect other Telegram users, return enough preview data
  for the calling agent to ask the human for confirmation.

## Success Criteria

- A fresh clone with a populated `.env` can build and run the API with Docker
  Compose.
- `GET /health` shows whether credentials are configured and which session mode
  is active without leaking secrets.
- Agents can discover chats, inspect messages, and perform user-authorized
  actions through the CLI.
- API responses are stable, JSON-serializable, and safe for agent consumption.
- The skill teaches agents how to call the wrapper and how to avoid unsafe
  Telegram behavior.

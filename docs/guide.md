# Cacheguard guide

The basics are in the [README](../README.md). This page has the details.

## Get more from your cache

How to make the cache last longer, per provider, and what to do once it is gone. Measured on a few runs: it may change.

Anthropic (Claude):

- Hermes 0.23.3 and newer manage the cache by themselves on supported routes (`prompt_caching.cache_ttl: auto`, the default): keep-alive calls during a pause (on the 5-minute cache since 0.23.5), and in chats you type in, a possible move to a 1-hour cache. `5m` or `1h` fixes the length; the keep-alive calls still run. Writing to a 1-hour cache costs 2x the input price instead of 1.25x.

OpenRouter:

- By default, OpenRouter may switch provider after 10 minutes without a message (OpenRouter docs), and the new one has no cache.
- Pin one provider per model in the Hermes config:

```yaml
provider_routing:
  models:
    deepseek/deepseek-v4-flash:
      only:
        - deepinfra
```

- Measured: on OpenRouter, a DeepSeek model through DeepInfra keeps its cache about 2 hours.

DeepSeek as provider:

- Measured: its cache lasts about 4 to 7 days, so pauses rarely cost you there. cacheguard still shows other causes of loss.

Once a large chat has gone cold, it often costs less to start over: type `/new`, then ask the new chat to read back the old session by its ID (for example the first and last messages). Hermes can read a session by its ID with its `session_search` tool.

Sources: [Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching), [OpenRouter prompt caching](https://openrouter.ai/docs/guides/best-practices/prompt-caching), [DeepSeek context caching](https://api-docs.deepseek.com/guides/kv_cache/).


## Settings

| Name | Values | Default | Meaning |
|---|---|---|---|
| `mode` | `log`, `on` | `on` | `log`: record every call, show nothing, never block. `on`: also show the result line, and block a model or provider change (see `block_model_change`) |
| `block_model_change` | `on`, `off` (in `config.yaml`: `true`, `false`) | `on` | With mode `on`: stop a message after a model or provider change |
| `toast_notifications` | `on`, `off` (in `config.yaml`: `true`, `false`) | `on` | Show the result line and one-off notices as chat notifications, including the desktop notification. Off keeps measurement, `/cacheguard` and blocking |

- Set them with `/cacheguard set <name> <value>`, or in `<hermes home>/config.yaml` under `plugins.entries.cacheguard.settings` (see [config-example.yaml](config-example.yaml)). In YAML, write `mode: "on"` with quotes (a bare `on` is read as `true`; cacheguard accepts that too) and `block_model_change: true` or `false`. Write booleans as `true` or `false`.
- `off` or `false` as a mode is read as `log`. Any other wrong value: the default is used, and `/cacheguard` shows a `health: degraded` line.
- Fixed, not settings: the stats keep the last 10,000 recorded calls, and the last 200 chats keep a tracking file (older ones are deleted when Hermes starts).

## Commands

| Command | What it does |
|---|---|
| `/cacheguard` | Header (`mode`, `block_model_change`, `toast_notifications`, measured pauses), health lines if any, the causes table, the pause table |
| `/cacheguard all` | Every model with at least one counted pause, not only the top 10 |
| `/cacheguard <model>` | Only models whose name contains the text |
| `/cacheguard set <name> <value>` | Change a setting; with no value it shows the usage |
| `/cacheguard reset` | Delete cacheguard's stats and chat tracking. Your chats and settings are kept |
| `/cacheguard help` | The command list |

## The causes

The result line and the causes table use the same words. A call lost the cache when at least 30% of the previous prompt was not read from it (for a model change or a changed request: of the new prompt).

| Cause | Meaning |
|---|---|
| `pause 12 min` (table: `pause`) | The pause before the message. The cache expired, or the provider dropped it |
| `tools changed` | The tools list is not what the last call sent |
| `system changed` | The system prompt changed |
| `reasoning changed` | The reasoning settings changed |
| `messages changed` | An earlier message changed |
| `Hermes compacted` | Hermes summarized the chat or removed old tool results |
| `context changed` | The request changed, but cacheguard could not tell which part. In the table only when it has losses |
| `model changed` | Another model or provider answered. The count includes your new message |
| `unexplained` | The cache was lost after a pause under 1 minute and no change was seen. In the table only when it has losses |

- cacheguard compares fingerprints of the tools, the system prompt, the reasoning settings and each message, kept in the chat's file. No message text is stored. Cache markers are ignored. With nothing to compare, a call that shrank the prompt by more than 5% counts as a change; a shrink of more than 30% reads as `Hermes compacted`.
- A model change after a long pause is `model changed`. A changed part (tools, system...) keeps its own cause.
- A model that has not yet shown 2 cache hits is not judged: it gets no line.
- A model that reports no cache numbers gets one notice per chat: `CGUARD 13:05 no cache numbers from this model`.
- The first call of a chat is never counted.

## Model or provider change

A cache belongs to one model at one provider. If you switch either one, the chat is billed again. A pause is not needed: with `mode` `on` and `block_model_change` `on`, cacheguard stops the first message after the switch in a chat that already had a reply.

- The model name changes: the first line says `model changed a → b`.
- Only the provider changes: `provider changed a → b`. A custom endpoint is shown by its address.
- Same address, or same provider name (other than `custom`): same provider.
- Each change stops you once. Then `/retry`, or send the text again.

Not blocked:

- Your model fails and Hermes's fallback model answers. That is not a switch.
- A provider change to or from a provider and model that are one entry of your fallback chain, or your voice model (`auxiliary.voice_chat`), even when you made it: Hermes does not say who changed it. Another model on that provider is blocked. Close spellings count as the same model (`vendor/` prefix, capitals, `.` or `-`). An entry with no model counts for the whole provider.
- A provider change on an API other than chat completions or Anthropic messages (for example Codex).
- A provider change before the chat has had a reply since cacheguard was installed or updated.
- A message with an image, or other media (`/retry` refuses them).
- A message Hermes wrote itself: a background command or subagent finished, a /loop, /goal or heartbeat turn, the resume after a restart.
- Runs with no screen (`hermes chat -q`, `-Q`).
- Everything from cron, kanban, subagents, the curator, the API server and webhooks.

If you switch back quickly (A to B to A), A's cache may still be there. The result line shows what was really lost.

## The tables

cacheguard records a call in `<hermes home>/cacheguard/` (one history per profile, no session ID, nothing leaves your machine) when it follows a pause of 1 minute or more, changed the model or the request, or lost the cache. It also keeps a small file for each of the last 200 chats. A chat with no file is not blocked until its first reply: a chat whose file was dropped, started before cacheguard was on, or after `/cacheguard reset`.

**Pause table.** How often the cache was lost, by pause length. The edges sit 1 minute past 5, 20, 40, 60, 90 and 120 minutes: the measured pause runs a bit longer than the provider's. The columns are `1-6m`, `6-21m`, `21-41m`, `41-61m`, `61-91m`, `91-121m`, `>2h01`, then `TTL 10%`.

    model                   1-6m  6-21m  21-41m  41-61m  61-91m  91-121m  >2h01  TTL 10%
    openai-codex/gpt-6-sol  0/14   2/17     2/4       —       —        —      —      16m

- `2/17`: 2 of 17 calls lost the cache. Every cell is `lost/calls`, no percent. `—`: no call.
- `TTL 10%`: the longest pause up to which at most 1 call in 10 lost the cache, from a fit that never falls as the pause grows. It estimates the cache lifetime on your calls. `+`: it stayed at or under 1 in 10 up to the longest pauses measured; the cache may last longer. `none`: even the shortest pauses lose more. `—`: fewer than 20 measured pauses of that model. It never goes past a pause that fewer than 5 calls reached.
- Not counted: pauses under 1 minute, the first call of a chat, model changes, calls where the request changed, background calls.
- The table shows from 5 measured pauses in all. Before that it says `(3 measured pauses so far, need 5)`.
- Only the top 10 models show; `/cacheguard all` lists them all.
- It shows what was observed, not provider cache lifetimes.

**Causes table.** `Tokens rebilled, last 30 days`, by [cause](#the-causes):

    cause              count  tokens  largest
    pause                 29    2.0M     220k  openrouter/deepseek/deepseek-v4-flash
    tools changed          2    310k     180k  deepseek/deepseek-v4-flash
    system changed         0       0        —
    reasoning changed      0       0        —
    messages changed       9    1.2M     400k  anthropic/claude-sonnet-5-5
    Hermes compacted       0       0        —
    model changed          3     58k      23k  anthropic/claude-sonnet-5-5
    total                 43    3.6M

- `tokens`: tokens not read from the cache, so billed at full price; after a change of the request, this includes the new message. `largest`: the biggest single loss, and its model.
- A cause with no loss shows `0` and `—`. `context changed` and `unexplained` show only when they have losses.
- The whole table is left out when no call lost the cache.

## The result line and the block

**The result line** (only with `mode` `on`)

- Shown after a reply that lost the cache, whatever the size of the chat or the pause. Kept replies show nothing.
- It is posted as a short chat notice, outside the conversation. It is short because the TUI status line cuts text at about 45 characters.
- Where it shows: classic CLI, a dim line at the top of the reply; TUI, the status line; Desktop and Web UI, a notification; Telegram, a separate bot message.

**The block text**

- A stopped message is not sent. The reply starts with `[CACHEGUARD] BLOCKED · `:

      [CACHEGUARD] BLOCKED · 13:05 · model changed a → b · ~45k tokens may be rebilled
      To send it anyway: /retry, or send it again.
      Or start /new and paste it. Session ID: …

- `~45k tokens`: the size of the chat at its last reply.
- For a provider change only, the first line says `provider changed a → b`.
- `13:05` is the time of the block, on the clock of the machine running Hermes.
- A model change is seen from the model name alone. The old side shows the chat's last provider and model. The new side names its provider only in the classic CLI and messaging apps; in the TUI and Desktop it shows the model alone.

**Sending a blocked message**

- Your next message is sent with no check: `/retry`, the same text, or a new one. With a new one, the blocked message stays in the chat for you but is never sent to the model.
- In Telegram and other chats, `/retry` is a tappable command.
- In the web UI, `/retry` shows `[Message withheld: …]` as your message. The model still gets the text you typed.
- Images: attach the image again and send it again. It is never blocked.

## What the model sees

The model never sees cacheguard's lines.

- **Result lines and notices** are posted outside the conversation.
- **BLOCKED replies**: Hermes saves them in the chat as real replies. You still see them. Before each call, cacheguard removes each BLOCKED reply and the message it answered from what the model receives.
- **After a provider-change block**, your blocked message stays in the saved chat as you typed it. (After a model change, Hermes saves a `[Message withheld: …]` line instead.) The chat model does not get it. Other things that read the saved chat may, and may send it to the new provider: compression (also `/compress`), and maybe memory, titles and search. cacheguard finds these replies by a hash in `<hermes home>/cacheguard/blocked.json` (the last 500). If that file is lost, or cacheguard is off or removed, the model gets them.
- Installing, updating, or turning cacheguard off or on can change what is sent only in a chat that holds a BLOCKED reply or a `[Message withheld: …]` line: its next call may lose the cache once.
- If removing them fails, the call is sent unchanged.

## Unattended runs

Cron, kanban, subagents, the curator, the API server and webhooks have nobody to read the reply. cacheguard does nothing there: no block, no line, no measurement.

Runs with no screen (`hermes chat -q`, `-Q`) are never blocked.

## After installing or updating

If a Hermes gateway is running, even a terminal chat runs its plugins inside it. The gateway does not reload plugin code by itself, so restart it after you install, update, enable or disable cacheguard. A new chat alone is not enough. Commands: [Restart the gateway](../README.md#restart-the-gateway).

The gateway needs one to a few minutes to start. Meanwhile a chat may show a black screen or queue your messages. An open chat reconnects by itself.

## Several profiles

Each profile has its own plugin, settings and history. Put `-p <profile>` after `hermes`:

    hermes -p <profile> plugins install cacheguard --enable
    hermes -p <profile> plugins update cacheguard
    hermes -p <profile> plugins disable cacheguard

## Health

If cacheguard fails, your message is sent.

- `/cacheguard` shows a `health: degraded` line, with details, when something is wrong. No such line means all is fine.
- At startup cacheguard checks that the Hermes parts it uses still exist. If one moved, a short notice appears once per chat, for example `CGUARD cannot block any change here.` or `CGUARD off, it could not start.` Notices are not shown in `mode` `log`.

| Notice | Cause |
|---|---|
| `cannot read cache numbers.` | Hermes' usage function is gone |
| `cannot block any change here.` | the request middleware is missing |
| `no result lines in this Hermes.` (in `/cacheguard` only) | the output hook is missing |
| `cannot block a provider change.` | Hermes' provider functions changed |
| `cannot block a model change here.` | the pre-call hook is missing |
| `blocks may not name the new provider.` | Hermes' `/model` note changed |
| `may treat some cron runs as chats.` | no cron marker in this Hermes |
| `chat -q may block a model change.` | no `-q` marker in this Hermes |
| `cannot show its lines in this Hermes.` (in `/cacheguard` only) | no way to post a notice |
| `cannot save settings in this Hermes.` | `/cacheguard set` cannot write |
| `off, it could not start.` | the middleware could not register |
| `config.yaml unreadable, defaults used.` | `config.yaml` unreadable |
| `bad mode in config.yaml; using on.` | wrong `mode` |
| `bad block_model_change; using true.` | wrong value |

## Old settings (0.7.0 and before)

Old keys are read while neither new key is set, and the file is never rewritten. cacheguard posts `CGUARD old settings read: see /cacheguard` once per profile (`/cacheguard` shows the mapped values in its header).

Once you set `mode` or `block_model_change`, all old keys are ignored and an unset new key takes its default. Set both: `/cacheguard set mode on`, then `/cacheguard set block_model_change off` if you never want a block. You can then delete the old keys.

| Old key | Now |
|---|---|
| `cli`, `desktop`, `gateway` | any `block` gives `mode on` with `block_model_change true`; else any `warn` gives `mode on` with `block_model_change false`; else all `off` gives `mode log`. A group never set counts with its old default (cli and desktop `warn`, gateway `off`) |
| `pause_m`, `size_k` | gone: the result line follows the loss, the block follows the change |
| `models` | gone |
| `display_on_success` | gone: no line when the cache was kept |
| `block_images` | gone: an image is never blocked |
| `tiny_block` | gone: one block text |
| `journal_rows`, `chat_files` | fixed at 10,000 and 200 |
| `/cacheguard setup` | gone |

## Known limits

- Tested on Linux only. Windows is untested: testers welcome, please open an issue.
- Tested in the terminal, desktop app and Telegram. Not tested: web UI, editor, other messaging platforms.
- A result line is a measure, not proof of why the cache went.
- cacheguard counts tokens, not dollars.
- Calls that bypass the Hermes middleware (for example `codex_app_server`) are not seen.
- Hermes' keep-alive calls are not seen. The pause table shows how long the cache lasts with them, not the provider's bare length. A keep-alive that missed the cache and wrote it again is not counted.
- The pause table leaves out pauses after which Hermes compacted the chat. Those losses are in the causes table, under `Hermes compacted`.

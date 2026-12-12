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
| `mode` | `log`, `on` | `on` | `log`: record every call, show nothing. `on`: also show the result line |

- Set it with `/cacheguard set mode log` (back: `/cacheguard set mode on`), or in `<hermes home>/config.yaml` under `plugins.entries.cacheguard.settings` (see [config-example.yaml](config-example.yaml)). In YAML, write `mode: "on"` with quotes (a bare `on` is read as `true`; cacheguard accepts that too).
- `off` or `false` as a mode is read as `log`. Any other wrong value: the default is used, `/cacheguard` shows a `health: degraded` line, and a notice says `CGUARD bad mode in config.yaml; using on.`
- Fixed, not settings: the stats keep the last 10,000 recorded calls, and the last 200 chats keep a tracking file (older ones are deleted when Hermes starts).

## Commands

| Command | What it does |
|---|---|
| `/cacheguard` | Header (`mode`, measured pauses), health lines if any, the causes table (last 30 days), for every model |
| `/cacheguard all` | The same as plain `/cacheguard` (every model) |
| `/cacheguard report` | Write `report.html` in `<hermes home>/cacheguard/` (a Simple view of the last 24 h / 3 days / 7 days, and a Detailed one with the last 30 days: cards, charts, pause table) and print a link to it |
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
- A model that reports no cache numbers gets one notice, the first time it answers: `CGUARD 13:05 no cache numbers from gpt-6-sol — "Try the new model"`, naming the chat it answered in. Another such model is told too.
- The first call of a chat is never counted.

## Model or provider change

A cache belongs to one model at one provider. If you switch either one, the chat is billed again, even after no pause at all: the next reply starts with an empty cache and the whole chat is rebilled at full price. That loss shows in the result line and the table as `model changed`.

- A provider change counts the same: another provider holds no cache for this chat. A custom endpoint is told apart by its address; the same address, or the same provider name (other than `custom`), is the same provider.
- Your model fails and Hermes's fallback model answers: counted as a change, but only once another model has answered in that chat. A chat that always falls back shows nothing.
- The fix costs nothing: start a new chat (`/new`) when you switch. If you switch back quickly (A to B to A), A's cache may still be there: the result line shows what was really lost.

## The tables

cacheguard records a call in `<hermes home>/cacheguard/` (one history per profile, each call with its chat's session ID, nothing leaves your machine) when it follows a pause of 1 minute or more, changed the model or the request, or lost the cache. It also lists the Hermes and cacheguard versions each time one changes, and keeps a small file for each of the last 200 chats. A chat with no file starts a new history at its first call: a chat whose file was dropped, one started before cacheguard was on, or one started after `/cacheguard reset`.

It also counts **every** call it sees, in `usage.json`: per local day and model, how many calls and how many prompt tokens. That is how the report can say what share of what you sent was re-sent without cache. Background calls that cacheguard leaves alone (cron, kanban, subagents) are not counted, so the losses and the usage cover the same calls. The file keeps the last 400 days. For the days before it existed, the report reads Hermes' own `state.db` instead, read-only: the messages Hermes sent each day, and the tokens of each chat. That part is approximate, as it also counts background work. A missing `state.db`, or a Hermes that changed it, means no usage for those days; the page then says nothing about them.

**Pause table** (in the report page). How often the cache was lost, by pause length. The edges sit 1 minute past 5, 20, 40, 60, 90 and 120 minutes: the measured pause runs a bit longer than the provider's. The columns are `1-6m`, `6-21m`, `21-41m`, `41-61m`, `61-91m`, `91-121m`, `>2h01`, then `keep it under`. Answer within that time and the cache is kept 9 times in 10.

    model                   1-6m  6-21m  21-41m  41-61m  61-91m  91-121m  >2h01  keep it under
    openai-codex/gpt-6-sol  0/14   2/17     2/4       —       —        —      —      16m

- `2/17`: 2 of 17 calls lost the cache. Every cell is `lost/calls`, no percent. `—`: no call.
- `keep it under`: the longest pause up to which at most 1 call in 10 lost the cache, from a fit that never falls as the pause grows. It estimates the cache lifetime on your calls. `+`: it stayed at or under 1 in 10 up to the longest pauses measured; the cache may last longer. `none`: even the shortest pauses lose more. `—`: fewer than 20 measured pauses of that model. It never goes past a pause that fewer than 5 calls reached.
- Not counted: pauses under 1 minute, the first call of a chat, model changes, calls where the request changed, background calls.
- The table shows from 5 measured pauses in all.
- Every model shows, the busiest first.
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

**Report page.** `/cacheguard report` writes `report.html` (one file, no network; a small inline script only remembers your choices in the browser) and opens it where you are: in a Hermes Desktop chat the command posts a card that the plugin's desktop half (`desktop/plugin.js`, turned on once in Capabilities ▸ Plugins) turns into the page in the panel beside the chat (the card needs the `conversation.cards` permission, asked at install; the model only learns that a card was posted, never its path or content), and everywhere else, or when the card is refused, the command prints a `file://` link to the page. A bar at the top, sticky, names the page and holds three switches, in the same place in both views: `View` (`Simple`, the default, or `Detailed`), `Last` (`24 h`, `3 days`, `7 days`; Simple only) and `Show` (`$ at API price, subscriptions included`, the default, `$ paid only`, `Tokens`). Every figure is written in the three units and the switch shows one; a row or a lane that is zero in the unit shown is hidden in that unit.

**Simple** (the default) shows one rolling window at a time, not calendar days:

- The total the cache loss cost in the window, in the unit shown, the number of messages that lost the cache, and the same window before with its total and the change: `3 messages lost the cache · the 24 hours before: $0.02 (+37%)`. The comparison appears only when the journal holds that whole window; the amounts alone when the earlier one is under $0.10 (10k tokens, in `Tokens`): no percentage on such a small figure.
- The 3 costliest causes of the window, one line each: the cause, its number of losses, its cost, the window before when covered, and what to change under it. The other causes fold under `N more causes`.
- The losses of the window, costliest first by API price (a model with no known price last): time (with its day when not today), model, cause, cost. The 15 first, then `and N more losses not listed here`.
- A window longer than the journal says `since <day>` instead of `the last 7 days`.

**Detailed** is today's page, over the last 30 days, in this order:

- Two lines on what the cache is and why losing it costs, then the calls it covers, the period and the time zone (yours; every day and time on the page is local), and how prices are estimated.
- Three cards for the last 7 days, each with its change against the 7 days before: what the losses were (dollars at API price, dollars paid, or tokens, per the switch), the share of the tokens Hermes sent that was re-sent without cache, and the messages that lost the cache out of all Hermes calls. The change shows only when the journal holds the 7 days before too: an 8-day-old journal shows none. The share comes from cacheguard's own counter (`usage.json`, and `state.db` before it started), not from the journal, which keeps only some calls.
- The 3 costliest causes of the last 7 days with their count, the 7 days before (under the same rule), and what to change.
- Live: the last 3 hours, one column per minute, up to when the page was written. A call that lost the cache is a bar in its cause's colour, a call that kept it a grey tick under the line.
- Every call over time (the last 30 days): the pause before it upwards, the prompt size as the dot size, the cause as its colour. Calls that kept the cache are hidden; a checkbox shows them. A line on the right scale is how much Hermes was used each day.
- Every day by model and cause: a lane per model (the 6 costliest, then "other"), a bar per day or per 6 hours (buttons) stacked by cause on one shared scale, and the Hermes calls per day as a line on top (one-day bars only). From 2 days of history.
- Week by week, by cause and by model: the 5 weeks that touch the last 30 days, the newest on the right, the current one marked `*`. A cell is tinted by how bad that week is for that row, so a setting you changed shows as a row fading. The last row is the share of the tokens sent that was re-sent without cache. From 2 weeks of history.
- The costliest losses of the last 7 days: the chat title and its short ID (the whole ID for a terminal chat, `local-` and 8 characters for a Desktop chat; the title is read from `state.db`; a missing file or column means no title), and the model without its provider. The table is written per unit: in dollars, the 10 costliest by API price (one figure for every route), then by tokens; a subscription says `subscription` next to its value.
- The pause table above, then its charts per model in a fold (the busiest models that make 90% of the measured pauses, at most 10).

Each section has a `hide` button on its title. The view, the period, the unit, the bar step, the calls-that-kept checkbox and the hidden sections are remembered in the browser (localStorage) and come back when you reload the page; without the script, the page opens on the Simple view, the last 24 hours and the API price.

A section whose history is shorter than its period says `since <day>` instead of `last 7 days`. Dollars are today's list prices from Hermes, an estimate. A chat on an `anthropic` provider counts as a subscription — the page assumes a Claude plan, not an API key, and says so — and so does a route Hermes marks as included in a plan (Codex), priced at what the same model costs through the API: those losses are never money paid, and `$ paid only` leaves them out. A model Hermes knows no price of counts in `Tokens` only, and the page says how many losses that is. It is rewritten each time you run the command.

## The result line

**The result line** (only with `mode` `on`)

- Shown after a reply that lost the cache, whatever the size of the chat or the pause. Kept replies show nothing.
- It is posted as a short chat notice, outside the conversation. It is short because the TUI status line cuts text at about 45 characters.
- Where it shows: classic CLI, a dim line at the top of the reply; TUI, the status line; Desktop, a toast at the bottom right that stays until you close it; Web UI, a notification; Telegram, a separate bot message.

## What the model sees

The model never sees cacheguard's lines.

- **Result lines and notices** are posted outside the conversation.
- **BLOCKED replies** are left in chats by versions up to 0.8.1, which stopped a message after a model or provider change. Hermes saved them as real replies. You still see them in the chat; before each call, cacheguard removes each one, with the message it answered, from what the model receives.
- A chat where a message was blocked after a provider change keeps that message as you typed it. (After a model change, Hermes saved a `[Message withheld: …]` line instead.) The chat model does not get it. Other things that read the saved chat may, and may send it to the provider: compression (also `/compress`), and maybe memory, titles and search. cacheguard finds these replies by their prefix, or by a hash in `<hermes home>/cacheguard/blocked.json` if an older version left that file (it is only read now). If that file is lost, or cacheguard is off or removed, the model gets them.
- Installing, updating, or turning cacheguard off or on can change what is sent only in a chat that holds a BLOCKED reply or a `[Message withheld: …]` line: its next call may lose the cache once.
- If removing them fails, the call is sent unchanged.

## Unattended runs

Cron, kanban, subagents, the curator, the API server and webhooks have nobody to read the reply. cacheguard does nothing there: no line, no measurement.

Runs with no screen (`hermes chat -q`, `-Q`) have no live chat to show the line in: nothing appears.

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
- At startup cacheguard checks that the Hermes parts it uses still exist. If one moved, a short notice appears once, in the first chat that can show it; after that it stays in `/cacheguard`'s health section. For example `CGUARD old cacheguard replies in a chat may reach the model` or `CGUARD off, it could not start.` A notice that could not be shown is tried again in the next chat. Notices are not shown in `mode` `log`.

| Notice | Cause |
|---|---|
| `cannot read cache numbers: no result lines` | Hermes' usage function is gone |
| `the report has no usage counts for older days.` | Hermes' stats file lost the counts cacheguard reads |
| `old cacheguard replies in a chat may reach the model` | the request middleware is missing |
| `this Hermes cannot show result lines` (in `/cacheguard` only) | the output hook is missing |
| `may treat some cron runs as chats.` | no cron marker in this Hermes |
| `cannot show its lines in this Hermes.` (in `/cacheguard` only) | no way to post a notice |
| `cannot save settings in this Hermes.` | `/cacheguard set` cannot write |
| `off, it could not start.` | the middleware could not register |
| `config.yaml unreadable, defaults used.` | `config.yaml` unreadable |
| `bad mode in config.yaml; using on.` | wrong `mode` |

## Old settings (0.7.0 and before)

Old keys are read while `mode` is not set, and the file is never rewritten. cacheguard posts `CGUARD old settings read: see /cacheguard` once per profile (`/cacheguard` shows the mapped value in its header).

Once you set `mode`, all old keys are ignored. You can then delete them.

| Old key | Now |
|---|---|
| `cli`, `desktop`, `gateway` | any `block` or `warn` gives `mode on`; all `off` gives `mode log`. A group never set counts with its old default (cli and desktop `warn`, gateway `off`) |
| `pause_m`, `size_k` | gone: the result line follows the loss |
| `models` | gone |
| `display_on_success` | gone: no line when the cache was kept |
| `block_images` | gone |
| `block_model_change` | gone since 0.9.0 (nothing is stopped any more); ignored, no notice |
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

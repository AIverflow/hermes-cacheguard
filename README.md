# Cacheguard

A Hermes plugin that tells you when your prompt cache was lost and how many tokens it cost, and stops a message after a model or provider change.

Providers bill cached input at a fraction of the normal price. After a pause, a model change or a change of the request, the cache may be gone, and your next message is billed in full.

cacheguard shows one short line after a reply that lost the cache, and a table of how often each model lost its cache after a pause, on your calls.

## With Hermes' own cache handling

Since 0.23.3, Hermes tries to keep the cache warm by itself on supported routes: during a pause it can send small keep-alive calls (on Claude's 5-minute cache since 0.23.5), then summarize the chat or drop old tool results. cacheguard adds what Hermes does not do:

- Stops your message before a model or provider change throws the cache away.
- After a reply that lost the cache: how many tokens were rebilled, and why (tools, system prompt, messages, Hermes compacted, model change, or a loss with no visible cause).
- How long each model's cache really lasts on your calls, and the tokens lost per cause over 30 days.

## Install

Needs Hermes 0.23.3 or newer. Older Hermes: see the table below.

    hermes plugins install cacheguard --enable

Then [restart the gateway](#restart-the-gateway) and start a new chat. Type `/cacheguard` to check: a new install says `(no measured pauses yet)`.

Another profile: add `-p <profile>` after `hermes` in every command here.

### Or with git

    git clone https://github.com/AIverflow/hermes-cacheguard.git ~/.hermes/plugins/cacheguard
    hermes plugins enable cacheguard
    hermes plugins adopt cacheguard

`adopt` tells Hermes where your clone came from, so `hermes plugins update` works later.

### Update

    hermes plugins update cacheguard

Then [restart the gateway](#restart-the-gateway) and start a new chat.

### Restart the gateway

If a Hermes gateway runs, every chat runs its plugins inside it, even in the terminal. It does not reload plugin code by itself: restart it after you install, update, enable or disable cacheguard.

    hermes gateway restart                   # service set up with `hermes gateway install`
    sudo systemctl restart hermes-gateway    # system service (`hermes gateway restart` does not restart it)

### Older Hermes

Hermes refuses a cacheguard version that is too new for it. Pick the one that matches your Hermes:

| cacheguard | Hermes | Commit ID |
|---|---|---|
| 0.8.1 | 0.23.3 or newer | (current, no ID needed) |
| 0.7.0 | 0.22.6 to 0.23.2 | `8a45a76ece0f38ba2a339c331c481c7a3075aa16` |
| 0.4.0 | 0.22.5 | `5c77c14c50e275e196706176f2b704f20c5dec52` |
| 0.3.0 | 0.22.2 to 0.22.4 | `c5a6380fc2754468f3b362608ddd0423045f1e35` |
| 0.2.0 | 0.21.5 to 0.22.1 | `51de851525bd3d31193154bf8407c67537b6f392` |

Hermes installs an older version by its full commit ID, not by tag:

    hermes plugins install https://github.com/AIverflow/hermes-cacheguard.git --ref <commit ID> --enable

## What you will see

### The result line

After a reply that lost the cache, a short line:

    CGUARD 13:05 48k rebilled, pause 12 min

- `13:05`: the time, on the clock of the machine running Hermes.
- `48k rebilled`: tokens not read from the cache, so billed at full price. After a change of the request, this includes your new message.
- The end says why: `pause 12 min`, `tools changed`, `system changed`, `reasoning changed`, `messages changed`, `Hermes compacted`, `model changed`, `context changed`, or `unexplained`. [Each cause](docs/guide.md#the-causes).

- Where: the CLI shows it as a dim line at the top of the reply, the TUI in its status bar, Desktop and Web UI as a notification, Telegram as a separate message.

A reply that kept the cache shows nothing. The lines never reach the model.


### The block

When you change model or provider in a chat that already had a reply, your message is not sent. cacheguard answers:

    [CACHEGUARD] BLOCKED · 13:05 · model changed a → b · ~48k tokens may be rebilled
    To send it anyway: /retry, or send it again.
    Or start /new and paste it. Session ID: <id>

- **Send it anyway:** `/retry`, or send the same text again. Your next message is sent with no new check. If you type a new message instead, the blocked one is never sent to the model.
- **Start over:** `/new`, then paste the message. The session ID lets the new chat read the old one back.
- A pause alone never blocks. A message with an image is never blocked.
- Not blocked: a provider change to or from a provider and model of your fallback chain or voice model (Hermes may have made it). A model change is still blocked. [Details](docs/guide.md#model-or-provider-change).

### The table

`/cacheguard` shows how often the cache was lost after a pause, per model:

    model                   1-6m  6-21m  21-41m  41-61m  61-91m  91-121m  >2h01  TTL 10%
    openai-codex/gpt-6-sol  0/14   2/17     2/4       —       —        —      —      16m

- **`TTL 10%`**: the longest pause up to which at most 1 call in 10 lost the cache, on your calls: a measured estimate of how long this model's cache lasts. `+` after it: it stayed at or under 1 in 10 up to the longest pauses measured, so the cache may last longer. `none`: even short pauses lose more. `—`: fewer than 20 measured pauses.
- `2/17`: 2 of 17 calls lost the cache. `—`: no call.

Above it, a second table adds up the tokens rebilled in the last 30 days, by cause. [Columns and causes](docs/guide.md#the-tables).

When a large chat's cache is gone, it is often cheaper to type `/new` and ask the new chat to read back the old session by its ID. [How to make caches last](docs/guide.md#get-more-from-your-cache).

## Settings

Three settings. Change them with `/cacheguard set <name> <value>`, or in the plugin's settings page in Hermes Desktop.

| Name | Values | Default | Meaning |
|---|---|---|---|
| `mode` | `log`, `on` | `on` | `log`: record only, show nothing, never block. `on`: also show the result line, and block a model or provider change (see `block_model_change`) |
| `block_model_change` | `on`, `off` (in `config.yaml`: `true`, `false`) | `on` | With mode `on`: stop a message after a model or provider change |
| `toast_notifications` | `on`, `off` (in `config.yaml`: `true`, `false`) | `on` | Show the result lines and one-off notices as chat notifications. In the desktop app these are the lower-right notifications; turning this off keeps the stats, the `/cacheguard` table and the blocking rules |

Example, keep the result lines but never stop a message:

    /cacheguard set block_model_change off

Or in `config.yaml`: [docs/config-example.yaml](docs/config-example.yaml).

## Commands

| Command | What it does |
|---|---|
| `/cacheguard` | The settings, the tokens rebilled by cause, and the table by pause length |
| `/cacheguard all` | The same, with every model, not only the top 10 |
| `/cacheguard <model>` | Only models whose name contains the text |
| `/cacheguard set <name> <value>` | Change a setting |
| `/cacheguard reset` | Delete cacheguard's stats and chat tracking (your chats and settings stay) |
| `/cacheguard help` | This list |

## Scope

- Works in: the terminal (CLI, TUI), the desktop app, the gateway (Telegram and other messaging apps).
- Tested: CLI, TUI, desktop app and Telegram. Web UI, editor (ACP) and other gateway platforms should work but are not tested.
- Left alone: anything that runs without you (cron, kanban, subagents, the curator, API server, webhooks).
- Runs with no screen (`hermes chat -q`, `-Q`) are never blocked.
- If the plugin fails at any point, your message is still sent.

## What it reads and writes

- **No network, no subprocess, no model call.** cacheguard only reads what Hermes passes to it.
- **Reads, in memory:** every message of each request, to hash the tools, the system prompt, the reasoning settings and each message (only hashes and lengths are kept), and to remove its own `BLOCKED` replies from what the model receives ([why](docs/guide.md#what-the-model-sees)).
- **Reads `config.yaml`:** its own settings, and, to tell your switch from Hermes' own, your fallback chain, voice model and provider addresses.
- **Writes `<hermes home>/cacheguard/`:** a journal of token counts per call, one small file per chat (hashes and counts), `blocked.json` (hashes of provider-change `BLOCKED` replies), and two small marker files (`.lock`, `old_settings_told`). It writes `config.yaml` only for `/cacheguard set`.
- **No message text is stored or logged.** Only counts, times, model and provider names, provider addresses (host and port) and hashes. The journal holds no session ID; only a chat's own small file is named after it.
- **In the repo, not in the plugin:** `scripts/` and `.github/` hold the daily compatibility check. It runs on GitHub only, never in your Hermes.

## Turn off or remove

- Turn off: `hermes plugins disable cacheguard` (back on: `hermes plugins enable cacheguard`). If a gateway runs, [restart it](#restart-the-gateway) after.
- Keep recording but show nothing and never block: `/cacheguard set mode log`.
- In a chat that holds a BLOCKED reply, turning it off or on may make the next call lose the cache once ([why](docs/guide.md#what-the-model-sees)).

To remove it:

    hermes plugins remove cacheguard
    rm -r ~/.hermes/cacheguard     # another profile: <hermes home>/cacheguard

The `rm` line deletes the stats. Your settings stay in `config.yaml` until you delete them.

## More

The [guide](docs/guide.md) has the details: causes, tables, never-blocked cases, health notices, old settings.

## License

MIT

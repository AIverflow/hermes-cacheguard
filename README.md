# Cacheguard

A Hermes plugin that tells you when your prompt cache was lost and how many tokens it cost.

Providers bill cached input at a fraction of the normal price. After a pause, a model change or a change of the request, the cache may be gone, and your next message is billed in full.

cacheguard shows one short line after a reply that lost the cache, and a table of how often each model lost its cache after a pause, on your calls.

## With Hermes' own cache handling

Since 0.23.3, Hermes tries to keep the cache warm by itself on supported routes: during a pause it can send small keep-alive calls (on Claude's 5-minute cache since 0.23.5), then summarize the chat or drop old tool results. cacheguard adds what Hermes does not do:

- After a reply that lost the cache: how many tokens were rebilled, and why (tools, system prompt, messages, Hermes compacted, model change, or a loss with no visible cause).
- How long each model's cache really lasts on your calls, and the tokens lost per cause over 30 days.

## Install

Needs Hermes 0.23.3 or newer. Older Hermes: see the table below.

    hermes plugins install cacheguard --enable

Then [restart the gateway](#restart-the-gateway) and start a new chat. Type `/cacheguard` to check: a new install says `0 measured pauses`.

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
| 0.9.1 | 0.23.3 or newer | (current, no ID needed; the report opens in the Desktop panel) |
| 0.9.0 | 0.23.3 or newer | `6f66cd416bedb92b2ba485aaeacb640c78217fc6` |
| 0.8.1 | 0.23.3 or newer | `cd10b3d5ec35b6c9adc5598cc3e00ba9ddab2937` |
| 0.7.0 | 0.22.6 to 0.23.2 | `8a45a76ece0f38ba2a339c331c481c7a3075aa16` |
| 0.4.0 | 0.22.5 | `5c77c14c50e275e196706176f2b704f20c5dec52` |
| 0.3.0 | 0.22.2 to 0.22.4 | `c5a6380fc2754468f3b362608ddd0423045f1e35` |
| 0.2.0 | 0.21.5 to 0.22.1 | `51de851525bd3d31193154bf8407c67537b6f392` |

Hermes installs an older version by its full commit ID, not by tag:

    hermes plugins install https://github.com/AIverflow/hermes-cacheguard.git --ref <commit ID> --enable

Since 0.9.0 cacheguard no longer stops a message: it measures, and shows the result line. A chat that holds a `BLOCKED` reply from 0.8.1 or older is still cleaned before the model sees it. Pin 0.8.1 if you want the block.

## What you will see

### The result line

After a reply that lost the cache, a short line:

    CGUARD 13:05 48k rebilled, pause 12 min — "Refactor the parser"

- `13:05`: the time, on the clock of the machine running Hermes.
- `48k rebilled`: tokens not read from the cache, so billed at full price. After a change of the request, this includes your new message.
- The end says why: `pause 12 min`, `tools changed`, `system changed`, `reasoning changed`, `messages changed`, `Hermes compacted`, `model changed`, `context changed`, or `unexplained`. [Each cause](docs/guide.md#the-causes).
- The chat it is about: its title, cut to 40 characters. A chat with no title yet shows its ID instead: whole for a terminal chat (`20261212_202250_0a0701`), `local-` and 8 characters for a Desktop chat (`local-bcbd1d3d`).

- Where: the CLI shows it as a dim line at the top of the reply, the TUI in its status bar (which may cut the chat name), the Desktop app as a toast at the bottom right that stays until you close it, the Web UI as a notification, Telegram as a separate message.

A reply that kept the cache shows nothing. The lines never reach the model.

### The tables

`/cacheguard` adds up the tokens rebilled in the last 30 days, by cause. [Columns and causes](docs/guide.md#the-tables).

`/cacheguard report` writes a page (`report.html` in the `cacheguard` folder of your Hermes home). In Hermes Desktop it opens in the panel beside the chat; in the CLI, the TUI, the web UI and the chat apps the command prints a `file://` link to the page, which most terminals let you click. The panel needs two things, granted once: the plugin's desktop half (`desktop/plugin.js`; the desktop app copies it to `desktop-plugins/cacheguard/`, turn it on in Capabilities ▸ Plugins) and the `conversation.cards` permission, asked when you install the plugin (`hermes plugins capabilities cacheguard` shows whether it is granted). Without them Desktop shows the link. It works offline, in light and dark, in your own time zone. A bar at the top (sticky) names the page and holds three switches: **View** (Simple or Detailed), **Last** (24 h, 3 days, 7 days) and **Show** (dollars at API price, dollars really paid, tokens). The page remembers your choices.

**Simple** is the default, one rolling window at a time: what the cache loss cost, the same window before with the change (shown only when the journal holds that whole window, and no percentage when the earlier amount is under $0.10), the 3 costliest causes with what to change, then the 15 costliest losses with their time, model and cause.

**Detailed** is the whole picture of the last 30 days: the cards for the last 7 days, the last 3 hours minute by minute, every call over time, every day by model and cause (a bar per day or per 6 hours), the same week by week (so a fix shows as a row fading), the costliest losses with their chat title, and how often the cache was lost after a pause, per model. Each section can be hidden. The pause table of the Detailed view looks like this:

    model                   1-6m  6-21m  21-41m  41-61m  61-91m  91-121m  >2h01  keep it under
    openai-codex/gpt-6-sol  0/14   2/17     2/4       —       —        —      —      16m

- **`keep it under`**: the longest pause up to which at most 1 call in 10 lost the cache, on your calls: a measured estimate of how long this model's cache lasts. Answer within that time and the cache is kept 9 times in 10. `+` after it: it stayed at or under 1 in 10 up to the longest pauses measured, so the cache may last longer. `none`: even short pauses lose more. `—`: fewer than 20 measured pauses.
- `2/17`: 2 of 17 calls lost the cache. `—`: no call.
- Prices are an estimate: today's list price from Hermes, not what you paid. The switch shows them at API price, paid only, or in tokens. A chat on an Anthropic account counts as a subscription (the page assumes a Claude plan, not an API key), as does a route Hermes marks as included in a plan (Codex, priced at the API price of the same model): their losses are never money paid. A model with no known price shows tokens instead.

When a large chat's cache is gone, it is often cheaper to type `/new` and ask the new chat to read back the old session by its ID. [How to make caches last](docs/guide.md#get-more-from-your-cache).

## Settings

One setting. Change it with `/cacheguard set mode log` (back: `/cacheguard set mode on`).

| Name | Values | Default | Meaning |
|---|---|---|---|
| `mode` | `log`, `on` | `on` | `log`: record every call, show nothing. `on`: also show the result line |

Or in `config.yaml`: [docs/config-example.yaml](docs/config-example.yaml).

## Commands

| Command | What it does |
|---|---|
| `/cacheguard` | The settings and the tokens rebilled by cause, for every model |
| `/cacheguard all` | The same as plain `/cacheguard` (every model) |
| `/cacheguard report` | Write the report page (Simple: the last 24 h / 3 days / 7 days with the causes and the costliest losses; Detailed: cards, charts, pause table) and print a link to it |
| `/cacheguard <model>` | Only models whose name contains the text |
| `/cacheguard set <name> <value>` | Change a setting |
| `/cacheguard reset` | Delete cacheguard's stats and chat tracking (your chats and settings stay) |
| `/cacheguard help` | This list |

## Scope

- Works in: the terminal (CLI, TUI), the desktop app, the gateway (Telegram and other messaging apps).
- Tested: CLI, TUI, desktop app and Telegram. Web UI, editor (ACP) and other gateway platforms should work but are not tested.
- Left alone: anything that runs without you (cron, kanban, subagents, the curator, API server, webhooks).
- Runs with no screen (`hermes chat -q`, `-Q`) have no live chat to show the line in: nothing appears.
- If the plugin fails at any point, your message is still sent.

## What it reads and writes

- **No network, no subprocess, no model call.** cacheguard only reads what Hermes passes to it, and the report page reads Hermes' own stats file (below).
- **Reads, in memory:** every message of each request, to hash the tools, the system prompt, the reasoning settings and each message (only hashes and lengths are kept), and to remove the `BLOCKED` replies older versions left in your chats from what the model receives ([why](docs/guide.md#what-the-model-sees)).
- **Reads `config.yaml`:** its own settings.
- **Reads `<hermes home>/state.db`, read-only, when the report runs or a line is shown:** how many messages went out each day and the tokens of each chat, for the days before cacheguard counted them itself, and the chat titles of the costliest losses; and the title of the one chat a result line is about, when the line is shown. Approximate for the counts: it also counts background work. A missing or changed file means no usage or no chat titles (the chat ID instead), never an error.
- **Writes `<hermes home>/cacheguard/`:** a journal of token counts per call, a counter of calls and prompt tokens per day and model (`usage.json`, so the report can read the losses against how much you used Hermes), one small file per chat (hashes and counts), and two small marker files (`.lock`, `old_settings_told`). It also reads a `blocked.json` that an older version left (hashes of its `BLOCKED` replies); it never writes that file now. It writes `config.yaml` only for `/cacheguard set`.
- **No message text is stored or logged.** Only counts, times, model and provider names, provider addresses (host and port) and hashes. The journal rows carry the chat's session ID; a chat's own small file is named after it.
- **In the repo, not in the plugin:** `scripts/` and `.github/` hold the daily compatibility check. It runs on GitHub only, never in your Hermes.

## Turn off or remove

- Turn off: `hermes plugins disable cacheguard` (back on: `hermes plugins enable cacheguard`). If a gateway runs, [restart it](#restart-the-gateway) after.
- Keep recording but show nothing: `/cacheguard set mode log`.
- In a chat that holds a BLOCKED reply from an older version, turning the plugin off or on may make the next call lose the cache once ([why](docs/guide.md#what-the-model-sees)).

To remove it:

    hermes plugins remove cacheguard
    rm -r ~/.hermes/cacheguard     # another profile: <hermes home>/cacheguard

The `rm` line deletes the stats. Your settings stay in `config.yaml` until you delete them.

## More

The [guide](docs/guide.md) has the details: causes, tables, health notices, old settings.

## License

MIT

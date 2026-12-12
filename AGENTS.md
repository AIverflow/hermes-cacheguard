# AGENTS.md

Hermes plugin that, after each reply that lost the provider cache, shows the tokens rebilled and why. Docs: `README.md`, `docs/guide.md`.

## Layout
- `__init__.py`: `register(ctx)`. Imports the modules below (Hermes loads the folder as a package).
- `config.py` (settings, paths, platform check, `_CTX`), `storage.py` (session files, observations journal), `measure.py` (observations, verdicts, cause and pause tables), `guard.py` (middleware, result line, history cleaning), `confirm.py` (the clock shown in the lines), `commands.py` (`/cacheguard`), `report.py` (`/cacheguard report` page and pause table), `health.py` (Hermes symbol checks).
- Each name has one home module; other modules read it as `module.name` (never `from .x import name`), so a test patch on the home module reaches every caller. Rebound globals are set as `module.name = ...`. A local variable must not be named like a module (`config`, `guard`...): it would hide the module.
- `plugin.yaml`: manifest, includes `tested_hermes`.
- `desktop/plugin.js`: the plugin's desktop half (plain ESM, loaded uncompiled by the Hermes desktop app). It claims the `cacheguard` directive of the card `/cacheguard report` posts on a desktop chat (`ctx.post_card`, capability `conversation.cards`; a command's reply is plain text on Desktop, a directive there is never claimed), opens that page in the panel beside the chat and leaves one short note. Imports only `@hermes/plugin-sdk`, `react`, `react/jsx-runtime`; UI is `jsx()` calls, no JSX, no build. The app copies it to `desktop-plugins/cacheguard/` and it stays off until the user turns it on once in Capabilities ▸ Plugins.
- `tests/`: pytest, one `test_<module>.py` per plugin module (`test_register.py` for `__init__.py`); `test_gateway_contract.py` and `test_e2e_*.py` are live checks; `test_hermes_compat.py` tests `scripts/hermes_compat.py`. `conftest.py` holds the fakes and shared helpers. `env.plugin` is a view over the package and its modules: reading finds the name anywhere, `monkeypatch.setattr(env.plugin, "_x", ...)` writes to the module that holds it.

## Commands
- Tests: `python3 -m pytest -q` (must stay green).
- Live tests (`-m e2e`) run a real Hermes against a local fake provider (no cost). They are slow: run them only when asked.
- No pip installs into the project.

## Rules the code must keep
- **Any plugin error → the message is sent.** Never raise into a hook or middleware.
- **Nothing is ever stopped**: no hook or middleware holds a message back or answers for the provider. A model or provider change is only measured; it shows as the cause `model changed`.
- **The model never sees cacheguard's lines**: `llm_request` removes each BLOCKED reply left by 0.8.1 and before, with the message it answered, only when the reply follows a row that holds Hermes's withheld line, or its hash is in `blocked.json` (a provider-change block). A model reply that quotes the BLOCKED text is kept. Other readers of the saved chat (compression, ...) can still see a provider-change block.
- **Never call the provider twice**: the provider call stays outside plugin exception handling.
- Unattended callers (cron, kanban, api_server, auxiliary calls) pass through untouched. One-shot runs (`-Q`, `--oneshot`, `-z`, Bot Chat `-Q` included) show no line; a `-Q` run may still be counted in the stats.
- One setting, the same on every surface: `mode` (`log`: record only, show nothing; `on`: also show the result line). The journal keeps a call after a pause of 1 minute or more, with a changed model or context, or that lost the cache; there is no size threshold. Settings of 0.7.0 (`cli`, `desktop`, `gateway`, ...) are mapped in memory to `mode` (never written to config.yaml) while it is absent. A config.yaml that still holds `block_model_change` is read, that key ignored, with no notice.
- Hermes internals are private and change: `_health()` checks the symbols this plugin relies on. Do not patch or wrap Hermes functions.
- Texts shown to users: short, plain words, no jargon.

## Conventions
- Never switch branches: work on the branch checked out in this folder.
- Match the surrounding style. Change docs together with behavior (README, `docs/guide.md`, help text in `__init__.py`).
- Commits: small, one subject each, imperative.
- No new setting, mode, command, alias, fallback, or default that depends on another setting without the maintainer's explicit OK. `tests/test_config.py` freezes the list of `DEFAULTS` keys and `tests/test_commands.py` the `/cacheguard` sub-commands: a change there must be asked for.
- Do not push, publish or spend provider money without an explicit request.
- Open work is tracked by the maintainer outside the repo. If unsure what is wanted, ask.
- If an `AGENTS.local.md` exists next to this file, read it too: the maintainer's private rules (git-ignored).

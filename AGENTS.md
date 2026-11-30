# AGENTS.md

Hermes plugin that stops a message after a model or provider change (the provider cache is lost) and, after each reply that lost the cache, shows the tokens rebilled and why. Docs: `README.md`, `docs/guide.md`.

## Layout
- `__init__.py`: `register(ctx)`. Imports the modules below (Hermes loads the folder as a package).
- `config.py` (settings, paths, platform check, `_CTX`), `storage.py` (session files, observations journal), `measure.py` (observations, verdicts, cause and pause tables), `guard.py` (middleware, result line, history cleaning), `confirm.py` (block text), `commands.py` (`/cacheguard`), `health.py` (Hermes symbol checks).
- Each name has one home module; other modules read it as `module.name` (never `from .x import name`), so a test patch on the home module reaches every caller. Rebound globals are set as `module.name = ...`. A local variable must not be named like a module (`config`, `guard`...): it would hide the module.
- `plugin.yaml`: manifest, includes `tested_hermes`.
- `tests/`: pytest, one `test_<module>.py` per plugin module (`test_register.py` for `__init__.py`); `test_report.py` covers the `/cacheguard` table, `test_gateway_contract.py` and `test_e2e_*.py` are live checks; `test_hermes_compat.py` tests `scripts/hermes_compat.py`. `conftest.py` holds the fakes and shared helpers. `env.plugin` is a view over the package and its modules: reading finds the name anywhere, `monkeypatch.setattr(env.plugin, "_x", ...)` writes to the module that holds it.

## Commands
- Tests: `python3 -m pytest -q` (must stay green).
- Live tests (`-m e2e`) run a real Hermes against a local fake provider (no cost). They are slow: run them only when asked.
- No pip installs into the project.

## Rules the code must keep
- **Any plugin error → the message is sent.** Never raise into a hook or middleware.
- **Block after a model change = the `pre_llm_call` hook returns `{"action": "block", "message": ...}`**: the message is not sent and the reply starts with `[CACHEGUARD] BLOCKED · `. The user sends it with `/retry` or by sending the same text again; that one resend passes without a new check.
- **Block after a provider change = the `llm_execution` middleware returns a stand-in reply with no usage** instead of calling `next_call`: only on the first call of a turn that passed `pre_llm_call`, and once per change. Same resend, image and no-screen rules. No size floor: any chat with a measured prompt can be blocked. Hermes does not say whether it or the user changed the provider: a change to or from the provider and model of a fallback chain entry or of the voice model is sent (a voice entry with no model: the whole provider). Model names are compared loosely and through Hermes' normalizer. In doubt, send. The typed message stays in Hermes history.
- **The model never sees cacheguard's lines**: `llm_request` removes each BLOCKED reply and the message it answered, only when the reply follows a row that holds Hermes's withheld line, or its hash is in `blocked.json` (provider change). A model reply that quotes the BLOCKED text is kept. Other readers of the saved chat (compression, ...) can still see a provider-change block.
- **A message with an image is never blocked** (`/retry` refuses media).
- **No screen to read a reply** (`chat -q`) → never blocked. `-Q`, `--oneshot` and `-z` runs are never blocked and show no line (a `-Q` run may still be counted in the stats).
- **Never call the provider twice**: the provider call stays outside plugin exception handling.
- Unattended callers (cron, kanban, api_server, auxiliary calls) pass through untouched. One-shot runs (`-Q`, Bot Chat `-Q` included): see the rule above.
- Two settings, the same on every surface: `mode` (`log`: record only, show nothing, never block; `on`: also show the result line and block) and `block_model_change` (`on`/`off`, default `on`). The journal keeps a call after a pause of 1 minute or more, with a changed model or context, or that lost the cache; there is no size threshold. Settings of 0.7.0 (`cli`, `desktop`, `gateway`, ...) are mapped in memory to these two (never written to config.yaml) while the new keys are absent.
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

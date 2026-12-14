# Changelog

Versions follow [Semantic Versioning](https://semver.org). Before 1.0, a minor version may change defaults.

## 0.5.0 (2026-12-14)

### Before you update

- The bot's tools have new names, so they no longer clash with other vault plugins: `notes_search`, `notes_read`,
  `notes_create`, `notes_edit`, `notes_move` and `notes_delete`. If your own instructions to the bot name the old
  `vault_...` tools, change them.
- In the log, `vault_search`, `vault_read_hidden` and `vault_write` are now `notes_search`, `notes_read_hidden` and
  `notes_write`. Update any saved searches and dashboards.
- The sync job is now `hermes-notekeeper-sync` (it was `vault-sync`), and its optional settings file is
  `/etc/hermes-notekeeper-sync.env`. The old job keeps working with this version. To switch, run the new
  [install script](docs/INSTALL.md#update), which replaces it and keeps your own overrides.
- Settings keep their names.

### Added

- The install guide has every step by hand, and the quick install is in the README.
- [SECURITY.md](SECURITY.md#isolate-your-bot) explains how to isolate a bot from sensitive files on your server.

### Changed

- The install script updates git hooks that came from an older version.
- `write_max_destructive_per_session`, the old name of `write_max_destructive_per_day`, is no longer read.

## 0.4.1 (2026-12-13)

### Added

- `write_author_email` sets the email on the bot's commits.
- `vault_write` lines in the log have a `turn_id`, like the other steps of a turn.
- The install guide explains how to [keep writing safe](docs/INSTALL.md#keep-writing-safe).

### Changed

- The bot can't write while a setting that controls writing has a value that can't be used. Before, the default was
  used: a mistake in `write_protected` left only `AGENTS.md` protected.
- The log address is read through Hermes instead of straight from the bot's `.env`. It is looked up on the bot's
  first message, so a missing address is now reported then and not at startup.

### Fixed

- The bot's commits used `<name>-bot@users.noreply.github.com`, an address that can belong to a stranger, and GitHub
  then credits the commits to them. They now use an address nobody can own. Earlier commits keep the old one.
- The guide for sending logs now uses the `OTEL_EXPORTER_OTLP_LOGS_` names. Other parts of Hermes can pick up the
  general `OTEL_EXPORTER_OTLP_ENDPOINT`, and may send whole conversations there. If you set it only for this
  plugin, rename it.

## 0.4.0 (2026-12-13)

First public release.

### Before you update

- The plugin was called `vault-memory` before this version. Its settings are now under
  `plugins.entries.hermes-notekeeper.settings`, its log is `logs/hermes-notekeeper.jsonl`, and its toolsets are
  `notekeeper` and `notekeeper_write`.
- Hermes Agent 1.0.2 or newer is required.
- Some defaults changed. If you relied on one, set it yourself:
  - `vault_path` is now `~/vault`.
  - `exclude_auto_inject` is now empty.
  - `recall_k` is 6 (was 4), `max_inject_chars` is 7500 (was 6000), `max_unanchored` is 4 (was 0) and
    `recall_budget_s` is 4.0 (was 2.0). These are the settings of the last
    [eval](docs/EVAL.md) run.
- Logs are sent with OpenTelemetry instead of straight to OpenObserve, and only when `send_logs` is on. The
  `OO_*` variables and `oo_stream` are gone. OpenObserve takes OpenTelemetry logs, so you can keep using it: see
  [Configuration](docs/CONFIGURATION.md#send-the-log-to-an-opentelemetry-endpoint).
- The write tools refuse to work in a clone that holds changes its repository doesn't have.

### Added

- `vault_read` can continue a long note from a given line.
- `vault_description`: tell the bot what your vault holds, so it knows when to search it.
- `log_tool_args`: log only the size of tool arguments.
- A warning in the Hermes log when a setting can't be used or the vault folder is missing.
- Moves also update links in tables, relative links and links with unusual display text.
- `deploy/install.sh` sets up the search daemon, the sync job and the git hooks on a Linux server.
- `send_logs`: send the log to any OpenTelemetry endpoint.
- Guides for installing, settings and the eval.

### Fixed

- Writing could erase work that existed only in the clone, if `vault_path` pointed at a folder someone edits.
- An excerpt could leave out the very line that matched, or be empty for a note with long paragraphs.
- After `/retry` or `/undo`, notes that were removed with the undone messages were not added again.
- Follow-up messages on one topic pulled in weaker and weaker matches.
- Misspelled or missing fields in an edit were ignored, which could delete text or report a save that
  changed nothing.
- A quoted property name was added a second time instead of being changed.
- A move could point a link at the wrong note when two notes ended with the same path.
- Two bots' processes could each use up the full 24-hour limit on moves and deletes.
- Saving a note in a folder the vault ignores left the note behind in the clone.
- Renaming a note by upper and lower case only failed on macOS.
- Commit signing or global git hooks on the server could block every save.
- When the repository refused a change, the reason was lost, and local disk errors were blamed on the key.
- Secrets inside nested tool arguments could reach the log.
- If secrets couldn't be removed from tool arguments, they were logged as they were.
- Searches went through a system proxy if one was set, although the search server is local.
- The plugin failed to load on Windows.

## 0.3.0 and 0.2.0

- Write tools: create, edit, move and delete notes, each saved as one commit.
- Protected notes, secret checks and a 24-hour limit on moves, deletes and emptying edits.
- `max_unanchored` and `eval_hide`.

## 0.1.0

- Automatic recall, `vault_search` and `vault_read`, with qmd search and a keyword fallback.

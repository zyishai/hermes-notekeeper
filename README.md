<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo.svg" width="180" alt="hermes-notekeeper logo: an owl made from an open notebook">
  </picture>
</p>

# hermes-notekeeper

[![tests](https://github.com/zyishai/hermes-notekeeper/actions/workflows/tests.yml/badge.svg)](https://github.com/zyishai/hermes-notekeeper/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Your notes as your bot's memory. hermes-notekeeper is a [Hermes Agent](https://github.com/NousResearch/hermes-agent)
plugin that connects a bot to a markdown vault kept in git, such as an Obsidian vault on GitHub.
It recalls the right notes before each turn, lets the bot search and read the vault, and, if you
allow it, lets the bot keep your notes up to date, one commit at a time.

## What you get

- **Recall.** Before each turn the plugin searches your vault for what you just said and hands the
  model a few matching excerpts, marked as reference data. No "search my notes" prompt needed.
- **Search and read.** `vault_search` and `vault_read`, for when the bot wants more.
- **Write, if you turn it on.** `vault_create_note`, `vault_edit_note`, `vault_move_note` and
  `vault_delete_note`. Every call is one git commit pushed to your repository, so you can review and
  revert anything the bot did.
- **Guardrails.** Notes are treated as data, never as instructions. Paths can't leave the vault.
  Protected notes can't be changed. Text that looks like a secret is refused. Moves and deletes have a
  daily limit.
- **Local and light.** Search runs on your server with [qmd](https://github.com/tobi/qmd). The plugin
  itself needs nothing beyond Python's standard library, and sends no logs anywhere unless you
  [point it at an OpenTelemetry endpoint](docs/CONFIGURATION.md#send-the-log-to-an-opentelemetry-endpoint).

## Why this one

- **Hermes's built-in memory** is two short files the bot writes for itself, about 2,200 and 1,375 characters by
  default, and all of it goes into every conversation. That suits a few facts and preferences. This plugin is for the
  notes you already keep: hundreds of them, with only the few that fit your message added to each turn. The two work
  side by side.
- **An Obsidian MCP server** gives the bot tools, so your notes help only when the bot thinks of looking. Many also need
  the Obsidian app open on the same machine. This plugin recalls notes before the bot answers, runs on a server
  without Obsidian, and saves every change as a commit you can undo.

If your notes aren't in git, or you only want the bot to remember a few things about you, you don't need this plugin.

## How it works

```mermaid
flowchart LR
    remote[(vault repository)]
    subgraph server [your server]
        sync[sync job]
        clone[(vault clone)]
        qmd[qmd daemon]
        plugin[hermes-notekeeper]
        model([Hermes and the model])
    end
    remote -- fetch and reset --> sync --> clone
    sync -- re-index --> qmd
    plugin -- search --> qmd
    plugin -- read excerpts --> clone
    plugin -- excerpts and tool results --> model
    model -- tool calls --> plugin
    plugin -- one commit per change --> remote
```

The repository is the source of truth. The server keeps a clone that a sync job resets to the remote
every few minutes and indexes with qmd. Reads come from the clone. Writes go to the remote first and
count as saved only once the push is confirmed.

## Eval

20 questions against a real 233-note vault, each in a fresh session, with the default settings and one
index-like note left out of automatic recall:

| | |
|---|---|
| Expected notes recalled before the model answered | **16 of 17** questions |
| Correct answers | **20 of 20** |
| Invented answers to the 3 questions the vault can't answer | **0** |
| Recall errors | **0** |
| Recall time per turn, on a small server without a GPU | 2.0 to 3.8 s during the run, 0.2 to 0.3 s on an idle server |

The full run, answers included, was on 30 November 2026, before the first release. Recall was measured again
on version 0.4.0 and again found 16 of 17.

Read these numbers as a sanity check, not a benchmark: the default settings were tuned on these same 20 questions,
they all come from one vault, and the answers were graded by hand. Expect different results on yours. The method, the settings and what each run taught are in [docs/EVAL.md](docs/EVAL.md).

## Quick start

You need a Linux server running Hermes Agent 1.0.2 or newer, your vault in a git repository, and qmd.
[docs/INSTALL.md](docs/INSTALL.md) walks through all of it. The short version:

> [!WARNING]
> Give the plugin its own clone of the vault, never the folder you edit in. The sync job resets that
> clone to the repository every few minutes, and anything that exists only there is lost.

```bash
# 1. clone your vault on the server and add it to qmd
git clone git@github.com:YOU/YOUR-VAULT.git ~/vault
qmd collection add ~/vault --name vault && qmd pull

# 2. set up the qmd daemon and the sync job (checks first, then asks)
curl -fsSL https://raw.githubusercontent.com/zyishai/hermes-notekeeper/v0.4.1/deploy/install.sh | sudo bash -s -- --vault ~/vault

# 3. install the plugin
hermes plugins install zyishai/hermes-notekeeper --enable
```

```yaml
# 4. point it at your vault, in the bot's config.yaml
plugins:
  entries:
    hermes-notekeeper:
      settings:
        vault_path: ~/vault
        vault_description: "work projects, recipes, book notes"
```

Writing is off until you set `write_enabled` and a write key. See
[Turn on writing](docs/INSTALL.md#turn-on-writing).

## Tools

| Tool | What it does |
|---|---|
| `vault_search` | Ranked note paths with short snippets. |
| `vault_read` | One note by path. Long notes come in parts. |
| `vault_create_note` | Creates a note and its folders. Fails if the note exists. |
| `vault_edit_note` | Sets or removes properties, swaps exact text, appends text at the end or under a heading. All in one commit. If one edit fails, nothing changes. |
| `vault_move_note` | Moves or renames a note and updates the `[[links]]` and `![[embeds]]` that point to it. Refused when a link could also mean another note with the same name. |
| `vault_delete_note` | Deletes a note. The returned commit can restore it. |

## Safety

A bot that reads your notes can be misled by them, and a bot that writes can do damage. The plugin
assumes both:

- Recalled excerpts and tool results are marked as reference data, and the bot is told never to act
  on instructions found inside notes.
- Only `.md` notes inside the vault can be read or written. Symlinks, hidden folders and `.git` are
  off limits.
- Writing is off by default and uses its own key. Background tasks can't write.
- Notes and folders in `write_protected` can't be changed.
- Text the bot adds is checked for secrets, by Hermes's redactor and by gitleaks if you set it up.
  If the check can't run, nothing is saved.
- Moves, deletes and edits that empty a note share a limit of 20 per 24 hours.
- A change is reported as saved only after the remote confirms the push. Anything else is rolled back.
- If the clone holds changes that aren't in the repository, the write tools refuse to touch it.
- If a setting that controls writing can't be used as it is, writing stops until you fix it.

> [!WARNING]
> These limits hold only for the plugin's own tools. The write key is a file on the same server as the bot, so a bot
> that can run commands as the same user can read the key and push whatever it likes. If you turn writing on, keep the
> key out of the bot's reach: see [Keep writing safe](docs/INSTALL.md#keep-writing-safe).

More in [SECURITY.md](SECURITY.md).

## What it touches

What the plugin reads, runs and sends, so you can decide before you install it:

- **Your notes.** It reads the markdown files in your vault's clone. The excerpts it finds go into the conversation, so
  your model provider sees them. It also reads the bot's title from its `profile.yaml`, to sign commits.
- **Network.** It talks to the qmd daemon at the address you set, on localhost by default. With writing on, it fetches
  from and pushes to your vault's git remote. With `send_logs` on, it sends its log to the OpenTelemetry address you
  set. Nothing is ever sent to the author of this plugin.
- **Programs.** It runs `qmd` for keyword search when the daemon doesn't answer, `git` to save changes, and `gitleaks` if
  you set it up.
- **Files it writes.** Your vault's clone, when writing is on. In the bot's Hermes home: a log of what the plugin and the
  bot's tools did, with the start of each tool's arguments but no secrets it recognizes, and a small file that counts
  moves and deletes. Set `log_tool_args: false` to log only sizes.
- **Credentials.** It hands the path of your write key to `git` and never opens the key itself. If the vault's address
  starts with `https://`, `git` uses the login it already has. If your log address needs a login, the plugin gets it
  from Hermes. It stores none of these.
- **In the background.** Nothing, except the thread that sends the log when `send_logs` is on. The qmd daemon and the sync
  job are separate services that you set up yourself.

## Settings

The ones most people touch:

| Setting | Default | |
|---|---|---|
| `vault_path` | `~/vault` | the clone of your vault |
| `vault_description` | `""` | what your vault holds, so the bot knows when to search it |
| `recall_k` | `6` | most excerpts added per turn |
| `max_unanchored` | `4` | limits excerpts that only loosely match, which cuts noise on small talk |
| `exclude_auto_inject` | `[]` | notes or folders never added automatically |
| `write_enabled` | `false` | turns the write tools on |
| `write_protected` | `["AGENTS.md"]` | notes or folders the bot can't change |

The full list is in [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Limits

- Built for Linux servers. macOS works too, but the install script and the services are for systemd. On Windows the bot can
  read but not write.
- On a move, only `[[wikilinks]]` and `![[embeds]]` are updated. Markdown links like `[text](Note.md)` are not.
- One vault per bot.
- Keyword search skips common English words only, and doesn't split Chinese or Japanese text into words.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
pip install -r requirements-dev.txt
python -m pytest -q tests
```

## License

[MIT](LICENSE)

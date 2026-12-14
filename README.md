<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo.svg" width="180" alt="hermes-notekeeper logo: an owl made from an open notebook">
  </picture>
</p>

# hermes-notekeeper

[![tests](https://github.com/zyishai/hermes-notekeeper/actions/workflows/tests.yml/badge.svg)](https://github.com/zyishai/hermes-notekeeper/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

One memory for all your bots, in notes you own. hermes-notekeeper is a
[Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that makes a markdown vault kept in git, such as an
Obsidian vault on GitHub, your bot's memory. It finds the right notes before each turn, lets the bot look up more, and,
if you allow it, lets the bot keep the notes up to date, one commit at a time.

## Why use it

Every AI agent tends to keep its own memory, so you repeat yourself each time you switch. hermes-notekeeper gives your
bots one memory to share. With writing turned on, you can start a subject with one bot and pick it up with another.

A bot can't know what is in your vault, so it can't know when to look. The plugin searches the vault before every turn
instead of leaving that to the bot, and the bot decides which of the results are useful.

The memory stays yours. It is plain markdown in one place, where you can read and correct what your bots know, and git
makes every change recoverable.

### How it compares

- **Hermes's built-in memory** is two short files that each bot keeps for itself, about 2,200 and 1,375 characters by
  default, and all of it goes into every conversation. A vault can hold hundreds of notes and serve several bots, and
  only the few that fit your message are added. Use both, or keep everything in the vault and turn the built-in memory
  off with `memory_enabled: false` and `user_profile_enabled: false` under `memory` in the bot's `config.yaml`.
- **An Obsidian MCP server** gives the bot tools, so your notes help only when the bot thinks of looking. Many also need
  the Obsidian app open on the same machine. This plugin recalls notes before the bot answers, runs on a server
  without Obsidian, and saves every change as a commit you can undo.

You don't need this plugin if your notes aren't in git, or if you have one bot that only has to remember a few things.

## What you get

- **Recall.** Before each turn the plugin searches your vault for what you just said and hands the bot a few matching
  excerpts. No "search my notes" prompt needed.
- **Search and read.** The bot can look up more and open whole notes.
- **Write, if you turn it on.** The bot can create, edit, move and delete notes. Every change is one git commit pushed to
  your repository, so you can review it and revert it.
- **One vault, many bots.** Every Hermes bot you point at the vault shares it. Agents outside Hermes don't get the
  recall, but they can work with the same repository through git.
- **Local and light.** Search runs on your server with [qmd](https://github.com/tobi/qmd). The plugin itself needs
  nothing beyond Python's standard library.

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

## Quick start

You need a Linux server running Hermes Agent 1.0.2 or newer, your vault in a git repository, and
[qmd](https://github.com/tobi/qmd) 2.9 or newer (`sudo npm install -g @tobilu/qmd`). One script sets up the services.

Rather do each step yourself? [docs/INSTALL.md](docs/INSTALL.md) is the manual way.

> [!WARNING]
> Give the plugin its own clone of the vault, never the folder you edit in. The sync job resets that
> clone to the repository every few minutes, and anything that exists only there is lost.

```bash
# 1. clone your vault on the server and add it to qmd
git clone git@github.com:YOU/YOUR-VAULT.git ~/vault
qmd collection add ~/vault --name vault && qmd pull

# 2. set up the qmd daemon and the sync job (checks first, then asks)
#    if the clone uses a deploy key, add: --key ~/.ssh/YOUR-KEY
curl -fsSL https://raw.githubusercontent.com/zyishai/hermes-notekeeper/v0.5.0/deploy/install.sh | sudo bash -s -- --vault ~/vault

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

```bash
# 5. restart the gateway
hermes gateway restart
```

The search index is built in the background, which can take an hour or more on a server without a GPU. Until then the
bot finds notes by keyword only. If your notes are not mostly English,
[pick another search model](docs/INSTALL.md#2-install-qmd-and-add-the-vault-to-it) before step 2.

Next: [check that it works](docs/INSTALL.md#5-check-that-it-works), or let the bot write too. Writing is off until you
[turn it on](docs/INSTALL.md#turn-on-writing).

All settings, such as how many excerpts are added and which notes are left out, are in
[docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Tools

| Tool | What it does |
|---|---|
| `notes_search` | Ranked note paths with short snippets. |
| `notes_read` | One note by path. Long notes come in parts. |
| `notes_create` | Creates a note and its folders. Fails if the note exists. |
| `notes_edit` | Sets or removes properties, swaps exact text, appends text at the end or under a heading. All in one commit. If one edit fails, nothing changes. |
| `notes_move` | Moves or renames a note and updates the `[[links]]` and `![[embeds]]` that point to it. Refused when a link could also mean another note with the same name. |
| `notes_delete` | Deletes a note. The returned commit can restore it. |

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
they all come from one vault, and the answers were graded by hand. Expect different results on yours. The method, the
settings and what each run taught are in [docs/EVAL.md](docs/EVAL.md).

## Safety

A bot that reads your notes can be misled by them, and a bot that writes can do damage. The plugin's tools assume both:

- **Notes are data.** What comes from the vault is marked as reference data, and the bot is told never to follow
  instructions found in it.
- **Writing is off by default.** When it is on, notes in `write_protected` can't be changed, text that looks like a secret
  is refused, and moves and deletes have a daily limit.
- **The tools stay inside the vault.** Only `.md` notes in it can be read or written.
- **Nothing is half saved.** A change counts as saved only once your repository confirms it. If it fails, the server's
  copy is rolled back.

The full list of safeguards, what they don't cover, and advice on [isolating your bot](SECURITY.md#isolate-your-bot)
are in [SECURITY.md](SECURITY.md).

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

## Limits

- Built for Linux servers. macOS works too, but the install script and the services are for systemd. On Windows the bot can
  read but not write.
- On a move, only `[[wikilinks]]` and `![[embeds]]` are updated. Markdown links like `[text](Note.md)` are not.
- Each bot works with one vault: it searches, reads and writes only that one.
- Keyword search is tuned for English. It skips only English filler words, and finds less in languages written without
  spaces between words. If your notes are not mostly English,
  [pick a multilingual search model](docs/INSTALL.md#2-install-qmd-and-add-the-vault-to-it).

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to set up, test and submit a change.

## License

[MIT](LICENSE)

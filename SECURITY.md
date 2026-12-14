# Security

## Reporting a vulnerability

Please report security problems privately:
[open a private security advisory](https://github.com/zyishai/hermes-notekeeper/security/advisories/new)
(repository **Security** tab, **Report a vulnerability**). Don't open a public issue for them.

Include what you found, how to reproduce it, and which version you tested. You should get a first
answer within a week. Fixes go into the latest release; older versions are not patched.

## What the plugin protects against

hermes-notekeeper gives a language model tools over a private notes vault, so it assumes the model can be
misled by text it reads (in a note, a web page, a message). The safeguards:

- **Notes are data.** Recalled excerpts and tool results are marked as reference data, and text
  that tries to close or fake that marker is neutralized.
- **Paths stay inside the vault.** Only `.md` notes are read or written. Paths that leave the vault,
  go through symlinks or hidden folders (such as `.git`), or clash with an existing name by case are refused.
- **Writing is off by default** and needs its own key. Notes and folders listed in `write_protected`
  can't be changed by the bot.
- **Secrets stay out.** Text the bot adds is checked by Hermes's redactor, and by gitleaks when
  `write_gitleaks_bin` is set. If the check can't run, nothing is saved.
- **Destructive changes are limited.** Moves, deletes and edits that empty a note share a 24-hour limit.
- **Background tasks can't write.**
- **A broken setting stops writing.** If `vault_path`, `eval_hide` or a `write_*` setting has a value that can't be
  used, nothing is written until you fix it.
- **Every change is one git commit**, so it can be reviewed and reverted.
- **Nothing is half saved.** A change is reported as saved only after the remote confirms the push. If the push fails,
  the clone is rolled back.
- **Your own work is not overwritten.** If the clone holds changes that aren't in the repository, the
  write tools refuse to touch it. The sync job does reset it, so give the plugin its own clone.
- **Logs hold no note text from write calls**, and argument names that look like secrets are redacted.

## What it does not protect against

- What the bot does without the plugin's tools, such as commands it runs on your server. See
  [Isolate your bot](#isolate-your-bot).
- A misled model can still write wrong or unwanted text into notes it is allowed to change. Review the
  vault's commit history, and protect what matters with `write_protected`.
- The plugin keeps a log on the server with search queries, note paths and the start of every tool's
  arguments, with known secrets removed. Set `log_tool_args: false` to log only sizes. The log stays on the
  server: sending it to an OpenTelemetry endpoint is off by default, and needs both `send_logs: true` and an
  address you set. If you turn it on, everything in the log goes there, so pick an endpoint you trust.
- Text refused as a secret is never committed or pushed, but git may keep a copy of it inside the clone's
  `.git` folder until it cleans up unused data.
- The qmd daemon is trusted and should listen on localhost only.

## Isolate your bot

By default, Hermes runs the bot's commands directly on your server, as the same user Hermes runs as. The bot can then
read and change whatever that user can, including Hermes's `.env` and `config.yaml`, your SSH keys and the vault's
clone. This is how Hermes works with or without this plugin, and
[its security policy](https://github.com/NousResearch/hermes-agent/blob/main/SECURITY.md#22-the-boundary-os-level-isolation)
relies on isolation to contain a bot. We recommend it for every bot, and above all for one that can write to your vault:

- **Run the bot's commands in a container.** Set `terminal.backend: docker` in its `config.yaml`. Its file tools then
  work inside the container too. This plugin keeps working, because it runs inside Hermes and not in the container.
- **Keep sensitive files out of the container.** Don't mount your `.ssh` folder, the bot's Hermes home or the vault's
  clone into it. To check, ask the bot to run `ls` on the full path of one of these: it should not find it.
- **Mind MCP servers.** The ones you add still run on the server itself, outside that container. Running all of Hermes
  in its own Docker setup keeps them away from the rest of your server, but not from files you put in that container,
  such as the write key.

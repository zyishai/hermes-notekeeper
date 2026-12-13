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
- **Your own work is not overwritten.** If the clone holds changes that aren't in the repository, the
  write tools refuse to touch it. The sync job does reset it, so give the plugin its own clone.
- **Logs hold no note text from write calls**, and argument names that look like secrets are redacted.

## What it does not protect against

- **A bot that can reach the write key.** The key is a file on the same server as the bot. The safeguards above hold
  only for the plugin's own tools, so a bot that can run commands as the same user can read the key and push to your
  vault without any of them. [Keep writing safe](docs/INSTALL.md#keep-writing-safe) shows how to prevent that.
- A misled model can still write wrong or unwanted text into notes it is allowed to change. Review the
  vault's commit history, and protect what matters with `write_protected`.
- The plugin keeps a log on the server with search queries, note paths and the start of every tool's
  arguments, with known secrets removed. Set `log_tool_args: false` to log only sizes. The log stays on the
  server: sending it to an OpenTelemetry endpoint is off by default, and needs both `send_logs: true` and an
  address you set. If you turn it on, everything in the log goes there, so pick an endpoint you trust.
- Text refused as a secret is never committed or pushed, but git may keep a copy of it inside the clone's
  `.git` folder until it cleans up unused data.
- The qmd daemon is trusted and should listen on localhost only.
- Anyone who can read the bot's Hermes home can read the write key path and the logs.

# Settings

Settings live in the bot's `config.yaml` under `plugins.entries.hermes-notekeeper.settings`:

```yaml
plugins:
  enabled:
    - hermes-notekeeper
  entries:
    hermes-notekeeper:
      settings:
        vault_path: ~/vault
        vault_description: "work projects, recipes, book notes"
```

Anything you leave out uses the default. Values are read as the setting's type, so `"false"`, `off`
and `0` all turn a switch off. A list can also be written as text with commas (`AGENTS.md, Private/`). A
value that can't be used keeps the default, and the Hermes log says so when the gateway starts. If it is
`vault_path`, `eval_hide` or one of the `write_*` settings, the bot also can't write until you fix it, because the
default may allow more than you meant to.

The `write_*` settings are read on every call, so changing them (for example turning writing off)
needs no restart. The others are read when the gateway starts.

## Vault and search

| Setting | Default | What it does |
|---|---|---|
| `vault_path` | `~/vault` | The plugin's own clone of your vault. Never the folder you edit in: the sync job resets it. Must be a full path or start with `~`. |
| `vault_description` | `""` | A few words on what your vault holds, such as `work projects, recipes, book notes`. Added to the `notes_search` description so the bot knows when to look there. |
| `collection` | `vault` | The qmd collection name (`qmd collection add --name`). |
| `daemon_url` | `http://127.0.0.1:8181` | The qmd daemon. Keep it on localhost. |
| `qmd_bin` | `qmd` | The qmd program, used for keyword search when the daemon is down. A full path is safest. |
| `rerank` | `false` | Use qmd's reranker. Much slower without a GPU. |
| `candidate_limit` | `10` | How many results the reranker scores. Only used with `rerank` on. |

## Automatic recall

Before each turn the plugin searches the vault for your message and adds a few matching excerpts.

| Setting | Default | What it does |
|---|---|---|
| `recall_k` | `6` | Most excerpts added per turn. |
| `max_inject_chars` | `7500` | Size limit for the whole block of excerpts. Stay under 10,000. |
| `max_chunk_chars` | `1200` | Size limit for one excerpt. |
| `max_unanchored` | `4` | With the reranker off: the most excerpts allowed from notes that a keyword-only search does not also find. Excerpts from notes it does find always go in. `0` turns the limit off. |
| `recall_budget_s` | `4.0` | Seconds allowed for the search. After that, keyword search is used. |
| `bm25_budget_s` | `1.0` | Seconds allowed for the keyword search used when the daemon doesn't answer. |
| `anchor_budget_s` | `1.0` | Seconds allowed for the extra keyword search behind `max_unanchored`. If it fails, no limit is applied that turn. |
| `min_score_hybrid` | `0.35` | Lowest score an excerpt needs. Only used with `rerank` on. |
| `min_score_bm25` | `0.5` | Lowest score an excerpt needs when keyword search was used. |
| `query_user_chars` | `600` | How much of your message goes into the search. |
| `query_assistant_chars` | `300` | How much of the bot's last reply goes into the search. |
| `exclude_auto_inject` | `[]` | Notes or folders that are never added automatically. The bot can still find them with `notes_search`. |
| `exclude_frontmatter_key` | `auto_inject` | A note with `<key>: false` in its properties is never added automatically. |
| `max_sessions` | `500` | How many conversations are remembered so the same excerpt isn't sent twice. |

The defaults are the settings used in the last run of the [eval](EVAL.md).

## Reading

| Setting | Default | What it does |
|---|---|---|
| `tool_budget_s` | `8.0` | Seconds allowed for a `notes_search` call. |
| `tool_bm25_budget_s` | `2.0` | Seconds allowed for its keyword search fallback. |
| `read_max_bytes` | `40960` | `notes_read` returns at most this much of a note per call, and tells the bot where to read on. |
| `eval_hide` | `[]` | Notes or folders the bot can't find, open or change, as if they were not in the vault. Made for [eval runs](EVAL.md#run-it-on-your-vault), to hide the expected answers from the bot. |

## Writing

Off by default. See [INSTALL.md](INSTALL.md#turn-on-writing) before turning it on.

| Setting | Default | What it does |
|---|---|---|
| `write_enabled` | `false` | Turns the write tools on. |
| `write_ssh_key` | `""` | Path to an SSH key that may push to the vault repository. Required for writing. If the clone's remote is an `https://` address, git's own credentials are used and any path turns writing on. |
| `write_branch` | `main` | The branch the bot commits to. The sync job must follow the same one. |
| `write_author_email` | `bot@hermes-notekeeper.invalid` | The email on the bot's commits. The default belongs to nobody. GitHub credits commits to whoever owns the address, so only use one of yours. |
| `write_protected` | `["AGENTS.md"]` | Notes or folders the bot can't change. Your list replaces the default, so keep `AGENTS.md` in it if you use one. |
| `write_gitleaks_bin` | `""` | Path to gitleaks. When set, every change is scanned before it is committed. |
| `write_max_destructive_per_day` | `20` | Moves, deletes and emptying edits allowed in any 24 hours, across all conversations. `0` means no limit. |
| `write_max_note_bytes` | `400000` | Largest note the bot may save. |
| `write_lock_wait_s` | `30` | Seconds a write waits for a sync that is using the clone. |
| `write_git_timeout_s` | `30` | Seconds allowed for each fetch and push. |
| `write_push_attempts` | `3` | Tries when someone else pushed first. |

## Logging

| Setting | Default | What it does |
|---|---|---|
| `log_path` | `""` | Where the step log goes. Empty means `logs/hermes-notekeeper.jsonl` in the bot's Hermes home. |
| `log_tool_args` | `true` | Log the start of every tool call's arguments, with secrets removed. Turn off to log only their size. |
| `send_logs` | `false` | Also send the log to an OpenTelemetry endpoint. See below. |

The log is one JSON line per step: `recall`, `notes_search`, `notes_write`, `tool`, `api`, `turn_end`
and `compaction`. It holds paths, sizes, timings and the start of tool arguments, which includes what the
bot searches for and the commands it runs with other tools. Values that look like secrets are removed. Text
the bot writes into notes is never logged. A new log file can be read only by the bot's own user.

### Send the log to an OpenTelemetry endpoint

The log stays on your server unless you turn this on. Then each step is also sent as an OpenTelemetry log
record, so it works with an OpenTelemetry Collector and with any tool that takes OpenTelemetry logs over HTTP
in JSON, such as OpenObserve.

1. Set `send_logs: true`.
2. Put the address in the bot's `.env`, using the standard OpenTelemetry names:

   ```bash
   OTEL_EXPORTER_OTLP_LOGS_ENDPOINT=http://127.0.0.1:4318/v1/logs
   # only if your endpoint needs headers; write a space as %20
   OTEL_EXPORTER_OTLP_LOGS_HEADERS=Authorization=Basic%20...
   ```

> [!WARNING]
> Keep the `LOGS_` in these names. The plugin also understands the general `OTEL_EXPORTER_OTLP_ENDPOINT` (it adds
> `/v1/logs`) and `OTEL_EXPORTER_OTLP_HEADERS`, but other parts of Hermes can use those too, and may send whole
> conversations to that address.

gRPC (usually port 4317) is not supported.

Both steps are needed on purpose: the address may already be there for another program, and that alone should
never send your notes' names and searches anywhere. If the endpoint is down, log records are dropped and the
bot carries on. The local log stays complete.

The sync job can report its runs the same way. Put the same `OTEL_` lines in `/etc/hermes-notekeeper-sync.env`, and make
the file readable by root only.

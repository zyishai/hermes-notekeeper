"""Settings for the hermes-notekeeper plugin.

Values come from config.yaml under plugins.entries.hermes-notekeeper.settings.<key>.
Anything not set there uses the default below. No secrets live here: the address
and headers for send_logs are read from environment variables (see otlp.py).
docs/CONFIGURATION.md explains each setting.
"""
import json
import math
import re
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class Config:
    vault_path: str = "~/vault"                    # a dedicated clone, never the folder you edit
    vault_description: str = ""                    # what the vault is about, added to notes_search's description
    collection: str = "vault"                      # name given to `qmd collection add --name`
    daemon_url: str = "http://127.0.0.1:8181"      # qmd mcp --http, localhost only
    qmd_bin: str = "qmd"                           # an absolute path is safer: services often have a short PATH

    # Time budgets (seconds)
    recall_budget_s: float = 4.0                   # automatic recall: hybrid search via daemon
    bm25_budget_s: float = 1.0                     # automatic recall: `qmd search` fallback
    tool_budget_s: float = 8.0                     # notes_search tool: hybrid search
    tool_bm25_budget_s: float = 2.0                # notes_search tool: fallback

    # Search shape
    rerank: bool = False                           # on a CPU-only server: 70-107 s per query, without it under 0.4 s
    candidate_limit: int = 10                      # docs the reranker scores (only used with rerank on)
    recall_k: int = 6                              # max chunks injected per turn
    min_score_hybrid: float = 0.35                 # only applied when rerank is on; with it off, top results go in by rank
    min_score_bm25: float = 0.5
    # Injection floor for rerank OFF. Hybrid scores are then exactly 1/rank (qmd sets score = 1/rrfRank),
    # so a score threshold can't tell a relevant note from filler. Instead: a candidate is "anchored"
    # if a keyword-only (lex) search for the same keywords also returns its note. Anchored candidates
    # always go in; at most this many un-anchored (vector-only) ones do. 0 = no cap.
    max_unanchored: int = 4
    anchor_budget_s: float = 1.0                   # the extra lex-only query; on timeout/error no cap is applied

    # Injection size
    max_inject_chars: int = 7500                   # whole block; Hermes spills >10,000 to disk
    max_chunk_chars: int = 1200
    query_user_chars: int = 600
    query_assistant_chars: int = 300

    # Never auto-injected (still searchable with notes_search). Paths relative to the vault root.
    exclude_auto_inject: list = field(default_factory=list)
    # For evaluation runs: notes (or folders) hidden from auto-recall AND from
    # notes_search / notes_read, as if they were not in the vault. Leave empty normally.
    eval_hide: list = field(default_factory=list)
    # A note whose frontmatter has `<key>: false` is never auto-injected either.
    exclude_frontmatter_key: str = "auto_inject"

    read_max_bytes: int = 40960                    # notes_read returns at most this much per call

    # Writing (the notekeeper_write tools). Refused unless write_enabled is true and
    # write_ssh_key points to a key with write access to the vault repo. Read on every call.
    write_enabled: bool = False
    write_ssh_key: str = ""
    write_branch: str = "main"
    write_author_email: str = "bot@hermes-notekeeper.invalid"    # .invalid can't belong to anyone's GitHub account
    write_lock_wait_s: float = 30.0                # wait while a sync job updates the clone
    write_git_timeout_s: float = 30.0              # each fetch and push
    write_push_attempts: int = 3                   # tries when someone else pushed first
    write_max_note_bytes: int = 400_000
    write_max_destructive_per_day: int = 20        # moves, deletes and emptying edits in any 24 hours; 0 = no limit
    write_protected: list = field(default_factory=lambda: ["AGENTS.md"])  # notes or folders the bot never changes
    write_gitleaks_bin: str = ""                   # gitleaks binary; when set, every change is scanned before commit

    log_path: str = ""                             # default: $HERMES_HOME/logs/hermes-notekeeper.jsonl
    log_tool_args: bool = True                     # log the start of every tool's arguments, redacted; off = only their size
    send_logs: bool = False                        # also send the step log to an OpenTelemetry endpoint (see otlp.py)
    max_sessions: int = 500                        # sessions remembered for dedupe

    unusable = ()                                  # names of settings that were given a value that can't be used

    @property
    def vault(self) -> Path:
        return Path(self.vault_path).expanduser()


FALSE_WORDS = {"false", "no", "off", "0"}
_TRUE = {"true", "yes", "on", "1"}
_FALSE = FALSE_WORDS | {""}

_OLD_NAMES = {"write_max_destructive_per_day": "write_max_destructive_per_session"}

_ZERO_ALLOWED = {"max_unanchored", "write_max_destructive_per_day", "query_assistant_chars", "min_score_hybrid",
                 "min_score_bm25", "write_lock_wait_s"}
_MINIMUM = {"max_inject_chars": 800, "max_chunk_chars": 100}


def _coerce(value, default):
    """`value` as the type of `default`; raises ValueError if it can't be read as one."""
    if isinstance(default, bool):
        text = str(value).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ValueError("not a true/false value")
    if isinstance(default, (int, float)):
        number = float("nan") if isinstance(value, bool) else float(value)
        if not math.isfinite(number) or (isinstance(default, int) and not number.is_integer()):
            raise ValueError("not a whole number" if isinstance(default, int) else "not a number")
        return type(default)(number)
    if isinstance(default, list):
        return _coerce_list(value)
    if isinstance(value, (bool, dict, list)):
        raise ValueError("not text")
    return str(value).strip()


def _coerce_list(value) -> list:
    """A list of names. Text is read as a JSON list or as names separated by commas."""
    if isinstance(value, str):
        value = json.loads(value) if value.lstrip().startswith("[") else value.split(",")
    if not isinstance(value, (list, tuple)):
        raise ValueError("not a list")
    return [name for name in (str(v).strip() for v in value) if name]


def _check(name: str, value) -> None:
    """Raise ValueError for a value the plugin can't work with."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        smallest = _MINIMUM.get(name, 0 if isinstance(value, float) else 1)
        too_small = value < 0 if name in _ZERO_ALLOWED else value < smallest or value == 0
        if too_small:
            raise ValueError("too small")
    if name == "vault_path" and not Path(value).expanduser().is_absolute():
        raise ValueError("not a full path")
    if name == "write_author_email" and not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+", value):
        raise ValueError("not an email address")
    if name == "daemon_url" and not value.startswith(("http://", "https://")):
        raise ValueError("not an http:// address")


def load_config(get=None, warn=None) -> Config:
    """Build a Config; `get(key, default)` is ctx.get_config (None in tests).

    Values are converted to each setting's type, so a quoted "false" turns a switch off.
    A value that can't be used keeps the default and is named in `Config.unusable`, and
    `warn(message)` is told about it.
    """
    cfg = Config()
    if get is None:
        return cfg
    for f in fields(Config):
        try:
            value = get(f.name, None)
            if value is None and f.name in _OLD_NAMES:
                value = get(_OLD_NAMES[f.name], None)
            if value is not None:
                value = _coerce(value, getattr(cfg, f.name))
                _check(f.name, value)
                setattr(cfg, f.name, value)
        except Exception as exc:
            cfg.unusable += (f.name,)
            if warn:
                warn(f"hermes-notekeeper: the setting {f.name} can't be used ({exc}); using the default instead")
    return cfg

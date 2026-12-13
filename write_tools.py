"""The vault write tools: create, edit, move and delete notes.

Every successful call is one commit on the vault's git remote (see gitops). Handlers return
JSON for the model and never raise. Each call logs one `vault_write` event, never note text.
"""
import json
import os
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import fields, replace
from pathlib import Path

from . import notes, vault
from .config import load_config
from .gitops import GitFailed, VaultRepo
from .limits import DailyLimit, LimitReached

TOOLSET = "notekeeper_write"
_SUMMARY_CHARS = 120
_LOGGED_AS_IS = ("path", "new_path", "summary")
_BRIDGE = "tool_call"
_SAVED = "Saved to the vault's git remote. vault_read shows it now; search finds it after the next sync."
_SHRINK_RATIO = 0.2                     # leaving less than this share of a note's largest size counts as a delete
_SCAN_TIMEOUT_S = 20
_LEAKS_FOUND = 3                        # gitleaks exit code for "found a secret"; any other failure is 1 or more
_SCAN_FAILED = "The text couldn't be checked for secrets, so nothing was saved."

_PATH = {"type": "string", "description": "Vault-relative path of the note, e.g. 'Inbox/Idea.md'."}
_SUMMARY = {"type": "string",
            "description": "One short line saying what changed, e.g. 'mark the garden plan as done'. "
                           "It becomes the commit message."}
_PROPERTIES = {"type": "object",
               "description": "Frontmatter properties, e.g. {\"status\": \"done\", \"tags\": [\"garden\"]}. "
                              "Values: text, numbers, true/false, or lists of those."}

CREATE = {
    "name": "vault_create_note",
    "description": (
        "Create a new markdown note in the user's notes vault and save it to the vault's git remote. Missing "
        "folders are created. Fails if a note with that name already exists; change existing notes with vault_edit_note."),
    "parameters": {
        "type": "object",
        "properties": {"path": _PATH,
                       "content": {"type": "string", "description": "Markdown text of the note."},
                       "properties": _PROPERTIES,
                       "summary": _SUMMARY},
        "required": ["path", "content", "summary"],
    },
}

EDIT = {
    "name": "vault_edit_note",
    "description": (
        "Change an existing vault note and save it to the vault's git remote as one commit. Give any of: "
        "properties (frontmatter keys to put under 'set' or list under 'remove'), replace (exact text swaps: "
        "copy old_text from vault_read; each must appear exactly once), append (text added at the end of the "
        "note, or at the end of the section under a heading). They run in that order; if one fails, nothing changes."),
    "parameters": {
        "type": "object",
        "properties": {
            "path": _PATH,
            "properties": {"type": "object", "additionalProperties": False, "properties": {
                "set": _PROPERTIES,
                "remove": {"type": "array", "items": {"type": "string"},
                           "description": "Property names to delete."}}},
            "replace": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "properties": {"old_text": {"type": "string"},
                               "new_text": {"type": "string", "description": "Use \"\" to delete old_text."}},
                "required": ["old_text", "new_text"]}},
            "append": {"type": "object", "additionalProperties": False, "properties": {
                "text": {"type": "string"},
                "heading": {"type": "string", "description": "Optional heading, e.g. 'Log'."}},
                "required": ["text"]},
            "summary": _SUMMARY,
        },
        "required": ["path", "summary"],
    },
}

MOVE = {
    "name": "vault_move_note",
    "description": (
        "Move or rename a vault note and save it to the vault's git remote. [[Links]] and ![[embeds]] pointing to it in other "
        "notes are updated in the same commit. Fails if a note already exists at new_path."),
    "parameters": {
        "type": "object",
        "properties": {"path": _PATH,
                       "new_path": {"type": "string",
                                    "description": "Where the note goes, e.g. 'Archive/Garden plan.md'."},
                       "summary": _SUMMARY},
        "required": ["path", "new_path", "summary"],
    },
}

DELETE = {
    "name": "vault_delete_note",
    "description": (
        "Delete a vault note and save that to the vault's git remote. It stays in the vault's git history and can be "
        "restored from the returned commit."),
    "parameters": {
        "type": "object",
        "properties": {"path": _PATH, "summary": _SUMMARY},
        "required": ["path", "summary"],
    },
}

TOOL_NAMES = frozenset(s["name"] for s in (CREATE, EDIT, MOVE, DELETE))


class Refused(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def bot_identity(hermes_home: Path, profile: str):
    """(name, author name) for commits, from the bot's title in profile.yaml."""
    name = ""
    try:
        data = notes.load_yaml((Path(hermes_home) / "profile.yaml").read_text(encoding="utf-8"))
        name = str(data["ui_meta"]["hermes-bots"]["title"] or "")
    except Exception:
        pass
    name = " ".join(name.split())[:64]
    if not name:
        name = profile.title() if profile and profile not in ("default", "custom") else "Hermes"
    return name, f"{name} (bot)"


def _is_live(name: str) -> bool:
    """True for settings that are read again on every call."""
    return name.startswith("write_")


def broken_write_settings(cfg) -> list:
    """Settings that decide where and what the bot may write, but hold a value that can't be used. Their
    defaults could be looser than what the user meant, so writing waits until they are fixed."""
    return [name for name in cfg.unusable if _is_live(name) or name in ("vault_path", "eval_hide")]


def log_args(tool_name: str, args):
    """Tool arguments for the step log. Write-tool calls, direct or through Hermes's tool_call
    bridge, keep only their path, new_path and summary; every other value becomes its size."""
    if tool_name in TOOL_NAMES:
        return _sized(args)
    if tool_name == _BRIDGE and isinstance(args, dict):
        return _bridged(args)
    return args


def size_of(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return f"[{len(text)} chars]"


def _parsed(value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


def _sized(args):
    parsed = _parsed(args)
    if not isinstance(parsed, dict):
        return size_of(args)
    return {k: v if k in _LOGGED_AS_IS and isinstance(v, str) else size_of(v) for k, v in parsed.items()}


def _bridged(args):
    calls = _parsed(args["calls"]) if "calls" in args else args
    entries = [calls] if isinstance(calls, dict) else calls
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        return size_of(args)
    return {"calls": [{**e, "arguments": _sized(e.get("arguments"))}
                      if str(e.get("name") or "").strip() in TOOL_NAMES else e for e in entries]}


def _error(message: str) -> str:
    return json.dumps({"error": message, "saved": False}, ensure_ascii=False)


def _read(file: Path) -> str:
    try:
        return file.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise notes.EditRejected("this note isn't UTF-8 text, so it can't be edited") from None


def _write(file: Path, text: str, *, new: bool) -> None:
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | (os.O_CREAT | os.O_EXCL if new else os.O_TRUNC)
    with os.fdopen(os.open(file, flags, 0o644), "wb") as fh:
        fh.write(text.encode("utf-8"))


def _notes_in(root: Path):
    """Vault-relative paths of every note, skipping hidden folders and symlinks."""
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            path = Path(folder) / name
            if name.lower().endswith(".md") and not name.startswith(".") and not path.is_symlink():
                yield path.relative_to(root).as_posix()


class Writer:
    def __init__(self, ctx, cfg, emit, hermes_home: Path):
        self.ctx, self.cfg, self.emit, self.hermes_home = ctx, cfg, emit, Path(hermes_home)
        self._daily = DailyLimit(self.hermes_home / "hermes-notekeeper" / "destructive.json")
        self._lock = threading.Lock()
        self._turns = OrderedDict()                  # session -> id of its current turn
        self._sizes = OrderedDict()                  # session -> {note: (largest size seen, size when last counted)}

    def settings(self):
        """The plugin settings with the write_* ones read now, so changing them needs no restart."""
        fresh = load_config(self.ctx.get_config)
        now = replace(self.cfg, **{f.name: getattr(fresh, f.name) for f in fields(fresh) if _is_live(f.name)})
        now.unusable = (*(n for n in self.cfg.unusable if not _is_live(n)), *(n for n in fresh.unusable if _is_live(n)))
        return now

    def begin_turn(self, session: str, turn_id: str) -> None:
        """Remember the conversation's current turn for the log: Hermes tells hooks about it, but not tools."""
        with self._lock:
            self._turns[session] = turn_id
            self._turns.move_to_end(session)
            while len(self._turns) > self.cfg.max_sessions:
                self._turns.popitem(last=False)

    # ---- tool handlers -------------------------------------------------------

    def create(self, args, **kw):
        return self._run("create", args, kw, self._create)

    def edit(self, args, **kw):
        return self._run("edit", args, kw, self._edit)

    def move(self, args, **kw):
        return self._run("move", args, kw, self._move)

    def delete(self, args, **kw):
        return self._run("delete", args, kw, self._delete)

    def _run(self, op, args, kw, work) -> str:
        start = time.monotonic()
        session = str(kw.get("session_id") or kw.get("task_id") or "")
        event = {"event": "vault_write", "op": op, "session_id": session, "turn_id": self._turns.get(session, ""),
                 "outcome": "refused", "reason": ""}
        try:
            args = args if isinstance(args, dict) else {}
            event["path"] = str(args.get("path") or "")[:300]
            cfg = self.settings()
            self._check_policy(kw, cfg)
            result = work(args, self._summary(args, cfg), event, cfg)
            event["outcome"] = "unchanged" if result.get("unchanged") else "saved"
            return json.dumps(result, ensure_ascii=False)
        except Refused as exc:
            event["reason"] = exc.reason
            return _error(str(exc))
        except LimitReached as exc:
            event["reason"] = "cap"
            return _error(str(exc))
        except (vault.PathRejected, notes.EditRejected) as exc:
            event["reason"] = "invalid"
            return _error(str(exc))
        except GitFailed as exc:
            event.update(outcome="failed", reason=exc.reason, error=str(exc)[:300])
            return _error(str(exc))
        except Exception as exc:
            event.update(outcome="failed", reason=type(exc).__name__)
            return _error(f"The vault write failed ({type(exc).__name__}), so nothing was saved.")
        finally:
            event["duration_ms"] = int((time.monotonic() - start) * 1000)
            self.emit(self._without_secrets(event))

    def _without_secrets(self, event: dict) -> dict:
        """The event with its texts redacted: a refused path or property name may itself be a secret."""
        def clean(value):
            if isinstance(value, list):
                return [clean(v) for v in value]
            return self._redact(value) if isinstance(value, str) else value

        try:
            return {k: clean(v) for k, v in event.items()}
        except Exception:
            return {k: v for k, v in event.items() if k not in ("path", "new_path", "property_keys", "error")}

    # ---- the four operations -------------------------------------------------

    def _create(self, args, summary, event, cfg):
        content, props = args.get("content"), args.get("properties") or {}
        if not isinstance(content, str):
            raise Refused("invalid", "content must be text")
        if not isinstance(props, dict):
            raise Refused("invalid", "properties must be an object")
        self._no_secrets(cfg, str(args.get("path") or ""))
        text = notes.set_properties(content, props) if props else content
        if text and not text.endswith("\n"):
            text += "\n"
        self._check_size(text, cfg)
        event.update(property_keys=sorted(props), bytes_after=len(text.encode()))

        def apply(repo):
            root = repo.root
            rel = self._resolve(repo, args.get("path"), cfg, exists=False)
            event["path"] = rel
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            _write(root / rel, text, new=True)
            return [rel]

        return self._saved(self._commit(apply, summary, event, cfg), event)

    def _edit(self, args, summary, event, cfg):
        props, replace, append = args.get("properties"), args.get("replace"), args.get("append")
        self._no_secrets(cfg, str(args.get("path") or ""))

        def apply(repo):
            root = repo.root
            rel = self._resolve(repo, args.get("path"), cfg, exists=True)
            event["path"] = rel
            before = _read(root / rel)
            after = notes.apply_edits(before, props, replace, append)
            if props:
                event["property_keys"] = sorted({*(props.get("set") or {}), *(props.get("remove") or [])})
            self._check_size(after, cfg)
            size_before, size_after = len(before.encode()), len(after.encode())
            event.update(bytes_before=size_before, bytes_after=size_after)
            if after == before:
                return []
            if self._emptied(event["session_id"], rel, size_before, size_after):
                self._reserve(event, cfg)
                event["emptied"] = True
            _write(root / rel, after, new=False)
            return [rel]

        res = self._commit(apply, summary, event, cfg)
        if event.get("emptied"):
            with self._lock:
                self._sizes.setdefault(event["session_id"], {})[event["path"]] = (event["bytes_after"],) * 2
        return self._saved(res, event)

    def _move(self, args, summary, event, cfg):
        if not args.get("new_path"):
            raise Refused("invalid", "new_path is required")
        self._no_secrets(cfg, str(args.get("path") or ""), str(args.get("new_path")))
        updated = []

        def apply(repo):
            root = repo.root
            src = self._resolve(repo, args.get("path"), cfg, exists=True)
            dst = self._resolve(repo, args.get("new_path"), cfg, exists=False, renaming=src)
            event.update(path=src, new_path=dst)
            if dst == src:
                raise notes.EditRejected("the note is already at that path")
            rewrites = self._link_rewrites(root, src, dst)
            self._reserve(event, cfg)
            (root / dst).parent.mkdir(parents=True, exist_ok=True)
            os.rename(root / src, root / dst)
            updated[:] = [dst if rel == src else rel for rel in rewrites]
            for rel, (text, _) in rewrites.items():
                _write(root / (dst if rel == src else rel), text, new=False)
            event["links_updated"] = sum(count for _, count in rewrites.values())
            return [src, dst, *updated]

        res = self._commit(apply, summary, event, cfg)
        return self._saved(res, event, new_path=event.get("new_path"), links_updated=event.get("links_updated", 0),
                           notes_updated=sorted(updated)[:50])

    @staticmethod
    def _link_rewrites(root: Path, src: str, dst: str) -> dict:
        """{note: (new text, links changed)} for every note linking to src. Refuses the move when
        a link to src could also mean another note, so no link ends up pointing somewhere else."""
        paths = list(_notes_in(root))
        before = notes.LinkIndex(paths)
        after = notes.LinkIndex([dst if p == src else p for p in paths])
        rewrites, unclear = {}, []
        for rel in paths:
            try:
                text = _read(root / rel)
            except notes.EditRejected:
                continue
            new_text, count, ambiguous = notes.rewrite_links(text, src, dst, before, after, rel=rel)
            if ambiguous:
                unclear.append(rel)
            elif count:
                if notes.frontmatter_ok(text) and not notes.frontmatter_ok(new_text):
                    raise notes.EditRejected(f"updating the link in the properties of '{rel}' would break them; "
                                             "change that link with vault_edit_note, then move the note again")
                rewrites[rel] = (new_text, count)
        if unclear:
            full = notes.without_md(src)
            name = full.rsplit("/", 1)[-1]
            same = ", ".join(sorted(before.notes(name))[:10])
            raise notes.EditRejected(
                f"Full path required. Several notes are named '{name}' ({same}), so the links to it in "
                f"{', '.join(sorted(unclear)[:10])} that don't give its full path could mean any of them. Change "
                f"those links to full paths, such as [[{full}]], with vault_edit_note, then move the note again.")
        return rewrites

    def _delete(self, args, summary, event, cfg):
        self._no_secrets(cfg, str(args.get("path") or ""))

        def apply(repo):
            rel = self._resolve(repo, args.get("path"), cfg, exists=True)
            note = repo.root / rel
            event.update(path=rel, bytes_before=note.stat().st_size)
            self._reserve(event, cfg)
            note.unlink()
            return [rel]

        return self._saved(self._commit(apply, summary, event, cfg), event)

    # ---- shared steps --------------------------------------------------------

    def _check_policy(self, kw, cfg) -> None:
        if not cfg.write_enabled:
            raise Refused("disabled", "Writing to the vault is turned off.")
        if broken := broken_write_settings(cfg):
            raise Refused("bad_settings", "Writing to the vault is off until the user fixes these hermes-notekeeper "
                                          f"settings, which can't be used as they are: {', '.join(broken)}.")
        if not cfg.write_ssh_key:
            raise Refused("not_set_up", "Writing to the vault isn't set up yet (no write key).")
        if kw.get("turn_origin") or self._in_fork():
            raise Refused("fork", "Notes can't be changed from a background task.")

    def _reserve(self, event, cfg) -> None:
        """Count this change toward the daily limit, once even if it is applied again after a failed push."""
        if "reserved_at" not in event:
            event["reserved_at"] = self._daily.reserve(cfg.write_max_destructive_per_day)

    def _in_fork(self) -> bool:
        try:
            return bool(self.ctx.fork_origin())
        except Exception:
            return False

    def _summary(self, args, cfg) -> str:
        summary = args.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise Refused("invalid", "summary is required: one short line for the commit message")
        summary = " ".join(summary.split())[:_SUMMARY_CHARS]
        self._no_secrets(cfg, summary)
        return summary

    def _no_secrets(self, cfg, *texts, known: str = "") -> None:
        """Refuse text that Hermes's redactor or, when set up, gitleaks flags as a secret.
        For the redactor, lines whose flagged parts all appear in `known` (the text a change replaces)
        are skipped, so a phone number already in a note doesn't block an edit next to it. Gitleaks
        always sees all of it."""
        text = "\n".join(t for t in texts if t)
        if not text:
            return
        try:
            rest = self._without_known(text, known)
            flagged = self._redact(rest) != rest
        except Exception:
            raise Refused("secret_check", _SCAN_FAILED) from None
        if flagged or (cfg.write_gitleaks_bin and _gitleaks_found(cfg.write_gitleaks_bin, text)):
            raise Refused("secret", "That text looks like it contains a secret (a key, token or password). "
                                    "Secrets never go in the vault; remove it and try again.")

    def _redact(self, text: str) -> str:
        return self.ctx.redact_text(text, force=True)

    def _without_known(self, text: str, known: str) -> str:
        if not known or self._redact(text) == text:
            return text
        return "\n".join(line for line in text.split("\n") if not self._flags_only_known(line, known))

    def _flags_only_known(self, line: str, known: str) -> bool:
        """True if the redactor flags something in `line` and every flagged word is in `known`."""
        clean = self._redact(line)
        if clean == line:
            return False
        words, masked = line.split(), clean.split()
        flagged = [w for w, m in zip(words, masked, strict=True) if w != m] if len(words) == len(masked) else [line]
        return all(w in known for w in flagged)

    @staticmethod
    def _check_size(text: str, cfg) -> None:
        size, limit = len(text.encode()), int(cfg.write_max_note_bytes)
        if size > limit:
            raise Refused("too_big", f"The note would be too big ({size} bytes; the limit is {limit}).")

    @staticmethod
    def _resolve(repo: VaultRepo, path, cfg, *, exists: bool, renaming: str = "") -> str:
        rel = vault.writable_note(repo.root, path, exists=exists, renaming=renaming)
        if vault.is_excluded(rel, cfg.eval_hide):
            raise vault.PathRejected("note not found" if exists else "that path isn't available right now")
        if vault.is_excluded(rel, cfg.write_protected):
            raise Refused("protected", f"'{rel}' is protected, so only the user can change it. "
                                       "Tell them what you'd change instead.")
        if repo.is_ignored(rel):
            raise Refused("ignored", f"The vault's git settings ignore '{rel}', so it can't be saved. "
                                     "Use another path.")
        return rel

    def _commit(self, apply, summary, event, cfg):
        name, author = bot_identity(self.hermes_home, getattr(self.ctx, "profile_name", "default"))
        repo = VaultRepo(cfg.vault, branch=cfg.write_branch, ssh_key=cfg.write_ssh_key,
                         timeout_s=cfg.write_git_timeout_s, attempts=cfg.write_push_attempts,
                         lock_wait_s=cfg.write_lock_wait_s)
        try:
            res = repo.change(lambda _: apply(repo), message=f"{name}: {summary}", author_name=author,
                              author_email=cfg.write_author_email,
                              check=lambda added, removed: self._no_secrets(cfg, added, known=removed))
        except Exception as exc:
            reserved = event.pop("reserved_at", None)
            if reserved and getattr(exc, "reason", "") != "unconfirmed":
                self._daily.release(reserved)
            raise
        event.pop("reserved_at", None)
        event.update(commit=res.commit if res.status == "saved" else "", attempts=res.attempts,
                     lock_wait_ms=res.lock_wait_ms)
        return res

    @staticmethod
    def _saved(res, event, **extra) -> dict:
        if res.status == "unchanged":
            return {"ok": True, "unchanged": True, "path": event.get("path", ""),
                    "message": "Nothing changed: the note already looks like that."}
        return {"ok": True, "path": event.get("path", ""), "commit": res.commit, "message": _SAVED, **extra}

    def _emptied(self, session: str, rel: str, before: int, after: int) -> bool:
        """True if the edit leaves under 20% of the largest size this conversation saw the note at, so
        emptying it in small steps counts too. Once counted, a note counts again only after it grew."""
        with self._lock:
            sizes = self._sizes.setdefault(session, {})
            self._keep_recent(self._sizes, session)
            largest, counted_at = sizes.get(rel, (0, None))
            largest = max(largest, before)
            sizes[rel] = (largest, counted_at)
        grew = counted_at is None or largest > counted_at
        return grew and after < before and after < largest * _SHRINK_RATIO

    def _keep_recent(self, store: OrderedDict, session: str) -> None:
        store.move_to_end(session)
        while len(store) > int(self.cfg.max_sessions):
            store.popitem(last=False)

    def carry_over(self, old_session: str, new_session: str) -> None:
        """Keep the note sizes and the turn when compaction moves a conversation to a new session id."""
        if not old_session or not new_session or old_session == new_session:
            return
        with self._lock:
            if old_session in self._turns:
                self._turns[new_session] = self._turns.pop(old_session)
            if old_session in self._sizes:
                self._sizes[new_session] = {**self._sizes.get(new_session, {}), **self._sizes.pop(old_session)}


def _gitleaks_found(binary: str, text: str) -> bool:
    """True if gitleaks finds a secret in `text`. Raises Refused if it can't run, so a broken
    scanner never lets a change through."""
    try:
        proc = subprocess.run([os.path.expanduser(binary), "stdin", "--no-banner", "--log-level", "error",
                               "--redact", "--ignore-gitleaks-allow", "--exit-code", str(_LEAKS_FOUND)],
                              input=text, capture_output=True, encoding="utf-8", timeout=_SCAN_TIMEOUT_S,
                              cwd="/", check=False)
    except (OSError, subprocess.SubprocessError):
        raise Refused("secret_check", _SCAN_FAILED) from None
    if proc.returncode == _LEAKS_FOUND:
        return True
    if proc.returncode != 0:
        raise Refused("secret_check", _SCAN_FAILED)
    return False


def register(ctx, cfg, emit, hermes_home) -> Writer:
    writer = Writer(ctx, cfg, emit, hermes_home)
    for schema, handler in ((CREATE, writer.create), (EDIT, writer.edit),
                            (MOVE, writer.move), (DELETE, writer.delete)):
        ctx.register_tool(name=schema["name"], toolset=TOOLSET, schema=schema, handler=handler)
    return writer

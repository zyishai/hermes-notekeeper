"""Talking to qmd: the warm daemon first, a `qmd search` subprocess as fallback.

Daemon: `qmd mcp --http` also serves a plain REST endpoint, POST /query, that
takes typed searches (vec + lex) and returns ranked results. We use that
instead of an MCP client library: same daemon, same search, no extra
dependency (only Python's standard library).

Fallback: `qmd search` is BM25 keyword search. It needs no models, so it
works when the daemon is down. Its query is ANDed term by term, so we send
only a few distinctive keywords, never the whole message.
"""
import json
import os
import re
import subprocess
import time
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hermes-notekeeper")

# The daemon is local: a proxy set for other traffic must never see the query.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_STOPWORDS = frozenset("""
    a about above after again all also am an and any are as at be because been before being below between both
    but by can could did do does doing down during each few for from further had has have having he her here
    hers him his how i if in into is it its just me more most my no nor not now of off on once only or other
    our out over own please same she should so some such than that the their them then there these they this
    those through to too under until up very was we were what when where which while who whom why will with
    would you your yours let lets get got tell show give make want need know think like okay ok yes thanks
    thank hi hello hey don doesn didn isn aren wasn won couldn shouldn
""".split())

_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")      # two characters can be a whole word


class SearchError(Exception):
    pass


@dataclass
class Hit:
    docid: str       # qmd's id for this version of the note ("" if it gave none)
    path: str        # path relative to the vault root
    title: str
    score: float
    line: int
    snippet: str


def one_line(text: str, limit: int) -> str:
    """qmd rejects multi-line queries; collapse whitespace and cut."""
    return re.sub(r"\s+", " ", text or "").strip()[:limit]


def _words(text: str) -> list:
    """The words in `text`, keeping accents and vowel signs that are separate characters."""
    text = unicodedata.normalize("NFC", text or "")
    kept = (c if c.isalnum() or c in "_'-" or unicodedata.category(c).startswith("M") else " " for c in text)
    return "".join(kept).split()


def keywords(text: str, max_terms: int) -> str:
    """A few distinctive words for BM25 (every term must match, so fewer is safer).
    Short words such as 'CV' are used only when there is nothing longer."""
    words, short = {}, {}
    for w in _words(text):
        lw = re.sub(r"'(s|re|ve|ll|d|t|m)$", "", w.lower()).strip("_-'")  # what's -> what
        if lw and lw not in _STOPWORDS:
            (words if len(lw) >= 3 or (len(lw) == 2 and _CJK.search(lw)) else short)[lw] = None
    longest_first = sorted(words or short, key=len, reverse=True)  # longer words tend to be more specific
    return " ".join(longest_first[:max_terms])


def _vec_text(text: str) -> str:
    # qmd rejects "-word" (negation) in semantic queries
    return re.sub(r'(^|\s)-(?=[\w"])', r"\1", text)


def _clean_snippet(snippet: str) -> str:
    out = []
    for ln in (snippet or "").splitlines():
        ln = re.sub(r"^\d+: ", "", ln)      # daemon prefixes line numbers
        if ln.startswith("@@ "):             # diff-style header line
            continue
        out.append(ln)
    return "\n".join(out).strip()


def _to_hit(item: dict, collection: str, url_encoded: bool) -> Hit:
    uri = str(item.get("file", ""))
    if url_encoded:  # the REST endpoint percent-encodes each path segment
        uri = urllib.parse.unquote(uri)
    prefix = f"qmd://{collection}/"
    if uri.startswith(prefix):
        path = uri[len(prefix):]
    else:
        path = uri.split("/", 3)[-1] if uri.startswith("qmd://") else uri
    return Hit(docid=str(item.get("docid") or "").lstrip("#"), path=path, title=str(item.get("title") or ""),
               score=float(item.get("score") or 0.0), line=int(item.get("line") or 1),
               snippet=_clean_snippet(str(item.get("snippet") or "")))


def _query_daemon(cfg, body: dict, budget: float) -> list:
    """POST /query to the daemon; the result items. Gives up after `budget` seconds, and the
    worker thread stops reading soon after, so a slow daemon can't tie up the pool."""
    req = urllib.request.Request(cfg.daemon_url.rstrip("/") + "/query", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    deadline = time.monotonic() + budget

    def call():
        chunks = []
        with _DIRECT.open(req, timeout=budget) as resp:
            while chunk := resp.read1(65536):
                if time.monotonic() > deadline:
                    raise TimeoutError("qmd daemon answered too slowly")
                chunks.append(chunk)
        return json.loads(b"".join(chunks))

    return _POOL.submit(call).result(timeout=budget).get("results", [])   # hard wall-clock limit


def daemon_search(cfg, vec_text: str, lex_text: str, limit: int, budget: float) -> list:
    searches = [{"type": "vec", "query": one_line(_vec_text(vec_text), 1000)}]  # first search weighs 2x
    lex = keywords(lex_text, 4)
    if lex:
        searches.append({"type": "lex", "query": lex})
    body = {"searches": searches, "collections": [cfg.collection], "limit": limit,
            "rerank": bool(cfg.rerank), "candidateLimit": int(cfg.candidate_limit)}
    return [_to_hit(r, cfg.collection, url_encoded=True) for r in _query_daemon(cfg, body, budget)]


def lex_paths(cfg, lex_text: str, budget: float, limit: int = 20):
    """Notes a keyword-only search returns for the same keywords the hybrid search used.

    Same daemon, same POST /query, just one `lex` search (FTS only, no embedding, a few ms).
    Returns a set of vault-relative paths; an empty set when there are no keywords.
    Raises on timeout / connection errors (the caller then skips the anchor rule)."""
    lex = keywords(lex_text, 4)
    if not lex:
        return set()
    body = {"searches": [{"type": "lex", "query": lex}], "collections": [cfg.collection],
            "limit": limit, "rerank": False, "candidateLimit": limit}
    return {_to_hit(r, cfg.collection, url_encoded=True).path for r in _query_daemon(cfg, body, budget)}


def bm25_search(cfg, lex_text: str, limit: int, budget: float) -> list:
    """`qmd search` with 3 keywords, then 1 if nothing matched and time is left."""
    deadline = time.monotonic() + budget
    tried = set()
    for n in (3, 1):
        lex = keywords(lex_text, n)
        remaining = deadline - time.monotonic()
        if not lex or lex in tried or remaining < 0.1:
            break
        tried.add(lex)
        # Argument list, never a shell string; "--" stops option parsing.
        cmd = [os.path.expanduser(cfg.qmd_bin), "search", "--json", "-n", str(limit), "-c", cfg.collection,
               "--", lex]
        try:
            proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", timeout=remaining, check=False)
        except subprocess.TimeoutExpired:
            if len(tried) == 1:
                raise
            break
        if proc.returncode != 0:
            raise SearchError(f"qmd search exit {proc.returncode}: {proc.stderr.strip()[:200]}")
        try:
            items = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            raise SearchError(f"qmd search output not JSON: {(proc.stdout + proc.stderr).strip()[:200]}") from None
        if items:
            return [_to_hit(r, cfg.collection, url_encoded=False) for r in items]
    return []


def search(cfg, vec_text: str, lex_text: str, limit: int, budget: float, bm25_budget: float):
    """Returns (hits, mode, errors). mode is "hybrid", "bm25" or "none". Never raises."""
    errors = []
    try:
        return daemon_search(cfg, vec_text, lex_text, limit, budget), "hybrid", errors
    except Exception as exc:  # timeout, connection refused, bad JSON...
        errors.append(f"daemon: {type(exc).__name__}: {exc}"[:300])
    try:
        return bm25_search(cfg, lex_text, limit, bm25_budget), "bm25", errors
    except Exception as exc:
        errors.append(f"bm25: {type(exc).__name__}: {exc}"[:300])
    return [], "none", errors

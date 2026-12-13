"""Searching: the qmd daemon over HTTP, the keyword fallback, and what is sent to each."""
import json
import threading
import time
import urllib.request
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from helpers import hit
from hermes_notekeeper import config, search


@pytest.fixture
def cfg(qmd):
    return config.Config(daemon_url=qmd.url, qmd_bin=qmd.bin)


# ---- keywords ------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, n, expected", [
    ("What's the status of my Tulip application?", 4, "application status tulip"),   # stopwords out, longest first
    ("status status STATUS Status", 4, "status"),                                     # no repeats, case folded
    ("the and of to", 4, ""),                                                         # only stopwords
    ("", 4, ""), (None, 4, ""),
    ("go to AI lab", 4, "lab"),                                                       # under 3 letters is dropped
    ("정원 계획 진행 상황", 4, "정원 계획 진행 상황"),                                     # Hangul: 2 letters are enough
    ("self-hosted qmd_index it's Morgan's", 4, "self-hosted qmd_index morgan"),       # hyphen and underscore kept
    ("--rm -rf 'quoted'", 4, "quoted"),                                               # no leading dashes or quotes
    ("alpha beta gamma delta epsilon", 2, "epsilon alpha"),                           # cut to max_terms, ties keep order
    ("don't won't can't I'm", 4, ""),                                                 # contractions reduce to stopwords
])
def test_keywords(text, n, expected):
    assert search.keywords(text, n) == expected


def test_one_line_collapses_whitespace_and_cuts():
    assert search.one_line("  a\n\nb\t c  ", 100) == "a b c"
    assert search.one_line("abcdef", 3) == "abc" and search.one_line(None, 3) == ""


# ---- parsing a result ------------------------------------------------------------------------------

def test_hit_from_a_daemon_result():
    item = {"docid": "#a1b2c3", "file": "qmd://vault/Projects/Garden%20Plan/%ED%95%9C%EA%B5%AD%EC%96%B4.md",
            "title": "Garden Plan", "score": 0.5, "line": 12,
            "snippet": "12: first line\n13: second line\n@@ -12,3 @@ (11 before, 5 after)\n"}
    assert search._to_hit(item, "vault", url_encoded=True) == search.Hit(
        docid="a1b2c3", path="Projects/Garden Plan/한국어.md", title="Garden Plan", score=0.5, line=12,
        snippet="first line\nsecond line")


def test_hit_from_the_keyword_fallback_is_not_url_decoded():
    item = {"docid": "#x", "file": "qmd://vault/100%25 Done.md", "score": 1, "snippet": "plain"}
    h = search._to_hit(item, "vault", url_encoded=False)
    assert (h.path, h.line, h.docid, h.title, h.score) == ("100%25 Done.md", 1, "x", "", 1.0)


def test_hit_from_another_collection_still_gets_a_vault_relative_path():
    assert search._to_hit({"file": "qmd://other/A/B.md"}, "vault", True).path == "A/B.md"


@pytest.mark.parametrize("item", [{}, {"file": None, "line": None, "score": None, "title": None, "snippet": None}])
def test_hit_with_missing_fields_gets_defaults(item):
    h = search._to_hit(item, "vault", True)
    assert (h.line, h.score, h.title, h.snippet) == (1, 0.0, "", "")


def test_plain_path_is_kept_whole():
    assert search._to_hit({"file": "Projects/Garden Plan/Closed/Tulip.md"}, "vault", False).path == \
        "Projects/Garden Plan/Closed/Tulip.md"


# ---- the daemon ------------------------------------------------------------------------------------

def test_daemon_search_request_and_result(cfg, qmd):
    cfg.collection, cfg.rerank, cfg.candidate_limit = "notes", True, 7
    qmd.results = [hit("A/B.md", line=3, score=0.25, docid="#d", collection="notes")]
    hits = search.daemon_search(cfg, "  -draft plan\nfor  tulip ", "plan for tulip", limit=5, budget=30.0)
    assert qmd.requests[0]["path"] == "/query"
    assert qmd.requests[0]["body"] == {
        "searches": [{"type": "vec", "query": "draft plan for tulip"},          # leading "-" would mean NOT to qmd
                     {"type": "lex", "query": "tulip plan"}],
        "collections": ["notes"], "limit": 5, "rerank": True, "candidateLimit": 7}
    assert [(h.path, h.line, h.score, h.docid) for h in hits] == [("A/B.md", 3, 0.25, "d")]


def test_daemon_search_without_keywords_sends_only_the_vector_search(cfg, qmd):
    search.daemon_search(cfg, "what about that?", "what about that?", limit=5, budget=30.0)
    assert qmd.requests[0]["body"]["searches"] == [{"type": "vec", "query": "what about that?"}]


def test_vector_query_is_cut_at_1000_chars(cfg, qmd):
    search.daemon_search(cfg, "x" * 1500, "", limit=1, budget=30.0)
    assert len(qmd.requests[0]["body"]["searches"][0]["query"]) == 1000


def test_trailing_slash_in_daemon_url(cfg, qmd):
    cfg.daemon_url = qmd.url + "/"
    search.daemon_search(cfg, "plan", "plan", limit=1, budget=30.0)
    assert qmd.requests[0]["path"] == "/query"


def test_lex_paths(cfg, qmd):
    qmd.lex_results = [hit("A.md"), hit("B/C%20D.md", encoded=False), hit("A.md", line=9)]
    assert search.lex_paths(cfg, "tulip application", budget=30.0) == {"A.md", "B/C D.md"}
    assert search.lex_paths(cfg, "the of and", budget=30.0) == set() and len(qmd.requests) == 1


def test_daemon_budget_is_a_hard_wall_clock_limit(cfg, qmd, monkeypatch):
    def slow(body):
        time.sleep(1.5)
        return 200, {"results": []}
    monkeypatch.setattr(qmd, "answer", slow)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        search.daemon_search(cfg, "plan", "plan", limit=1, budget=0.2)
    assert time.monotonic() - start < 1.0


# ---- the keyword fallback ----------------------------------------------------------------------------

def test_bm25_command_line_and_result(cfg, qmd):
    cfg.collection = "notes"
    qmd.set_bm25([hit("A/B C.md", score=0.8, docid="#k", collection="notes", encoded=False)])
    hits = search.bm25_search(cfg, "status of the --evil Tulip application today", limit=7, budget=30.0)
    assert qmd.bm25_calls() == ["search --json -n 7 -c notes -- application status tulip"]   # "--evil" stays a word after "--"
    assert [(h.path, h.score, h.docid) for h in hits] == [("A/B C.md", 0.8, "k")]


def test_bm25_retries_with_the_single_longest_keyword(cfg, qmd):
    qmd.set_bm25([])
    qmd.set_bm25([hit("Found.md", encoded=False)], call=2)
    hits = search.bm25_search(cfg, "tulip application status", limit=5, budget=30.0)
    assert qmd.bm25_calls() == ["search --json -n 5 -c vault -- application status tulip",
                                "search --json -n 5 -c vault -- application"]
    assert [h.path for h in hits] == ["Found.md"]


def test_bm25_does_not_repeat_a_one_word_query(cfg, qmd):
    assert search.bm25_search(cfg, "tulip", limit=5, budget=30.0) == []
    assert qmd.bm25_calls() == ["search --json -n 5 -c vault -- tulip"]


def test_bm25_without_keywords_does_not_start_qmd(cfg, qmd):
    assert search.bm25_search(cfg, "what is it?", limit=5, budget=30.0) == [] and qmd.bm25_calls() == []


def test_bm25_gives_up_when_the_budget_is_spent(cfg, qmd):
    assert search.bm25_search(cfg, "tulip application", limit=5, budget=0.05) == [] and qmd.bm25_calls() == []


def test_bm25_nonzero_exit_and_bad_output_raise_search_errors(cfg, qmd):
    qmd.set_bm25("Usage: qmd search <query>")
    with pytest.raises(search.SearchError, match="not JSON: Usage: qmd search"):
        search.bm25_search(cfg, "tulip", limit=5, budget=30.0)
    qmd.bm25_exit(2)
    with pytest.raises(search.SearchError, match="exit 2: qmd: boom"):
        search.bm25_search(cfg, "tulip", limit=5, budget=30.0)


def test_bm25_empty_output_means_no_hits(cfg, qmd):
    qmd.set_bm25("")
    assert search.bm25_search(cfg, "tulip", limit=5, budget=30.0) == []


# ---- search(): which backend answered -------------------------------------------------------------------

def test_search_prefers_the_daemon(cfg, qmd):
    qmd.results = [hit("A.md")]
    hits, mode, errors = search.search(cfg, "tulip", "tulip", limit=3, budget=30.0, bm25_budget=30.0)
    assert ([h.path for h in hits], mode, errors) == (["A.md"], "hybrid", []) and qmd.bm25_calls() == []


def test_empty_daemon_answer_is_not_a_reason_to_fall_back(cfg, qmd):
    qmd.set_bm25([hit("Keyword.md", encoded=False)])
    assert search.search(cfg, "tulip", "tulip", 3, 30.0, 30.0) == ([], "hybrid", []) and qmd.bm25_calls() == []


def test_search_falls_back_to_keywords_and_keeps_the_daemon_error(cfg, qmd):
    qmd.status = 500
    qmd.set_bm25([hit("Keyword.md", encoded=False)])
    hits, mode, errors = search.search(cfg, "tulip", "tulip", 3, 30.0, 30.0)
    assert ([h.path for h in hits], mode) == (["Keyword.md"], "bm25")
    assert errors == ["daemon: HTTPError: HTTP Error 500: Internal Server Error"]


def test_search_reports_none_with_both_errors_and_never_raises(cfg, qmd):
    qmd.stop_daemon()
    qmd.bm25_exit(1)
    hits, mode, errors = search.search(cfg, "tulip", "tulip", 3, 30.0, 30.0)
    assert (hits, mode, len(errors)) == ([], "none", 2)
    assert errors[0].startswith("daemon: URLError") and errors[1] == "bm25: SearchError: qmd search exit 1: qmd: boom"


def test_error_text_is_capped_at_300_chars(cfg, qmd):
    qmd.stop_daemon()
    qmd.set_bm25("x" * 5000)
    _, _, errors = search.search(cfg, "tulip", "tulip", 3, 30.0, 30.0)
    assert all(len(e) <= 300 for e in errors)


def test_non_ascii_keyword_reaches_qmd_and_comes_back(cfg, qmd):
    qmd.stop_daemon()
    qmd.set_bm25(json.dumps([hit("한국어/메모.md", title="메모", snippet="정원 계획", encoded=False)], ensure_ascii=False))
    hits, mode, _ = search.search(cfg, "정원 계획", "정원 계획", 3, 30.0, 30.0)
    assert mode == "bm25" and (hits[0].path, hits[0].title, hits[0].snippet) == ("한국어/메모.md", "메모", "정원 계획")
    assert qmd.bm25_calls() == ["search --json -n 3 -c vault -- 정원 계획"]


# ---- a daemon that hangs -----------------------------------------------------------------------------

class _Dripping(BaseHTTPRequestHandler):
    """Answers one byte at a time, so a plain socket timeout would never fire."""

    def do_POST(self):
        self.send_response(200)
        self.send_header("Content-Length", "100")
        self.end_headers()
        with suppress(OSError):
            for _ in range(100):
                self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.05)

    def log_message(self, *args):
        pass


def test_slow_searches_do_not_block_later_ones(cfg):
    slow = ThreadingHTTPServer(("127.0.0.1", 0), _Dripping)
    threading.Thread(target=slow.serve_forever, daemon=True).start()
    slow_cfg = config.Config(daemon_url=f"http://127.0.0.1:{slow.server_address[1]}")
    try:
        for _ in range(4):                                    # one per pool worker
            with pytest.raises(TimeoutError):
                search.daemon_search(slow_cfg, "plan", "plan", limit=1, budget=0.3)
        assert search.daemon_search(cfg, "plan", "plan", limit=1, budget=30.0) == []
    finally:
        slow.shutdown()
        slow.server_close()


def test_the_daemon_is_reached_directly_even_behind_a_proxy(cfg, qmd, monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setattr(urllib.request, "_opener", None)                       # Python reads the proxy settings only once
    qmd.results = [hit("A.md")]
    assert [h.path for h in search.daemon_search(cfg, "plan", "plan", limit=1, budget=30.0)] == ["A.md"]


@pytest.mark.parametrize("text, expected", [
    ("プロジェクト 計画", "プロジェクト 計画"),                       # Japanese
    ("план проекта", "проекта план"), ("cafe\u0301 menu", "café menu"),
])
def test_keywords_in_other_languages(text, expected):
    assert search.keywords(text, 4) == expected

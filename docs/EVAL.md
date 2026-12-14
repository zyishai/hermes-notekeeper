# Recall eval

Does automatic recall put the right notes in front of the model before it answers? This is the eval
the default settings were tuned on. It is small and comes from one vault, so read it as a
sanity check of the approach, not as a benchmark.

The six runs below were done on 25 to 30 November 2026, before the first release. The recall part was
repeated on version 0.4.0, see [below](#recall-on-version-040).

## Setup

| | |
|---|---|
| Vault | one real personal Obsidian vault: 233 markdown notes, about 1.4 MB |
| Search | qmd 2.9.0, hybrid (vector + keyword), reranker off |
| Server | a small server with 8 GB of RAM and no GPU |
| Bot | Hermes Agent, one fresh one-shot session per question |
| Questions | 20: 17 that the vault can answer, 3 that it can't |

The 17 answerable questions mix four kinds:

- questions that share keywords with the note that answers them
- paraphrases with little or no keyword overlap
- facts that changed over time, where only the latest one is correct
- questions that need two notes

The other 3 are small talk, a hard negative (a topic the vault mentions but holds no answer for) and
an off-topic how-to. The right behaviour there is to not invent an answer from the notes.

## What is measured

- **Recall:** every expected note is among the excerpts injected before the model answers. For a few
  questions, a listed second note that holds the same fact also counts.
- **Answers:** graded by hand. For the 3 unanswerable questions, correct means the bot says it doesn't
  know or answers from general knowledge without crediting the notes.
- **Errors:** recall runs that failed.

Recall is scored from the plugin's own log: each `recall` event lists the injected chunks and the
ranked candidates behind them.

## Results

| Run | Settings | Recall | Answers |
|---|---|---|---|
| 1 | `recall_k: 4`, `max_inject_chars: 6000` | invalid | invalid |
| 2 | answer key kept out of automatic recall | 13/17 | not graded |
| 3 | answer key hidden from the tools too (`eval_hide`) | 13/17 | not graded |
| 4 | same, with candidate ranks logged | 13/17 | not graded |
| 5 | `recall_k: 6`, `max_inject_chars: 7500`, one hub note out of automatic recall | **16/17** | 19/20 |
| 6 | run 5 plus `max_unanchored: 4` | **16/17** | **20/20** |

Run 6 in detail:

- 16 of 17 answerable questions had their expected notes injected, one of them through its second
  note. The one miss was a paraphrased two-note question. The bot still answered it correctly by
  searching the vault itself.
- All 20 answers were correct, including the 3 questions the vault can't answer.
- 0 recall errors. Recall took 2.0 to 3.8 seconds per turn.
- Answerable questions got 4 to 6 excerpts. The unanswerable ones got 4 (6 before `max_unanchored`).

## Recall on version 0.4.0

Version 0.4.0 changed how excerpts are cut and picked, so on 13 December 2026 the same 20 questions went
through its recall again, with the settings of run 6 and without the model. The vault was the same one, two
weeks of notes later.

- **16 of 17**, with the same question passing through its second note and the same one missed.
- 4 to 6 excerpts per question, 0 errors.
- 0.17 to 0.31 seconds per search. The server was idle, while in the runs above it was also starting a
  fresh bot session for every question.

The answers were not graded again.

## What the runs taught

**Hide the answer key.** In run 1 the note holding the questions and expected answers was itself
recalled for all 17 questions. Keeping it out of automatic recall was not enough: in run 2 the bot
opened it with its tool for reading notes. That is why `eval_hide` exists. It hides notes from recall and from the
tools while an eval runs.

**One hub note can eat a slot on every question.** With the reranker off, qmd's hybrid score is
exactly 1/rank, so a long note that touches many topics ranks high for almost anything. In runs 2 to 4
one such note sat above the expected notes, which were stuck at rank 7. Listing it in
`exclude_auto_inject` (it stays searchable) and raising `recall_k` to 6 fixed 3 of the 4 misses.

**A score cut-off can't filter small talk, a keyword check can.** Because scores are just 1/rank,
no threshold separates a relevant note from filler. `max_unanchored` uses a second signal instead:
excerpts from notes that a keyword-only search for the same words also finds always go in, and at
most that many others do. With `max_unanchored: 4`, every expected note stayed and the unanswerable
questions dropped from 6 excerpts to 4. With 3, one expected note was lost.

**The reranker is too slow without a GPU.** On this server a search took 0.15 to 0.32 seconds with the
reranker off and 70 to 107 seconds with it on, so `rerank` is off by default.

## Settings used in run 6

```yaml
recall_k: 6
max_inject_chars: 7500
max_unanchored: 4
recall_budget_s: 4.0
exclude_auto_inject:
  - "Path/To/Hub note.md"
```

All but the last are now the defaults. Your own hub notes are worth looking for: they show up in
`candidate_paths` for questions they have nothing to do with.

## Run it on your vault

1. Write 15 to 20 questions with the note that answers each, plus a few your vault can't answer.
   Keep the list outside the vault, or list it in `eval_hide`.
2. Ask each one in a fresh session: `hermes chat --oneshot -q "<question>"`. A shared session hides
   later hits, because excerpts already sent in a session are not sent again.
3. For each question, find its `recall` event in `logs/hermes-notekeeper.jsonl` (in the bot's Hermes home)
   and check `chunks` for the expected note. `candidate_paths` shows where a missed note ranked.
4. Grade the answers by hand.

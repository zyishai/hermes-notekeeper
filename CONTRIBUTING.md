# Contributing

Thanks for helping. Bug reports, fixes, tests and documentation are all welcome.

## Before you start

- For a bug, open an issue with the smallest example that shows it. A two-line sample note and the
  matching line from `logs/hermes-notekeeper.jsonl` usually do it.
- For a new feature or a change in behaviour, open an issue first so we can agree on the shape.
- For a security problem, don't open an issue. See [SECURITY.md](SECURITY.md).

## Set up

You need Python 3.11 or newer and git. Hermes and qmd are not needed to run the tests.

```bash
git clone https://github.com/zyishai/hermes-notekeeper.git
cd hermes-notekeeper
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

## Check your change

```bash
python -m pytest -q tests
ruff check .
```

Both run on every push and pull request. If you have Hermes installed, also run:

```bash
hermes plugins validate .
hermes plugins doctor . --ci
```

## What a good change looks like

- **It has a test.** A fix comes with a test that fails without it. New behaviour comes with tests for
  the normal case and for the ways it can be refused.
- **It keeps the plugin dependency-free.** The plugin runs inside Hermes on Python's standard library
  only. Test-only packages go in `requirements-dev.txt`.
- **It keeps the safeguards.** Paths stay inside the vault, note text stays out of the logs, and a
  failed write leaves the clone clean. If a change touches these, say so in the pull request.
- **It never raises into Hermes.** Tool handlers return JSON with an `error`, and hooks fail open.
- **Messages are written for their reader.** Text the model sees says what happened and what to do
  next, in plain words.
- **Docs move with the code.** A new or changed setting is updated in `config.py`, in
  [docs/CONFIGURATION.md](docs/CONFIGURATION.md) and in [CHANGELOG.md](CHANGELOG.md).
- **No personal data.** Tests and examples use made-up notes, names and tokens.

## Layout

| File | What it holds |
|---|---|
| `__init__.py` | `register()`: tools, hooks and the system prompt section |
| `config.py` | settings and how they are read |
| `vault.py` | path rules and reading notes |
| `search.py` | talking to qmd |
| `recall.py` | automatic recall before each turn |
| `markdown.py` | headings, code blocks and properties in note text |
| `notes.py` | text edits: properties, replace, append, links |
| `gitops.py` | lock, commit and push |
| `write_tools.py` | the four write tools |
| `limits.py` | the 24-hour limit on moves, deletes and emptying edits |
| `telemetry.py` | the step log |
| `otlp.py` | sending the log to an OpenTelemetry endpoint |
| `deploy/` | the install script, the sync script, systemd units and git hooks |
| `tests/` | the test suite |

## Commits and pull requests

- One logical change per commit. The subject says what the plugin does differently, in the
  imperative: `Refuse moves onto a protected folder`.
- Keep pull requests small and say what you tested.
- By contributing you agree that your work is released under the [MIT License](LICENSE).

## Releasing

1. Set the new version in `plugin.yaml`, `deploy/install.sh` and the download links in `README.md` and
   `docs/INSTALL.md`. A test fails if they differ.
2. Date the version in `CHANGELOG.md` and merge.
3. Tag the commit `vX.Y.Z`. The install script downloads its files from that tag, so never move it.

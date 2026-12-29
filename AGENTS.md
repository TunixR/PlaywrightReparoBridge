# Agent notes

The Playwright Bridge: the Bridge that makes Playwright Robots speak Reparo's robot contract.
Shared language, cross-repo decisions, skills and cross-repo work live in the private home repo,
[ReparoHome](https://github.com/TunixR/ReparoHome), cloned next to this one as `../ReparoHome`.

## Issue tracker

GitHub Issues on `TunixR/PlaywrightReparoBridge`, driven with `gh`. Maps, decision tickets and
specs live in home; only this repo's implementation tickets live here. Home's
`docs/agents/issue-tracker.md` says where each kind of issue goes and how children link across
repos. This repo has no labels of its own: don't apply triage roles (`ready-for-agent` and the
rest) or `wayfinder:*` here. A ticket is ready when it is open, unblocked and unassigned on its
map's frontier.

## Domain

- Vocabulary: home's `GLOSSARY.md` binds this repo; [`GLOSSARY.md`](GLOSSARY.md) here adds only
  Playwright terms and never contradicts it.
- Decisions: [`docs/adr/`](docs/adr/) for decisions that bind only this repo; home's `docs/adr/`
  for those that bind more than one.
- The robot contract: this repo speaks version 4. Until the cutover its reference is "Robot contract
  version 4" in [ReparoHome#128](https://github.com/TunixR/ReparoHome/issues/128), with the reasons
  in home's ADR 0006, and the backend that speaks it is
  [ReparoRust](https://github.com/TunixR/ReparoRust), target branch `develop`. The Python backend
  (https://github.com/TunixR/Reparo) speaks version 3, as this repo's `contract-3` tag does.
  FakeReparo's `input_schema.json` is a verbatim copy of ReparoRust's
  `src/gui_agent/input_schema.json`: copy it again when that one changes. Public overview at
  https://reparo.tunixr.com.

## Skills

`.agents/reparo-skills` is a submodule of home's generated `skills` branch. `.agents/skills`
holds one link per shared skill (`<name> -> ../reparo-skills/<name>`) and this repo's own skills,
and `.claude/skills` links to it. Edit shared skills only in home; this repo picks them up, links
included, when it merges a bump PR. Add a skill only this repo needs as a folder in
`.agents/skills`; it wins over a shared skill of the same name. Clone with `--recurse-submodules`,
or fill it later with `git submodule update --init`. Without access to home the submodule stays
empty and the links dangle; nothing here depends on them.

## Commits

Commit messages and PR titles are `type(scope)!: what`: `scripts/commit_format.py` checks them
in the `commit-msg` hook (install the hooks once per clone with `pre-commit install`) and
in the PR-title CI job (`.github/workflows/pr-title.yml`). Types: `feat`, `fix`, `refactor`,
`perf`, `test`, `docs`, `build`, `ci`, `chore`, `revert`. `!` marks a breaking change. The
summary is imperative and lowercase, with no final period. The scope is optional; leave it out for
a cross-cutting change. Example: `docs(glossary): keep only Playwright terms`.

The scopes below are the whole list; the checker reads it from this section.

- `process`: authoring a Process: `_process.py`, `_definition.py`, `_context.py`
- `run`: the engine and what an Event records: `_run.py`, `_recording.py`, `_logged_calls.py`,
  `_state_reads.py`, `_classify.py`, `_checks.py`, `_continuation.py`, `_result.py`
- `recovery`: the Recovery and the wire: `_recovery.py`, `_protocol.py`, `_payload.py`,
  `_report.py`, `_modality.py`, `_vision.py`, `_dom.py`, `_keys.py`
- `model`: the Process model export: `_model_export.py`
- `settings`: `ReparoSettings`: `_settings.py`
- `logging`: the logger tree and log safety: `_log.py`
- `testing`: FakeReparo: `packages/fake-reparo/`, `testing/`
- `examples`: `examples/`
- `guides`: `docs/guides/`
- `glossary`: `GLOSSARY.md`
- `adr`: `docs/adr/`
- `agents`: `AGENTS.md`, `CLAUDE.md`
- `skills`: the skills submodule, the links to it and this repo's own skills
- `ci`: `.github/`, `.pre-commit-config.yaml`, `scripts/`
- `deps`: dependency bumps: `pyproject.toml`, `uv.lock`

## FakeReparo

FakeReparo is its own distribution, `fake-reparo`, in [`packages/fake-reparo`](packages/fake-reparo)
(a uv workspace member). Other Bridges test against it too, so it never imports Playwright or this
Bridge: what needs a page goes in `reparo_playwright_bridge.testing`.

## Tooling

`uv sync`, `uv run playwright install chromium` (once; tests drive real headless Chromium; on a
clean Linux box first `apt-get install -y libatomic1`, then use `install --with-deps chromium`),
`uv run pytest`, `uv run ruff check --fix`, `uv run ruff format`.

`pre-commit run --all-files` runs every static check: ruff, basedpyright, import-linter (which
module imports which), deptry (imports match the declared dependencies), vulture (code nothing
uses), complexipy (functions too tangled to follow) and jscpd (copied code outside the tests:
repeated blocks, and functions that differ only in names). The hooks run them on commit, and the
Lint CI job (`.github/workflows/lint.yml`) runs the same hooks. Each tool's rules and exceptions
are in `pyproject.toml`; jscpd's are in `.jscpd.json`.

When a check fails, change the code. An exception that holds by design goes next to the others of
its kind in `pyproject.toml`, with its reason.

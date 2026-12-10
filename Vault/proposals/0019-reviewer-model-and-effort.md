# Every engine runs a configured model at a configured effort

Owner direction, Cody, 2026-12-10: Vitr's reviewer runs in the "cheapest possible mode, optimized
for speed".

**Problem.** The claude engine runs `claude -p` without `--model` when `[reviewer] models` has no
`claude` entry, so it runs whatever the CLI defaults to on the machine (today the most expensive
model), and reviews fail on that model's usage limit; no project can choose a reviewer's effort
either, so both CLIs run their default reasoning depth. The review-process design ("Engines")
currently states that the claude engine without an entry runs the CLI's default model.

**Cause.** `vitr.engines.claude.run` adds `--model` only when `request.model` is set, while the
codex engine already refuses without `models.codex`; `[reviewer]` has no effort setting and
`EngineRequest` carries none, so `steps._run_engine` cannot pass one.

**Recommended change.** The claude engine refuses to run without `[reviewer] models.claude` with an
`EngineError` naming that setting, exactly as codex requires `models.codex`, and never falls back to
the CLI default. Add `[reviewer] efforts`, a map from engine name to effort level (lowercase word,
validated in `config.py`), carried on `EngineRequest.effort` from `steps._run_engine`: claude passes
it as `--effort <level>` and codex as `-c model_reasoning_effort="<level>"` (the Codex CLI's
`-c/--config` override of the `model_reasoning_effort` key); an engine without an entry passes no
effort flag. `vitr init`'s starter configuration names a claude model and effort, Vitr's own
`vitr.toml` sets the cheapest, fastest model and lowest effort for each engine with the faster one
first, and the review-process design's "Engines" and configuration example state both settings and
record the owner direction. Tests in `tests/test_engines.py` cover the refusal, both flags and the
configuration validation.

**Selections.** Vitr's `vitr.toml` sets `engines = ["codex", "claude"]`,
`models = { codex = "gpt-6-luna", claude = "claude-haiku-5-5" }` and
`efforts = { codex = "none", claude = "low" }`; the `vitr init` starter sets
`engines = ["claude"]`, `models = { claude = "claude-haiku-5-5" }` and `efforts = { claude = "low" }`.
Evidence, all on this machine on 2026-12-10: `codex debug models` (codex-cli 0.166.0) lists
`gpt-6-luna` as "Fast and affordable model for easier tasks", the only current listed model so
described; the API accepted `-c model_reasoning_effort="none"` with `gpt-6-luna` (it rejected
`minimal`, listing `none, low, medium, high, xhigh, max`), so `none` is its lowest effort. `claude
--help` (2.1.319) lists `--effort` levels `low, medium, high, xhigh, max`, and `claude -p --model
claude-haiku-5-5 --effort low` answered, reporting `claude-haiku-5-5`. On the same recorded review
prompt, three runs each took codex 22.0 s, 9.6 s and 26.8 s and claude 22.0 s, 37.7 s and 17.7 s, so
codex is first; the previous `gpt-6.1-sol` review took 53 s and the CLI-default claude model 33 to
124 s.

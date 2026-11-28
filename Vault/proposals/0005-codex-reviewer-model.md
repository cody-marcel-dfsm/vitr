# A model for Vitr's codex reviewer

**Problem:** Vitr's `vitr.toml` lists `codex` in `[reviewer] engines` but sets no
`[reviewer] models.codex`, so `vitr ask`, `propose` or `review` with `--engine codex` fails with
"The codex engine needs [reviewer] models.codex in vitr.toml".

**Cause:** The codex engine records the model it was given because codex output does not report
one, and Vitr's own configuration was written before a model was chosen.

**Recommended change:** Add `models = { codex = "gpt-6.1-sol" }` to `[reviewer]` in `vitr.toml`,
the model the maintainer's codex installation uses. Nothing else in `vitr.toml` changes, and no
source, test or workflow file changes.

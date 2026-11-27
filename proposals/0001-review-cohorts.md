# Review cohorts

**Problem:** `vitr review` sends a whole candidate to one reviewer process. A large candidate
exceeds what one reviewer reads well within the review budget, so large reviews come back
INCOMPLETE or shallow. The design's "Delta review" section specifies cohorts, but they are not built.

**Cause:** `steps.review` builds one prompt and makes one engine call, and `vitr.toml` has no way
to say how a candidate divides.

**Recommended change:** Add a `[review]` table to `vitr.toml` with `cohort_paths` (the number of
changed code paths above which a review splits) and `cohorts`, a map from cohort name to path
patterns, defaulting to the design's three cohorts (governance, implementation, verification).
When the changed code paths exceed the threshold, `steps.review` runs one reviewer per non-empty
cohort in parallel threads, each given every open finding and only its cohort's changed paths and
diff. One decision combines them: COMPLETE only when every cohort completed, findings and
resolutions merged into the series under stable ids, approval only with no open high-risk finding.
Each cohort's status, engine and model are recorded in the run. Changed paths no cohort matches go
to the implementation cohort. Below the threshold, a review is unchanged.

# A first review reports each failing property everywhere it fails, and a later round's miss is counted

Owner direction, Cody, 2026-12-10: "Agents are stuck making progress because the reviewer is taking
multiple iterations of failures. It should have caught everything the first run."

**Problem.** A review reports one failing instance of a property per round, so a series loops: My
CRM's build submission series ran six rounds, and its F002 ("the deadline bounds the exchange") was
rewritten four times, each round naming the next phase that escaped the deadline (a trickling body, a
`Connection: close` body, name resolution, the TLS handshake), all present in the round-1 code. The
quality record hides this: across the four projects on aio, 219 findings record 206 `initial`, 13
`repair` and 0 `missed`, because a reworded finding keeps its `initial` id and a new finding counts as
`repair` whenever its file changed in the round, which is always the file that held the miss.

**Cause.** The reviewer instructions ask for every established problem but let a finding name one
reproduction of its property, and "to update an open finding, reuse its id" lets a later round replace
a finding's content without record. `steps._merge` sets `origin` from path overlap alone
(`affected_paths` ∩ changed paths → `repair`), while the design defines `missed` as a problem in
material that was already covered, which path-level change cannot decide.

**Recommended change.**

1. *Property sweep.* `reviewer/role.md` and `reviewer/review.md` make each finding name the property
   that fails and every place in the candidate where it fails: the reviewer sweeps each entry point,
   phase and failure path that property governs before answering, and lists each instance in
   `reproduction` and `acceptance_checks`. Reusing an open finding's id is only for the same failing
   instance; a newly found instance of the same property is a new finding.

2. *Presence.* Each review finding carries a required `in_previous_candidate`: `yes`, `no` or
   `unknown`. In round 1 the reviewer answers `unknown` and Vitr ignores the value (origin stays
   `initial`). In a later round, `yes` means the failing behavior exists in the previous round's
   reviewed commit: the code that produces it is not introduced by the diff from that commit, which
   the prompt already supplies (`diff` since the previous round's commit) and now names together with
   that commit's id as `previous_round_commit`; `no` means the diff introduced it; `unknown` means the
   reviewer could not decide from the diff and the files, and says why in `reproduction`. Vitr sets
   `origin` to `missed` for `yes`, `repair` for `no` and `unclassified` for `unknown`, and only from
   this field; path overlap no longer decides origin.

3. *Revisions.* When a later round re-reports an open finding's id with a changed `reproduction` or
   `required_behavior`, Vitr appends the finding's prior `summary`, `reproduction`,
   `required_behavior`, `affected_paths` and `acceptance_checks`, with the run id of the round that
   replaced them, to the finding's `revisions` list, then applies the new content; the finding's
   `origin` and `found_in` stay as first recorded. When several cohorts of one round re-report the same
   id, the first in cohort order applies, as today, and the round appends at most one revision for it.

4. *Deterministic findings.* Findings from project checks (`_project_checks`) carry no
   `in_previous_candidate`; in a later round their origin is `unclassified`, and in round 1 `initial`.

   A finding stored in the series gains `"revisions": []` when first recorded; each entry is exactly:

   ```json
   {"replaced_in": "<run id of the round whose re-report replaced this content>",
    "summary": "...", "reproduction": "...", "required_behavior": "...",
    "affected_paths": ["..."], "acceptance_checks": ["..."]}
   ```

   A finding stored before this change has no `revisions` key and is read as `[]`.

5. *Counts.* In `vitr status`, each entry of `series` keeps `missed` and adds `unclassified`:
   `missed` = the series' findings with origin `missed` + the total length of its findings'
   `revisions`; `unclassified` = its findings with origin `unclassified`. `quality.missed_findings`
   stays the sum of `series[].missed`, and `quality.unclassified_findings` is the sum of
   `series[].unclassified`. The review-process design's "Findings" table and "Extension points"
   section state the sweep, the field, the origin values (`initial`, `repair`, `missed`,
   `unclassified`), the revision record and the counts; `schemas/review.json` adds the field, and
   `tests/test_steps.py` covers origin by the field, project-check findings, the revision record, the
   cohort rule, the counts and the instructions' wording.

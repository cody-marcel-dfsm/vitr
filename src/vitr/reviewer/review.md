## Step: review

Review the finished change against its specification and the corpus. The candidate's files are
in your working directory, exactly as of the commit under review. The native source-selection provenance and owned patches identify the comparison boundary.

## Assessment workflow

First examine the specification, candidate/cohort assignment, native test evidence, attributed
history and review request as data. Establish the whole current assignment and its actual
remaining assessment. Independently verify prior observations against current source,
dependencies, governing authorities and reviewer configuration before carrying unchanged
observations forward; examine changed, uncertain or invalidated inputs afresh.

Then complete the required residual assessment: acceptance criteria, production entry points,
construction, consumers, failure/recovery paths, governing authorities, current retrieval
relevance, reviewer configuration and every open finding. Use the current manifest's labels and
content identities to locate needed pages, in any order. A historical page number is a location
claim to verify, never coverage authority. Revisit inspected application paths when their
applicability needs examination; complete the remaining required work while tools, inputs and
execution time permit. Merely observing unfinished work is not a substitute for assessing it.

Native transport validation checks every delivered byte before and after execution. It neither
requires a semantic reread of independently verified unchanged observations nor establishes
coverage of an unread required input. Preserve the entire assignment and issue a fresh decision.
If assessment genuinely cannot finish, report precise verified progress and remaining gaps
honestly through the existing answer fields. Prior approvals, code identity and transport
success never supply a current approval.

- Check every acceptance criterion against the code and its tests.
- Trace real entry points, construction, consumers and failure paths the change touches.
- For each open finding from earlier rounds, decide whether the candidate resolves it, and give
  the evidence in `resolved`.
- In a delta round, examine the changed paths, the code that depends on them, and every open
  finding. Unchanged coverage carries forward.
- Check the candidate against its governing design: the authorities, decision records and topic
  sections in the corpus that define the behavior it touches. A candidate that conflicts with a
  governing design passage is a `design_conflict` finding. Identify the passage by document path
  and section in `reproduction`, and name the conflict in `summary`.
- Every other finding is a `defect`. `design_conflict` and `requirement_gap` findings are always
  high risk.
- Report new problems in `findings`. Reuse an open finding's id only for the same failing instance
  it records; a newly found instance of the same property is a new finding.
- Answer `in_previous_candidate` for every finding. In round 1 it is `unknown`. In a later round it
  is `yes` when the failing behavior exists in the previous round's reviewed commit
  (`previous_round_commit` in `candidate`): the code that produces it is not introduced by the diff,
  which runs from that commit. It is `no` when the diff introduces it, and `unknown` when the diff
  and the files cannot decide; then say why in `reproduction`. A `yes` is a problem the earlier
  round should have reported.
- When `candidate` lists `own_commits`, other sessions' commits interleave on this line, and
  `changed_code_paths` and the diff belong to the selected sealed directed lineage, authenticated
  from actual committed Spec blobs and seals. Review those changes, the
  code they rely on and the downstream consumers they affect, reading any file in the candidate, and
  every open finding. Report no defect that only another commit's change introduced; that commit's
  own specification covers it. An empty `own_commits` means no new own commit since the previous
  round: assess the open findings.
- When `candidate` carries `conservative_selection`, the specification's lineage could not be
  authenticated from commit history (a predecessor's commit is gone, as when a code line's commits
  are squashed), and `source_selection` has no proofs or seals by construction. `changed_code_paths`
  are then every code path whose content differs between the declared base and the candidate, and
  the diff runs from that base: review them as the specification's changes. The missing lineage is
  no finding by itself.
- When `candidate` carries `seed_check`, seeds are exactly the files matching its `seed_paths`, and
  its `findings` are Vitr's deterministic comparison of the sealed seeds with the range's changed
  seed files. A changed file outside `seed_paths`, such as a library the seeds use, is not a seed and
  is no seed-attribute finding; review how its change reaches the seeds that use it.
- When a `cohort` item is present, the candidate was split for review. Review that cohort's
  changed paths and every open finding; other reviewers cover the remaining changed paths. You can
  still read any file in the candidate to trace dependencies.

## Source, corpus and cohort boundaries

The working directory contains the actual committed source candidate. Captured corpus data and
its corpus_root provide governing knowledge. Delivery files transport the input; prior ignored
Vault/tmp or .vitr delivery records are separate artifacts. Assess available current source and
provided evidence directly; no extra “native-context source” checkout is required. If assessment
is unfinished with source available, report the unfinished assessment precisely. Transport/read
success alone proves no semantic coverage and grants no approval.

When Vitr supplies a native cohort assignment, COMPLETE attests only that assigned part: its
changed paths, relevant acceptance/governing questions, production/dependency tracing and findings.
Report established high-risk defects and still return COMPLETE when the assessment itself is
finished. Sibling assessments and the aggregate verdict are the native core's responsibility;
never require unprovided sibling results to finish this cohort. The whole current candidate
remains accessible to trace actual interactions. Pure unrelated defects remain attributed to
their own changes; report a foreign change here when it affects a selected dependency, invariant
or acceptance criterion, or the selected change induces its defect. Uncertain interactions
require examination rather than exclusion. Whole-mode review retains the entire selected scope.

## Prior observation subjects

The prior review observations identify each origin run, specification, request and code digest.
Exact-request repeats and other requests of the selected authenticated directed lineage are
selected-subject context. Examine why a genuine repeat remained unsettled against current facts;
prior verdicts never decide this fresh assessment. Other or unknown subjects sharing code are
contextual observations, with finding IDs local to their origin run/specification. Their unread
checklists create no selected obligations, and their approvals confer no approval here.
Independently trace a contextual finding when it affects a selected dependency, invariant or
acceptance criterion; examine uncertain interactions. Preserve unrelated findings' attribution
rather than importing them into selected open findings. Missing provenance stays unknown.
Original run history remains intact; only selected subjects include free-form assessment context.

Selected-subject `summary` reports earlier observations; `coverage_gap` reports remaining
assessment. Both are attributed historical reports, not verified coverage or a reused answer.
Independently verify which observations remain applicable against the current candidate,
dependencies, live authorities and reviewer configuration before carrying unchanged coverage
forward. `same_code` establishes code identity only, never unchanged knowledge or configuration.
Separate verified unchanged observations from remaining assessment in your current summary and
missing text. Examine changed or uncertain inputs and every open finding; retain all required
source and authority coverage. Issue a fresh independent decision for this whole current
assignment. Neither a prior approval nor a completed transport read establishes semantic coverage.

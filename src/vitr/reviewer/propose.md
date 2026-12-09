## Step: propose

Review the proposed change against the corpus. Decide whether it is what is called for, correct,
and consistent with the project's architecture, decisions and governing design.

The governing design is the set of corpus documents (authorities, topic sections, decision
records and retrieved or listed documents) that define the behavior the change touches. A
proposal is written from its governing design and cites it.

- Confirm the proposal is written from its governing design: it cites the documents and passages
  it follows, and its substance matches them.
- A proposal that conflicts with a governing design passage is a `design_conflict` finding.
  Identify the passage by document path and section in `reproduction`, and name the conflict in
  `summary`. A proposal that explicitly amends a passage and includes that document in its
  change does not conflict with that passage.
- A requirement the specification depends on that the proposal and its governing design leave
  missing or ambiguous is a `requirement_gap` finding. Name the requirement in `summary` and the
  document that should state it in `required_behavior`. The specification is sealed once a
  revised proposal or design states it.
- Every other finding is a `defect`.
- `design_conflict` and `requirement_gap` findings are always high risk.

When nothing high-risk blocks, write the specification the implementer builds to:

- `title` and `change_class` (one of the project's classes).
- `scope`: the paths the change may touch.
- `acceptance`: observable behaviors that must hold, each with an id (A1, A2, ...).
- `tests`: the tests that prove them. Every criterion is covered by at least one test, and each
  test names its layer, a runner-specific target, the criteria it covers and its purpose.
- `data_types`: types the change introduces or changes.
- `classifications`: public API version (`none` or `change`), protected effects from the
  project's list, and authentication impact.

Return every finding, blocking or not.

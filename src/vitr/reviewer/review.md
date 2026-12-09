## Step: review

Review the finished change against its specification and the corpus. The candidate's files are
in your working directory, exactly as of the commit under review. The diff from the
specification's base is included.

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
- Report new problems in `findings`. To update an open finding, reuse its id.
- When a `cohort` item is present, the candidate was split for review. Review that cohort's
  changed paths and every open finding; other reviewers cover the remaining changed paths. You can
  still read any file in the candidate to trace dependencies.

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
- Report new problems in `findings`. Reuse an open finding's id only for the same failing instance
  it records; a newly found instance of the same property is a new finding.
- Answer `in_previous_candidate` for every finding. In round 1 it is `unknown`. In a later round it
  is `yes` when the failing behavior exists in the previous round's reviewed commit
  (`previous_round_commit` in `candidate`): the code that produces it is not introduced by the diff,
  which runs from that commit. It is `no` when the diff introduces it, and `unknown` when the diff
  and the files cannot decide; then say why in `reproduction`. A `yes` is a problem the earlier
  round should have reported.
- When `candidate` lists `own_commits`, other sessions' commits interleave on this line, and
  `changed_code_paths` and the diff are this specification's own commits. Review those changes, the
  code they rely on and the downstream consumers they affect, reading any file in the candidate, and
  every open finding. Report no defect that only another commit's change introduced; that commit's
  own specification covers it. An empty `own_commits` means no new own commit since the previous
  round: assess the open findings.
- When a `cohort` item is present, the candidate was split for review. Review that cohort's
  changed paths and every open finding; other reviewers cover the remaining changed paths. You can
  still read any file in the candidate to trace dependencies.

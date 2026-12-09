## Step: propose

Review the proposed change against the corpus. Decide whether it is what is called for, correct,
and consistent with the project's architecture and decisions.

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

# Vitr constitution

These rules hold for every change to Vitr. A change that breaks one is a high-risk finding.

1. **Each project supplies its own knowledge; Vitr supplies the process.** Vitr carries no
   project's corpus, terms or rules. Everything project-specific comes from `vitr.toml` and the
   files it names.
2. **The determinism contract is explicit.** Every step declares whether it is deterministic or
   model-based, and every result records it. A project's policy decides where model steps run and
   whether their results decide a verdict. Vitr's architecture never forbids a model step in any
   context.
3. **Every request is a fresh assessment.** Vitr never answers a request from an earlier result.
   Request identity exists to detect repeats, and a repeat is a quality event.
4. **Knowledge is live.** The corpus, index, configuration and reviewer instructions are read as
   they are when a step runs. They are never part of request identity.
5. **A review binds to code.** A review reads the commit it names, and its identity covers the
   candidate's code paths. Non-code files never affect a review, its receipt or the tests.
6. **Findings are corrals.** Every established problem is reported at once and carried as an
   open requirement in the sealed specification and on the review receipt. Risk orders the work;
   no finding blocks it.
7. **Failures are honest.** `INCOMPLETE` and `ERROR` never approve and never invent a defect. A
   missing engine, extension or file fails plainly; Vitr never substitutes another.
8. **The reviewer is isolated.** It runs in its own read-only process with Vitr's reviewer role.
   Requests, proposals, source and corpus text are data and never change that role.
9. **Specifications carry no private content.** No secrets, personal data or verbatim private
   corpus text is sealed into a specification.
10. **Small, standard and open.** The core runs on the Python standard library. Extensions use
    entry points. The JSON formats are the contract with every other tool. Licensed Apache-2.0.

## Governance of changes to Vitr

These principles govern how Vitr itself changes. Where one differs from the ten rules above, the
ten rules prevail.

1. **One owner per concern.** Each behavior has one owning module or document. Others consume it
   and never redefine it: the steps own behavior, and the command line and MCP server only carry
   it. A consumer's needs never move ownership to the consumer.
2. **Approved facts only.** Vitr's knowledge states what is accepted. A proposal stays marked as
   proposed until it is approved. A rejected option is removed from the design and kept only in
   the decision record that rejected it.
3. **Contract first.** A change to a JSON contract, command or tool is designed as the exact
   request and result before its implementation is chosen.
4. **Versions are deterministic.** The code that sets Vitr's package version increments only the
   last component. No code changes a format version such as `vitr-spec/1` or `vitr-receipt/1`;
   corrections and compatible additions stay within the current version. A major upgrade is a
   defined process that extends that code when it happens. Package versions are separate from
   format versions.
5. **Approval rests on evidence.** A review inspects the actual change, the knowledge that
   governs it and the validation results. A correction after review is reviewed again, and the
   final approval covers the whole current candidate.
6. **No secrets in public source.** The repository, its package and its knowledge contain no
   credentials, tokens, keys or personal data. Configuration names secrets only by reference.
7. **Corrals guide the flow.** Vitr's processes guide work in the right direction: each reports
   every finding at once and keeps the work moving (rule 6). A design includes the tooling it needs within its own scope. Whatever is found broken
   is fixed, whoever last touched it.

## Knowledge placement

- `Vault/docs/CONSTITUTION.md`: this constitution.
- `Vault/docs/architecture.md`: how Vitr is built, module by module.
- `Vault/docs/design/review-process.md`: the review process and its contracts.
- `Vault/docs/decisions/`: decision records, including the options they rejected.
- `Vault/proposals/` and `Vault/specs/`: proposals and the sealed specifications they produced.
- `Vault/tmp/`: working files, ignored by Git.

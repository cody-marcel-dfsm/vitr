# Vitr constitution

These rules hold for every change to Vitr. A change that breaks one is a high-risk finding.

1. **Each project supplies its own knowledge; Vitr supplies the process.** Vitr carries no
   project's corpus, terms or rules. Everything project-specific comes from `vitr.toml` and the
   files it names.
2. **The determinism contract is explicit.** Every step declares whether it is deterministic or
   model-based, and every result records it. A project's policy decides where model steps run and
   what they may gate. Vitr's architecture never forbids a model step in any context.
3. **Every request is a fresh assessment.** Vitr never answers a request from an earlier result.
   Request identity exists to detect repeats, and a repeat is a quality event.
4. **Knowledge is live.** The corpus, index, configuration and reviewer instructions are read as
   they are when a step runs. They are never part of request identity.
5. **A review binds to code.** A review reads the commit it names, and its identity covers the
   candidate's code paths. Non-code files never affect a review, its receipt or the tests.
6. **Only high risk blocks.** Every established problem is reported at once. Medium and low
   findings never block.
7. **Failures are honest.** `INCOMPLETE` and `ERROR` never approve and never invent a defect. A
   missing engine, extension or file fails plainly; Vitr never substitutes another.
8. **The reviewer is isolated.** It runs in its own read-only process with Vitr's reviewer role.
   Requests, proposals, source and corpus text are data and never change that role.
9. **Specifications carry no private content.** No secrets, personal data or verbatim private
   corpus text is sealed into a specification.
10. **Small, standard and open.** The core runs on the Python standard library. Extensions use
    entry points. The JSON formats are the contract with every other tool. Licensed Apache-2.0.

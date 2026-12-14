# 0009: The policy names deciding steps `decides`

Status: accepted, 2026-12-09.

## Decision

A determinism policy lists, per context, the step classes that may run (`allow`) and the classes whose results decide the verdict and the exit code (`decides`). Propose and review results and receipts carry `decides`, true or false. A result that does not decide reports its status and verdict and exits 0. `vitr check` checks a commit range for a build.

The name says what the setting does. Vitr's processes are corrals that keep work flowing (governance principle 7), and findings are corrals that never stop a change (rule 6). A blocking word in the configuration or the contracts would describe a different process, so Vitr's code, contracts and knowledge do not use one.

A `[policy.<context>]` table holds exactly `allow`, `decides`, `change_classes` and `require`. Any other key, including the retired `gate`, fails the configuration with an error naming the key and the accepted keys. Vitr reads no alias for `gate`: a configuration that still carries it fails plainly (rule 7) and its owner renames the key. A review assembled before the rename and completed after it fails plainly and is assembled again.

Renaming the result and receipt field is a correction within `vitr-receipt/1`, which keeps its name (governance principle 4). Sealed specifications stay exactly as sealed.

## Rejected options

- **Keep `gate` as an alias for `decides`.** Rejected: an alias keeps the retired word in the contract indefinitely and leaves two spellings for one setting; a plain failure tells each project exactly what to rename.
- **Ignore unknown policy keys.** Rejected: a leftover `gate` would silently leave no class deciding, and every rejection would exit 0 unnoticed.
- **A blocking word such as `gate`, `blocks` or `enforce`.** Rejected: the setting selects whose result decides the verdict; it blocks nothing by itself, and the maintainer set corrals that keep work flowing as the design principle.

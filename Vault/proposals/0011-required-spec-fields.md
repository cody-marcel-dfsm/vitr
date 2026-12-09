# Project-declared required specification fields

**Problem:** A project cannot require that every specification states particular facts its own process depends on, for example who receives a change first or where its acceptance is tested. `vitr-spec/1` has a fixed field set, so such facts live only in free text, if anywhere, and a specification seals without them.

**Cause:** `config.py` reads no declaration of extra specification content, `spec.py` knows only its fixed fields, and the propose step neither asks the reviewer for such values nor checks them before sealing.

**Recommended change:** A project declares its required specification fields in `vitr.toml` under `[spec.required_fields]`, each a name and a description; the propose step gives them to the reviewer as project rules, the reviewer answers each with a value, and the specification carries them in an optional `fields` object. A declared field the answer leaves without a single value is a `requirement_gap` finding raised by Vitr at completion, so the proposal is rejected and nothing is sealed until a revised proposal supplies it.

## Governing design

- `Vault/docs/design/review-process.md`, "The sealed specification": the field set of `vitr-spec/1`. This change amends it with the optional `fields` object, a compatible addition within `vitr-spec/1` (constitution governance principle 4); specifications without it keep their seals.
- `Vault/docs/design/review-process.md`, "Findings": the `kind` row (proposal 0010). This change amends it: Vitr itself raises a `requirement_gap` for a declared field without a value.
- `Vault/docs/design/review-process.md`, "Project configuration": amended with the `[spec.required_fields]` table.
- `Vault/docs/CONSTITUTION.md`, rule 1 (projects supply their own rules; the declarations are project data and Vitr names none) and rule 4 (configuration is read live: completion reads the declarations of the configuration it is given). Governance principle 3: the contract below is stated before the implementation.
- `Vault/docs/architecture.md`, Modules (`config.py`, `spec.py`) and Step flows (propose): amended as listed below.

## Contract

Configuration (`config.py`), a new optional table:

```toml
[spec.required_fields]
first_release = "Who receives the change first."
acceptance_environment = "Where and how the acceptance criteria are tested."
```

- Each key matches `^[a-z][a-z0-9_]*$`; each value is a string that is not blank. Anything else is a `ConfigError`. `Config.required_fields` is a `dict[str, str]` in declaration order, empty by default.

Propose answer schema (`src/vitr/schemas/propose.json`), a new required property:

```json
"fields": {"type": "array", "items": {"type": "object", "additionalProperties": false,
  "properties": {"name": {"type": "string"}, "value": {"type": "string"}}, "required": ["name", "value"]}}
```

The propose prompt's `project rules` data item carries `required_spec_fields`, the declared names and descriptions. `reviewer/propose.md` tells the reviewer to answer one entry per declared field, with its value taken from the proposal or its governing design, and an empty list when none are declared.

One owner, `spec.py`, maps the answer to the sealed object, in `field_values(entries, config) -> (values, problems)`:

- A value is blank when it is empty or only whitespace. This one definition is used by `field_values` and by `verify`.
- For each declared field in declaration order: exactly one entry with that name and a value that is not blank gives the sealed value, stored exactly as answered. No entry, a blank value, or more than one entry with that name is a problem naming the field and its description.
- Entries whose name is not declared are ignored.
- `values` is the sealed `fields` object, declared name to value; it is written into the specification only when the project declares at least one field.

At completion, `steps.py` calls `field_values` and adds one `requirement_gap` finding, `high`, per problem, alongside the reviewer's findings, so the verdict is REJECTED and nothing is sealed. There is no separate seal-time path for these fields.

`spec.verify` checks only that `fields`, when present, is an object whose values are strings that are not blank. Verification of an existing specification does not depend on the current declarations, so specifications sealed before a declaration changes stay valid.

## Text

- `Vault/docs/design/review-process.md`: the `fields` object and the mapping rules in "The sealed specification"; the Vitr-raised `requirement_gap` in "Findings"; the `[spec.required_fields]` table and the declarations reaching the reviewer as project rules in "Project configuration".
- `Vault/docs/architecture.md`: `config.py` and `spec.py` module rows name the declarations and `field_values`; the propose step flow names the declared-field findings.
- `src/vitr/reviewer/propose.md`: the `fields` bullet.
- `src/vitr/skills/vitr-propose/SKILL.md`: the author states, in the proposal, a value for each required specification field the project's `vitr.toml` declares.

Examples are synthetic and name no adopting project or its domain.

## Tests

Unit tests in `tests/test_required_fields.py`: the table parses in order and an invalid name or blank description is a `ConfigError`; with declarations the prompt carries them and a complete answer seals a specification whose `fields` holds every declared value as answered and verifies; a missing, whitespace-only or duplicated declared field rejects with one `high` `requirement_gap` finding naming it and writes no specification; undeclared entries are ignored; without declarations the specification has no `fields`, and a specification sealed before a field is declared still verifies; a malformed or blank `fields` fails `verify`; the installed vitr-propose skill tells the author to state the declared fields.

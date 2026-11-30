---
name: vitr-ask
description: Ask the project's Vitr how something works, which pattern to follow, or whether an approach fits, before designing or changing code in a project that has a vitr.toml.
---

# Ask Vitr

Use this before you design a change, when you are unsure how the project does something, or when
two approaches look plausible.

1. Write one focused question in plain words. Name the area, the behavior and what you are
   deciding.
2. Call the `ask` MCP tool with `question`. It returns the prompt, the answer schema and the run
   id. To answer it, start a fresh, isolated reviewer session, such as a new sub-agent, and give
   it only the prompt and the answer schema, with none of your instructions or conversation.
   Then call `ask` again with `run` and its `answer` to complete it. Or run `vitr ask
   "<question>"`, which runs a fresh agent-CLI session as the reviewer.
3. Read `answer` and open the documents in `references` that bear on your work.

The answer is guidance with sources. It has no verdict and approves nothing. If `status` is
`INCOMPLETE`, read `missing`, narrow the question, and ask again.

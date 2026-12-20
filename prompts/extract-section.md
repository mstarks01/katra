## Input in sections

The input above can be one section of a larger Source, or the text Sources of a job whose diagrams code models. Other calls read the other parts of the job, and code merges the models by name.

- Model each element, data flow and trust boundary that this input states, each with its quote, by the rules above.
- Where this input names an element that it does not describe, write a **stub**: the `name` and the type of the element, and the `kind` of an external entity. Write `unknown` in each other attribute, leave `description`, `notes` and `assets` empty, and write no `source_excerpt`. A data flow can run to a stub. Another part of the job describes the element, and code matches the stub to it.
- Give each element that this input describes its quote. Never write a stub for it.
- Where the marker line says that the block is a section of one Source, code writes the `source_label` of each quote.

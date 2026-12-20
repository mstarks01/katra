## Input in sections

The input above is one section of one Source of a larger job. Other calls read the other sections, and code merges the models by name.

- Model each element, data flow and trust boundary that this section states, each with its quote, by the rules above.
- Where this section names an element that it does not describe, write a **stub**: the `name` and the type of the element, and the `kind` of an external entity. Write `unknown` in each other attribute, leave `description`, `notes` and `assets` empty, and write no `source_excerpt`. A data flow can run to a stub. Another section describes the element, and code matches the stub to it.
- Give each element that this section describes its quote. Never write a stub for it.
- Where this section implies no zone, write no trust boundary for it. Rule 2 does not apply to a section: where no section of the job states a zone, code writes the zone that covers the system.
- Code writes the `source_label` of each quote.

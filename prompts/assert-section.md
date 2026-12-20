## Assertions of one section

The input above is one section of one Source, or the diagrams of the job. Other calls read the other sections, and code joins the rows. The System Model above holds the elements that this section names, all zones, and the flows between those elements.

- Write a row only for what this section states, and quote this section.
- Write an `unknown` row only where this section raises the question and does not answer it. A predicate that this section does not raise is no row.
- Name an element of the System Model above by its ID. Name an element that this section mentions and the System Model above does not hold by its name as the text gives it: code matches that name against the whole model of the job, and drops a row whose name matches no element. Name a `principal`, a `credential` or an `artifact` as the text does, because it needs no element.

// The bundle's stand-in for elkjs (ADR 0160). Mermaid loads elkjs only to lay
// out a drawing, and the reader draws nothing, so no reading constructs it.
export default class ELK {
  constructor() {
    throw new Error("the diagram reader holds no ELK layout");
  }
}

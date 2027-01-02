"""The requests that the graph sends for the corpus cases, written to files.

Run ``python -m tests.prompt_requests <new folder>`` from the repository root. It
runs the graph over each case that is not a holdout, for each framework that
the case declares, with a scripted model at each node, so it calls no provider.
It writes each request to ``<folder>/<framework>/<node>/<case>.txt``: the
instruction, the user turn and the answer schema. A node that makes more than
one call for a case gets a number after the case. A file ``template-<call>.txt``
holds the instruction of a batch call with its placeholders, because no case
makes the call for the join of sections.

- ``--case <case>`` runs one case. Give it again for more cases.
- ``--holds <file>`` names each node whose requests hold a text of the file,
  with the count of those requests. Give it again for more files. A text is one
  that :func:`texts_of` gives.

The output is the same in each run of one tree. So ``diff -r`` of the folders of
two commits shows each request that a change reaches, and what it changes.

``extract`` answers the case's System Model with one false zone, so ``repair``
runs. For a case with a diagram the scripted answer gives no model, so ``repair``
does not run. One lane files one scripted draft and the critic drops it, so the
critic and the re-ask run. The false zone, the draft and the problems of that
critic are stand-ins, and the text around them is what a job sends.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import logging
import re
import tomllib
from collections import Counter
from collections.abc import AsyncGenerator, Iterator, Mapping, Sequence
from itertools import chain
from pathlib import Path
from typing import Any, NamedTuple

from google.adk.models import LlmResponse
from pydantic import Field

from evals.harness.paths import CORPUS_DIR, REPO_ROOT
from evals.harness.reference import (
    GoldenCase,
    case_ids,
    diagnosable,
    load_corpus,
    refuse_holdout,
)
from evals.reference_facts import facts_path, load_facts, signed_proposal
from katra.assertions import CatalogProposal
from katra.claims import FrameworkName
from katra.critic import CriticOutputError
from katra.diagram_model import DiagramRows
from katra.evidence import evidence_catalog
from katra.execution import GraphExecutor, GraphFailed
from katra.frameworks import reads_capabilities
from katra.graph import (
    ENTRY_HEAD_ONLY,
    ENTRY_PREPARE,
    Pipeline,
    RowsAnswerError,
    batch_instructions,
)
from katra.graph_state import STATE_FRAMEWORK_OPTIONS, STATE_VALID_MODEL, FrameworkNodes
from katra.markdown_loader import MarkdownLoader
from katra.provider import GenerationRequest
from katra.system_model import SystemModel
from tests.factories import (
    SCRIPTED_FRAMEWORKS,
    ScriptedLlm,
    emitted,
    scripted_pipeline,
)

#: The fewest characters of a text that :func:`texts_of` gives. A shorter one,
#: such as a heading or a key, stands in requests that do not take it from the
#: file.
MIN_TEXT = 24


class SentRequest(NamedTuple):
    """One request, by the framework, the node and the case that sent it."""

    framework: FrameworkName
    node: str
    case: str
    instruction: str
    turn: str
    schema: dict[str, Any]

    def written(self) -> str:
        """The request as its file holds it."""
        schema = json.dumps(self.schema, indent=2, ensure_ascii=False)
        return (
            f"{self.instruction}\n\n===== USER TURN =====\n\n{self.turn}"
            f"\n\n===== ANSWER SCHEMA =====\n\n{schema}\n"
        )

    def read(self) -> str:
        """Each text that the model reads, with no JSON escape."""
        return "\n".join([self.instruction, self.turn, *_strings(self.schema)])


class RecordingLlm(ScriptedLlm):
    """A scripted model that keeps each request as the provider side reads it.

    It answers a call for a diagram with no row.
    """

    requests: list[GenerationRequest] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.requests.append(GenerationRequest.project(self.model, llm_request))
        if llm_request.config.response_schema is DiagramRows:
            self.reply = DiagramRows().model_dump_json()
        async for response in super().generate_content_async(llm_request, stream):
            yield response


def _strings(value: Any) -> Iterator[str]:
    """Each string in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _draft(case: GoldenCase, framework: FrameworkName) -> str:
    """The scripted draft of the framework, on the first open fact of the case."""
    ref, ground = next(iter(evidence_catalog(case.model).items()))
    batch = json.loads(SCRIPTED_FRAMEWORKS[framework].proposal)
    for claim in batch["claims"]:
        claim |= {"evidence_refs": [ref], "quotes": []}
        if "affected_element_ids" in claim:
            claim["affected_element_ids"] = [ground.element_id]
    return json.dumps(batch)


def _unplaced(model: SystemModel) -> SystemModel:
    """``model`` with a process in a zone that it does not hold, which the
    validity gate refuses."""
    broken = model.model_copy(deep=True)
    broken.processes[0].trust_zone = "boundary:absent"
    return broken


def _facts(case: GoldenCase) -> str:
    """The answer of ``assert``: the signed facts of the case, or no fact."""
    folder = CORPUS_DIR / case.id
    if not facts_path(folder).is_file():
        return CatalogProposal().model_dump_json()
    return signed_proposal(load_facts(folder)).model_dump_json()


def requests_of(case: GoldenCase, framework: FrameworkName) -> list[SentRequest]:
    """Each request that the graph sends for ``case`` under ``framework``.

    Two runs give them: the head of the graph over the sources, and the rest
    over the System Model of the case. So a scripted answer that ends the head
    of a case with a diagram leaves the lanes their input.
    """
    lanes = {lane.lane: lane.node_name for lane in FrameworkNodes(framework).lanes}
    options = {str(framework): dict(case.declaration(framework).options)}
    head = scripted_pipeline(
        {
            "extract": emitted(_unplaced(case.model)),
            "repair": emitted(case.model),
        },
        llm_class=RecordingLlm,
        entry=ENTRY_HEAD_ONLY,
        frameworks=[framework],
        capability_reader=reads_capabilities([framework]),
    )
    rest = scripted_pipeline(
        {
            "assert": _facts(case),
            lanes[SCRIPTED_FRAMEWORKS[framework].lane]: _draft(case, framework),
        },
        llm_class=RecordingLlm,
        entry=ENTRY_PREPARE,
        frameworks=[framework],
        assertions=True,
    )
    state = STATE_FRAMEWORK_OPTIONS.entry(options)
    _run(head[0], case, state)
    _run(
        rest[0],
        case,
        state | STATE_VALID_MODEL.entry(case.model.model_dump(mode="json")),
    )
    return [
        SentRequest(
            framework,
            node,
            case.id,
            request.system_instruction or "",
            "\n\n".join(
                part.text or ""
                for turn in request.contents
                for part in turn.parts or ()
            ),
            dict(request.output_schema or {}),
        )
        for _, models in (head, rest)
        for node, model in models.items()
        if isinstance(model, RecordingLlm)
        for request in model.requests
    ]


def _run(pipeline: Pipeline, case: GoldenCase, state: Mapping[str, Any]) -> None:
    """Run ``pipeline`` over ``case`` up to its last request."""
    run = GraphExecutor(pipeline, app_name="prompt-requests").run(
        case.sources, user_id="prompt-requests", extra_state=state
    )
    try:
        asyncio.run(run)
    except GraphFailed as failed:
        # The scripted answer to a diagram names no part, and the scripted
        # critic drops the draft twice. Each ends its run after the last
        # request that the run sends.
        if not isinstance(failed.cause, RowsAnswerError | CriticOutputError):
            raise


def templates_of(framework: FrameworkName) -> list[SentRequest]:
    """The instruction of each batch call under ``framework``, with its
    placeholders."""
    pipeline, _ = scripted_pipeline({}, frameworks=[framework], assertions=True)
    held = batch_instructions(
        MarkdownLoader(REPO_ROOT / "prompts"),
        list(pipeline.model_agents().values()),
        [framework],
    )
    return [
        SentRequest(framework, node, f"template-{call}", instruction, "", {})
        for node, calls in held.items()
        for call, instruction in calls.items()
    ]


def texts_of(path: Path) -> set[str]:
    """Each text of ``path`` that a request can hold, of :data:`MIN_TEXT`
    characters or more.

    A text is a line of a Markdown file, of a string of a JSON or a TOML file or
    of a string of a Python file, cut at each placeholder, with a space in it. A
    string with no space is a name that the request can take from elsewhere.
    """
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        strings = [
            node.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
    elif path.suffix == ".toml":
        strings = list(_strings(tomllib.loads(source)))
    elif path.suffix == ".json":
        strings = list(_strings(json.loads(source)))
    else:
        strings = [source]
    pieces = {
        piece.strip()
        for string in strings
        for piece in re.split(r"\n|\{[^{}\n]*\}", string)
    }
    return {piece for piece in pieces if len(piece) >= MIN_TEXT and " " in piece}


def holders(path: Path, requests: Sequence[SentRequest]) -> Counter[str]:
    """How many requests of each node hold a text of ``path``."""
    texts = texts_of(path)
    return Counter(
        f"{request.framework}/{request.node}"
        for request in requests
        if any(text in request.read() for text in texts)
    )


def write(folder: Path, requests: Sequence[SentRequest]) -> None:
    """Write each request to its file under ``folder``."""
    seen: Counter[Path] = Counter()
    for request in requests:
        path = folder / request.framework / request.node / request.case
        seen[path] += 1
        number = f"-{seen[path]}" if seen[path] > 1 else ""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_name(f"{path.name}{number}.txt").write_text(
            request.written(), encoding="utf-8"
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Write the requests, and print the nodes that hold each given file."""
    parser = argparse.ArgumentParser(
        prog="python -m tests.prompt_requests",
        description="Write the requests that the graph sends for the corpus cases.",
    )
    parser.add_argument("folder", type=Path)
    parser.add_argument("--case", action="append", choices=sorted(case_ids(CORPUS_DIR)))
    parser.add_argument("--holds", action="append", type=Path, default=[])
    args = parser.parse_args(argv)
    # A file of an earlier run would read as a request of this one.
    if args.folder.exists():
        parser.error(f"{args.folder} exists; name a new folder")
    for case_id in args.case or ():
        refuse_holdout(case_id)
    cases = [
        case
        for case in load_corpus(CORPUS_DIR)
        if diagnosable(case) and (not args.case or case.id in args.case)
    ]
    requests = [
        request
        for case in cases
        for framework in case.frameworks
        for request in requests_of(case, framework)
    ] + [
        request
        for framework in dict.fromkeys(
            chain.from_iterable(case.frameworks for case in cases)
        )
        for request in templates_of(framework)
    ]
    write(args.folder, requests)
    print(f"{len(requests)} requests of {len(cases)} cases in {args.folder}")
    for path in args.holds:
        held = holders(path, requests)
        print(f"{path}:" if held else f"{path}: no request holds a text of it")
        for node, count in sorted(held.items()):
            print(f"  {node}: {count} requests")
    return 0


if __name__ == "__main__":
    # The run that ends at the scripted critic logs its failure each time.
    logging.disable(logging.CRITICAL)
    raise SystemExit(main())

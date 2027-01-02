"""A check of Rego rules for their authors, on the parsed form that OPA gives.

It gives each name of a rule the kinds that its value can have, and refuses a
rule whose kinds do not agree, such as a misspelt field or a value of another
closed set. It reads the kinds from the types of :mod:`katra.rule_input` and from
:data:`~katra.assertions.REGISTRY`. It is a help for an author and no protection:
:mod:`katra.rego_rules` holds that.

A function states the kinds of its parameters in a comment, such as
``# kinds: f(x: #flow|#principal, why: "a"|"b", flow: Flow, rows: *#fact)``.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import types
import typing
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple, get_args, get_origin

from pydantic import TypeAdapter

from katra import rule_input
from katra.assertions import ABSENT, REGISTRY, PredicateName
from tests.factories import HANG_SECONDS

OPA = os.environ.get("OPA") or shutil.which("opa")


class Atom(NamedTuple):
    """One kind that a value can have: ``is_`` names it, and ``of`` holds the
    text of a literal, the kind of an ID, a record type, the kinds inside a list
    or a map, or the keys of an object."""

    is_: str
    of: Any = None


#: The kinds that one value can have.
Kind = frozenset[Atom]
TEXT, NUMBER, YES_OR_NO = Atom("text"), Atom("number"), Atom("yes or no")

#: The kind of ID of each subject type that is not an element.
SUBJECTS = {
    "interaction": "flow",
    "principal": "principal",
    "credential": "credential",
}


class RuleRefused(ValueError):
    """A rule that the check refuses."""


def kind(*atoms: Atom) -> Kind:
    return frozenset(atoms)


def list_of(inner: Kind) -> Kind:
    return kind(Atom("list", inner))


def of_type(hint: Any) -> Kind:
    """The kinds of a type of :mod:`katra.rule_input`."""
    origin, args = get_origin(hint), get_args(hint)
    if origin is typing.NotRequired:
        return of_type(args[0])
    if origin is typing.Annotated:
        return kind(Atom("id", args[1]))
    if origin is typing.Literal:
        return kind(*(Atom("literal", one) for one in args))
    if origin in (typing.Union, types.UnionType):
        return frozenset().union(*map(of_type, args))
    if origin is list:
        return list_of(of_type(args[0]))
    if origin is dict and get_origin(args[1]) is dict:
        return kind(Atom("facts"))
    if origin is dict:
        return kind(Atom("map", (of_type(args[0]), of_type(args[1]))))
    if typing.is_typeddict(hint):
        return kind(Atom("record", hint))
    return kind({str: TEXT, int: NUMBER, bool: YES_OR_NO}[hint])


def id_kind(subject: str) -> str:
    return SUBJECTS.get(subject, "element")


def fact_value(predicate: str) -> Kind:
    """The kinds of the value of a fact."""
    row = REGISTRY[typing.cast(PredicateName, predicate)]
    if row.refers_to:
        return kind(*(Atom("id", id_kind(one)) for one in row.refers_to))
    if row.terms:
        return kind(*(Atom("literal", term) for term in (*row.terms, ABSENT)))
    return kind(TEXT)


def fits(one: Atom, other: Atom) -> bool:
    return one == other or {one.is_, other.is_} == {"text", "literal"}


def within(one: Kind, other: Kind) -> bool:
    """Whether each kind of ``one`` is a kind of ``other``."""
    return all(any(fits(a, b) for b in other) for a in one)


def words(found: Kind) -> str:
    return " or ".join(sorted(f"{one.is_} {one.of or ''}".strip() for one in found))


def parse(text: str, folder: Path) -> dict[str, Any]:
    """The parsed form of ``text``, after OPA's own strict check of it with the
    schema of the document."""
    rules, schema = folder / "rules.rego", folder / "schema.json"
    rules.write_text(text, encoding="utf-8")
    schema.write_text(json.dumps(TypeAdapter(rule_input.Document).json_schema()))
    _opa("check", "--strict", "--schema", str(schema), str(rules))
    return json.loads(_opa("parse", "--format", "json", str(rules)))


def _opa(*args: str) -> str:
    assert OPA is not None, "no OPA program; set OPA to its path"
    done = subprocess.run(
        [OPA, *args], capture_output=True, text=True, timeout=HANG_SECONDS, check=False
    )
    if done.returncode:
        raise RuleRefused(done.stderr or done.stdout)
    return done.stdout


DECLARED = re.compile(r"^# kinds: (\w+)\((.*)\)$", re.MULTILINE)


def _declared(text: str) -> Kind:
    """The kinds that one alternative of a declaration names."""
    if text.startswith("*"):
        return list_of(_declared(text[1:]))
    if text.startswith("#"):
        return kind(Atom("id", text[1:]))
    if text.startswith('"'):
        return kind(Atom("literal", text.strip('"')))
    return of_type(getattr(rule_input, text))


#: The names that a body gives: the kinds of each one, and the path that it
#: stands for.
Names = dict[str, tuple[Kind, str]]


class RuleCheck:
    """The check of one module."""

    def __init__(self, text: str, folder: Path) -> None:
        self.parameters = {
            name: [
                [_declared(one) for one in part.split(":")[1].strip().split("|")]
                for part in parts.split(",")
            ]
            for name, parts in DECLARED.findall(text)
        }
        self.rules: dict[str, list[Any]] = {}
        for rule in parse(text, folder)["rules"]:
            held: Any = rule
            while held:
                self.rules.setdefault(held["head"]["ref"][0]["value"], []).append(held)
                held = held.get("else")
        self.found: dict[str, Kind] = {}
        for name in self.rules:
            self.rule(name)

    def rule(self, name: str) -> Kind:
        """Check each body of the rule ``name``, and give the kinds of its value."""
        if name not in self.found:
            found = [
                self._head(rule, names)
                for rule in self.rules[name]
                for names in self._calls(name, rule)
            ]
            self.found[name] = frozenset().union(*found)
        return self.found[name]

    def _calls(self, name: str, rule: Any) -> Iterable[Names]:
        args = [one["value"] for one in rule["head"].get("args", [])]
        if len(args) != len(self.parameters.get(name, [])):
            raise RuleRefused(f"{name}: declare the kinds of its parameters")
        for kinds in itertools.product(*self.parameters.get(name, [])):
            yield {arg: (one, arg) for arg, one in zip(args, kinds, strict=True)}

    def _head(self, rule: Any, names: Names) -> Kind:
        names, tested = self._body(rule["body"], names, set())
        head = rule["head"]
        listed = "value" not in head
        term = head["key"] if listed else head["value"]
        value = self.of(term, names, tested)
        if listed:
            value = list_of(value)
        parts = head["ref"][1:]
        for part in reversed(parts):
            value = kind(Atom("map", (self.of(part, names, tested), value)))
        if head["ref"][0]["value"] == "leads" and parts:
            self._leads(value)
        return value

    def _leads(self, value: Kind) -> None:
        """Refuse leads of another shape than the one of the engine's answer."""
        (by_rule,) = value
        for lead in self.inside(by_rule.of[1], "leads"):
            keys = dict(lead.of) if lead.is_ == "object" else {}
            if "elements" not in keys or keys.keys() - {
                "elements",
                "facts",
                "joins",
                "shared",
            }:
                raise RuleRefused(f"a lead holds {sorted(keys)}")
            if not all(
                one.is_ == "id" for one in self.inside(keys["elements"], "elements")
            ):
                raise RuleRefused(f"the elements are {words(keys['elements'])}")

    # --- The conditions of a body ---

    def _body(
        self, body: Any, names: Names, tested: set[str]
    ) -> tuple[Names, set[str]]:
        """The names that ``body`` gives, and the optional fields that it tests."""
        names, tested = dict(names), set(tested)
        equal: dict[str, str] = {}
        for expr in body:
            terms = expr["terms"]
            if isinstance(terms, dict) and "symbols" in terms:
                for symbol in terms["symbols"]:
                    self._some(symbol["value"][1:], names, tested)
            elif isinstance(terms, dict) and "domain" in terms:
                inner = dict(names)
                pair = (terms["key"], terms["value"], terms["domain"])
                self._some([one for one in pair if one], inner, tested)
                self._body(terms["body"], inner, tested)
            elif isinstance(terms, dict):
                self._test(terms, names, tested)
                if not expr.get("negated"):
                    tested.add(self.text(terms, names))
            elif self._is_new(terms, names):
                value = self.of(terms[2], names, tested)
                names[terms[1]["value"]] = value, self.text(terms[2], names)
            else:
                self.call(terms, names, tested)
                if not expr.get("negated"):
                    self._narrow(terms, names, equal)
        return names, tested

    def _is_new(self, terms: Any, names: Names) -> bool:
        return (
            self._name(terms[0]) in ("assign", "eq")
            and terms[1]["type"] == "var"
            and terms[1]["value"] not in names
        )

    def _some(self, terms: Any, names: Names, tested: set[str]) -> None:
        """Give the names of ``some key, value in source``."""
        *given, source = terms
        listed = self.of(source, names, tested)
        names[given[-1]["value"]] = self.inside(listed, "some"), given[-1]["value"]
        if len(given) == 2:
            keys = [self._keys(one) for one in listed]
            names[given[0]["value"]] = frozenset().union(*keys), given[0]["value"]

    @staticmethod
    def _keys(atom: Atom) -> Kind:
        if atom.is_ == "map":
            return atom.of[0]
        if atom.is_ == "facts":
            return kind(*(Atom("id", one) for one in ("element", *SUBJECTS.values())))
        return kind(NUMBER)

    def _test(self, term: Any, names: Names, tested: set[str]) -> None:
        """A term alone is a test: of a yes or no, or that a part is there."""
        text = self.text(term, names)
        found = self.of(term, names, tested | {text})
        if any(one.is_ in ("text", "literal", "number", "id") for one in found):
            raise RuleRefused(f"{text} is {words(found)} and no yes or no")

    def _narrow(self, terms: Any, names: Names, equal: dict[str, str]) -> None:
        """Keep only the records whose field can hold the literal that a body
        compares it with, and refuse two literals for one field."""
        if self._name(terms[0]) not in ("equal", "eq") or terms[2]["type"] != "string":
            return
        path, literal = self.text(terms[1], names), terms[2]["value"]
        if equal.setdefault(path, literal) != literal:
            raise RuleRefused(f"{path} cannot be {equal[path]} and {literal}")
        owner, _, field = path.rpartition(".")
        for name, (found, text) in names.items():
            if text == owner:
                names[name] = (
                    frozenset(
                        one
                        for one in found
                        if one.is_ != "record"
                        or Atom("literal", literal)
                        in of_type(typing.get_type_hints(one.of).get(field, str))
                        or field != "type"
                    ),
                    text,
                )

    # --- The kinds of a term ---

    @staticmethod
    def _name(term: Any) -> str:
        return ".".join(str(part["value"]) for part in term["value"])

    def text(self, term: Any, names: Names) -> str:
        """One spelling for one value, with each second name written out."""
        if term["type"] == "var":
            return names[term["value"]][1] if term["value"] in names else term["value"]
        if term["type"] == "ref":
            head, *rest = term["value"]
            out = self.text(head, names)
            for part in rest:
                simple = part["type"] == "string"
                out += f".{part['value']}" if simple else f"[{self.text(part, names)}]"
            return out
        return json.dumps(term["value"])

    def of(self, term: Any, names: Names, tested: set[str]) -> Kind:
        """The kinds of ``term``."""
        value = term["value"]

        def inner(part: Any) -> Kind:
            return self.of(part, names, tested)

        match term["type"]:
            case "string":
                return kind(Atom("literal", value))
            case "number":
                return kind(NUMBER)
            case "boolean":
                return kind(YES_OR_NO)
            case "var" if value in names:
                return names[value][0]
            case "var":
                return self.rule(value)
            case "ref":
                return self._ref(value, names, tested)
            case "call":
                return self.call(value, names, tested)
            case "array" | "set":
                return list_of(frozenset().union(*map(inner, value)))
            case "object":
                return kind(
                    Atom("object", tuple((k["value"], inner(v)) for k, v in value))
                )
            case "arraycomprehension" | "setcomprehension":
                given, known = self._body(value["body"], names, tested)
                return list_of(self.of(value["term"], given, known))
            case other:
                raise RuleRefused(f"the check does not read {other}")

    def _ref(self, path: Any, names: Names, tested: set[str]) -> Kind:
        head, *rest = path
        if head["value"] == "input":
            found, text = kind(Atom("record", rule_input.Document)), "input"
        elif head["type"] == "var":
            found, text = self.of(head, names, tested), self.text(head, names)
        else:
            found, text = self.of(head, names, tested), "value"
        for part in rest:
            steps = [self._step(one, part, text, names, tested) for one in found]
            held = [step for step in steps if step is not None]
            if not held:
                raise RuleRefused(f"{self.text(part, names)} is no key of {text}")
            found = frozenset().union(*held)
            simple = part["type"] == "string"
            text += f".{part['value']}" if simple else f"[{self.text(part, names)}]"
        return found

    def _step(
        self, at: Atom, part: Any, text: str, names: Names, tested: set[str]
    ) -> Kind | None:
        """The kinds of one more part of a path, or ``None`` where a map has no
        such key: a rule with several heads gives several maps."""
        match at.is_:
            case "record":
                return self._field(at.of, part, text, tested)
            case "object" if part["value"] in dict(at.of):
                return dict(at.of)[part["value"]]
        key = self.of(part, names, tested)
        match at.is_:
            case "list" if key == kind(NUMBER):
                return at.of
            case "map":
                keys, held = at.of
                return held if within(key, keys) or within(keys, key) else None
            case "facts" if all(one.is_ == "id" for one in key):
                return kind(Atom("facts of", key))
            case "facts of":
                return frozenset().union(*(self._rows(at.of, one) for one in key))
        raise RuleRefused(f"{text} is {at.is_}, and {self.text(part, names)} is no key")

    @staticmethod
    def _field(record: Any, part: Any, text: str, tested: set[str]) -> Kind:
        hints = typing.get_type_hints(record, include_extras=True)
        name = part["value"]
        if part["type"] != "string" or name not in hints:
            raise RuleRefused(
                f"no field {name} in {record.__name__}, which {text} can be"
            )
        optional = get_origin(hints[name]) is typing.NotRequired
        if optional and f"{text}.{name}" not in tested:
            raise RuleRefused(f"test {text}.{name} before its use")
        return of_type(hints[name])

    @staticmethod
    def _rows(subjects: Kind, predicate: Atom) -> Kind:
        """The facts of a predicate about ``subjects``."""
        if predicate.is_ != "literal" or predicate.of not in REGISTRY:
            raise RuleRefused(f"no predicate {predicate.of}")
        held = {id_kind(one) for one in REGISTRY[predicate.of].subjects}
        if not any(one.of in held for one in subjects):
            raise RuleRefused(f"{predicate.of} is no fact of {words(subjects)}")
        row = (
            ("id", kind(Atom("id", "fact"))),
            ("value", fact_value(predicate.of)),
        )
        return list_of(kind(Atom("object", row)))

    # --- Calls ---

    @staticmethod
    def inside(found: Kind, what: str) -> Kind:
        """The kinds inside a list or a map."""
        inner: Kind = frozenset()
        for one in found:
            if one.is_ not in ("list", "map", "facts"):
                raise RuleRefused(f"{what} of {words(found)}, which is no list")
            if one.is_ != "facts":
                inner |= one.of if one.is_ == "list" else one.of[1]
        return inner

    def agree(self, one: Kind, other: Kind, text: str) -> None:
        if not (within(one, other) or within(other, one)):
            raise RuleRefused(f"{text}: {words(one)} against {words(other)}")

    def call(self, terms: Any, names: Names, tested: set[str]) -> Kind:
        name, args = self._name(terms[0]), terms[1:]
        kinds = [self.of(arg, names, tested) for arg in args]
        text = f"{name}({', '.join(self.text(arg, names) for arg in args)})"
        match name:
            case "equal" | "eq" | "neq":
                self.agree(kinds[0], kinds[1], text)
                return kind(YES_OR_NO)
            case "gt" | "gte" | "lt" | "lte":
                if set(kinds) != {kind(NUMBER)}:
                    raise RuleRefused(f"{text} compares no two numbers")
                return kind(YES_OR_NO)
            case "internal.member_2":
                self.agree(kinds[0], self.inside(kinds[1], name), text)
                return kind(YES_OR_NO)
            case "minus":
                self.agree(
                    self.inside(kinds[0], name), self.inside(kinds[1], name), text
                )
                return kinds[0]
            case "count":
                self.inside(kinds[0], name)
                return kind(NUMBER)
            case "sort" | "array.slice":
                return list_of(self.inside(kinds[0], name))
            case "array.concat":
                return list_of(
                    self.inside(kinds[0], name) | self.inside(kinds[1], name)
                )
            case "object.union":
                return kind(
                    *(
                        Atom("object", tuple((dict(one.of) | dict(two.of)).items()))
                        for one in kinds[0]
                        for two in kinds[1]
                    )
                )
        if name not in self.parameters:
            raise RuleRefused(f"the check does not read the function {name}")
        for given, allowed in zip(kinds, self.parameters[name], strict=True):
            if not within(given, frozenset().union(*allowed)):
                raise RuleRefused(f"{text} gets {words(given)}")
        return self.rule(name)

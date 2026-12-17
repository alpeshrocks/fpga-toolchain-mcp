"""A streaming reader for Value Change Dump files (IEEE 1364, four-state).

A waveform dump is the largest artefact a simulation produces and the least
suitable thing to hand to a model whole. This reader makes one pass over the
file, keeps state only for the signals that were asked for, and returns their
value at the start of a time window plus the changes inside it.

The format is word-based, not line-based: a declaration may span lines and a
vector change is two tokens. The reader therefore tokenises on whitespace and
runs a small state machine, which also copes with dumps from tools that wrap
lines differently from Icarus Verilog.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import TextIO

_SCALAR_VALUES = frozenset("01xXzZuUwWlLhH-")
_VECTOR_PREFIXES = frozenset("bBrRsS")
_BODY_BLOCKS = frozenset({"$dumpvars", "$dumpall", "$dumpon", "$dumpoff"})
_RANGE = re.compile(r"\[(-?\d+)(?::(-?\d+))?\]$")
_UNSIZED_KINDS = frozenset({"real", "realtime", "string"})


class VcdError(ValueError):
    """The file is not a well-formed VCD."""


@dataclass(frozen=True)
class Variable:
    name: str
    """Full hierarchical name, scopes joined with dots, without the range."""
    kind: str
    width: int
    code: str
    msb: int | None = None
    lsb: int | None = None


@dataclass
class Header:
    timescale: str | None = None
    variables: list[Variable] = field(default_factory=list)


@dataclass(frozen=True)
class Selection:
    """One requested signal resolved to a variable, optionally a bit slice."""

    requested: str
    variable: Variable
    high: int | None = None
    low: int | None = None

    @property
    def width(self) -> int:
        if self.high is None or self.low is None:
            return self.variable.width
        return abs(self.high - self.low) + 1


@dataclass
class Trace:
    name: str
    width: int
    initial_value: str | None = None
    transitions: list[tuple[int, str]] = field(default_factory=list)
    truncated: bool = False


@dataclass
class Summary:
    timescale: str | None
    end_time: int
    traces: list[Trace]
    unknown: list[str]
    available: list[str]


def _tokens(lines: Iterable[str]) -> Iterator[str]:
    for line in lines:
        yield from line.split()


def _skip_to_end(tokens: Iterator[str]) -> list[str]:
    body: list[str] = []
    for word in tokens:
        if word == "$end":
            return body
        body.append(word)
    raise VcdError("unterminated declaration: missing $end")


def read_header(tokens: Iterator[str]) -> Header:
    """Consume declarations up to and including `$enddefinitions $end`."""
    header = Header()
    scopes: list[str] = []
    for word in tokens:
        if word == "$enddefinitions":
            _skip_to_end(tokens)
            return header
        if word == "$scope":
            body = _skip_to_end(tokens)
            if len(body) < 2:
                raise VcdError("malformed $scope")
            scopes.append(body[1])
        elif word == "$upscope":
            _skip_to_end(tokens)
            if scopes:
                scopes.pop()
        elif word == "$timescale":
            header.timescale = "".join(_skip_to_end(tokens))
        elif word == "$var":
            body = _skip_to_end(tokens)
            if len(body) < 4:
                raise VcdError("malformed $var")
            kind, width_text, code = body[0], body[1], body[2]
            try:
                width = int(width_text)
            except ValueError:
                raise VcdError(f"malformed $var width {width_text!r}") from None
            reference = "".join(body[3:])
            msb: int | None = None
            lsb: int | None = None
            ranged = _RANGE.search(reference)
            if ranged is not None:
                reference = reference[: ranged.start()]
                msb = int(ranged.group(1))
                lsb = int(ranged.group(2)) if ranged.group(2) is not None else msb
            name = ".".join([*scopes, reference])
            header.variables.append(Variable(name, kind, max(width, 1), code, msb, lsb))
        elif word.startswith("$"):
            _skip_to_end(tokens)
        else:
            raise VcdError(f"unexpected word {word!r} before $enddefinitions")
    raise VcdError("missing $enddefinitions")


def resolve(header: Header, requested: list[str]) -> tuple[list[Selection], list[str]]:
    """Match requested names to variables.

    A name matches a variable by its full hierarchical name or, if that is
    unambiguous, by a dotted suffix of it (`dut.count`, or just `count`). A
    trailing `[n]` or `[m:n]` selects bits of a vector. A name that matches
    nothing, or more than one distinct signal, is returned as unknown.
    """
    by_name: dict[str, list[Variable]] = {}
    for variable in header.variables:
        parts = variable.name.split(".")
        for start in range(len(parts)):
            by_name.setdefault(".".join(parts[start:]), []).append(variable)

    def lookup(name: str) -> Variable | None:
        candidates = by_name.get(name, [])
        # The same net is often dumped in several scopes under one identifier
        # code; that is one signal, not an ambiguity.
        codes = {candidate.code for candidate in candidates}
        if len(codes) != 1:
            return None
        exact = [candidate for candidate in candidates if candidate.name == name]
        return exact[0] if exact else min(candidates, key=lambda v: len(v.name))

    selections: list[Selection] = []
    unknown: list[str] = []
    for name in requested:
        whole = lookup(name)
        if whole is not None:
            selections.append(Selection(name, whole))
            continue
        ranged = _RANGE.search(name)
        base: Variable | None = lookup(name[: ranged.start()]) if ranged is not None else None
        if ranged is None or base is None or base.msb is None or base.lsb is None:
            unknown.append(name)
            continue
        high = int(ranged.group(1))
        low = int(ranged.group(2)) if ranged.group(2) is not None else high
        bounds = (min(base.msb, base.lsb), max(base.msb, base.lsb))
        if not (bounds[0] <= high <= bounds[1] and bounds[0] <= low <= bounds[1]):
            unknown.append(name)
            continue
        selections.append(Selection(name, base, high, low))
    return selections, unknown


def _extend(value: str, width: int) -> str:
    """Left-extend a vector value to its declared width (IEEE 1364 rule)."""
    value = value.lower()
    if len(value) >= width:
        return value[-width:]
    fill = value[0] if value[:1] in ("x", "z") else "0"
    return fill * (width - len(value)) + value


def _slice(value: str, selection: Selection) -> str:
    variable = selection.variable
    if selection.high is None or selection.low is None:
        return value
    assert variable.msb is not None
    assert variable.lsb is not None
    descending = variable.msb >= variable.lsb

    def offset(bit: int) -> int:
        assert variable.msb is not None
        return (variable.msb - bit) if descending else (bit - variable.msb)

    first, last = sorted((offset(selection.high), offset(selection.low)))
    return value[first : last + 1]


def summarize(
    stream: TextIO,
    signals: list[str],
    *,
    start: int,
    end: int,
    max_transitions: int = 200,
) -> Summary:
    """Summarise selected signals of a VCD between `start` and `end` inclusive.

    Times are in the dump's own timescale units. Memory use is independent of
    the size of the dump: it is bounded by the number of selected signals
    times `max_transitions`.
    """
    if start > end:
        raise ValueError("start must not be after end")
    tokens = _tokens(stream)
    header = read_header(tokens)
    selections, unknown = resolve(header, signals)

    by_code: dict[str, list[int]] = {}
    for index, selection in enumerate(selections):
        by_code.setdefault(selection.variable.code, []).append(index)
    traces = [Trace(name=s.requested, width=s.width) for s in selections]
    current: list[str | None] = [None] * len(selections)

    def change(time: int, code: str, raw: str) -> None:
        for index in by_code.get(code, ()):
            selection = selections[index]
            if selection.variable.kind in _UNSIZED_KINDS:
                value = raw
            else:
                value = _slice(_extend(raw, selection.variable.width), selection)
            if value == current[index]:
                continue
            current[index] = value
            trace = traces[index]
            opening = time == start and trace.initial_value is None and not trace.transitions
            if time < start or opening:
                # A signal first driven at the window's opening instant has no
                # earlier value: that value is what the window starts with.
                trace.initial_value = value
            elif len(trace.transitions) < max_transitions:
                trace.transitions.append((time, value))
            else:
                trace.truncated = True

    time = 0
    last_time = 0
    for word in tokens:
        first = word[0]
        if first == "#":
            try:
                time = int(word[1:])
            except ValueError:
                raise VcdError(f"malformed timestamp {word!r}") from None
            last_time = max(last_time, time)
            if time > end:
                break
        elif first in _VECTOR_PREFIXES:
            code = next(tokens, None)
            if code is None:
                raise VcdError("vector value without an identifier code")
            if code in by_code:
                change(time, code, word[1:])
        elif first in _SCALAR_VALUES:
            code = word[1:]
            if code in by_code:
                change(time, code, first)
        elif word == "$comment":
            _skip_to_end(tokens)
        elif word in _BODY_BLOCKS or word == "$end":
            continue
        else:
            raise VcdError(f"unexpected word {word!r} in value changes")

    # Past the window only the final timestamp matters; scan for it line by
    # line, which is several times faster than tokenising.
    for line in stream:
        if line.startswith("#"):
            try:
                last_time = max(last_time, int(line[1:].strip()))
            except ValueError:
                continue

    available: list[str] = []
    if unknown:
        seen: set[str] = set()
        for variable in header.variables:
            if variable.name not in seen:
                seen.add(variable.name)
                available.append(variable.name)
    return Summary(header.timescale, last_time, traces, unknown, available[:200])

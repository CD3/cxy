"""Read the CMake generator expressions that a project's settings use, as conditions.

Only the forms that a [when] table can say are read: ``$<$<CXX_COMPILER_ID:MSVC>:/W4>``,
``$<$<PLATFORM_ID:Windows>:...>`` and ``$<$<CONFIG:Debug>:...>``, combined with ``$<AND:...>``,
``$<OR:...>`` and ``$<NOT:...>``. ``$<COMPILE_LANGUAGE:CXX>`` always holds, since cxy compiles
only C++, and ``$<BUILD_INTERFACE:...>`` is its value.

Some conditions were settled when CMake read the project: ``$<BOOL:...>`` of a variable that
CMake has already replaced by its value, and ``$<TARGET_EXISTS:...>``, given which targets
existed. They are read as they turned out, and the entry says so, since they may turn out
otherwise elsewhere: ``settled`` tells.
"""

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from cxy.core import conditions
from cxy.core.conditions import All, Any, Condition, Is, Not
from cxy.core.errors import CxyError

_COMPILERS = {cmake: conan for conan, cmake in conditions.COMPILERS.items()}
_SYSTEMS = {cmake: conan for conan, cmake in conditions.SYSTEMS.items()}
_BUILD_TYPES: dict[str, str] = {name.lower(): name for name in conditions.BUILD_TYPES}


class Unreadable(Exception):
    """A generator expression that a [when] table cannot say."""


@dataclass(frozen=True)
class Entry:
    """A value of a setting, and when it applies: always if the condition is None."""

    value: str
    condition: Condition | None = None


def read(item: str, exists: Mapping[str, bool] | None = None) -> Entry | None:
    """Read one item of a property, or return None if it never applies to cxy's builds.

    ``exists`` says which targets that ``$<TARGET_EXISTS:...>`` asks about existed. Raises
    Unreadable for what cannot be said in cxy.toml.
    """
    if "$<" not in item:
        return Entry(item)
    if not (item.startswith("$<") and item.endswith(">") and _closes_at_end(item)):
        raise Unreadable(item)
    head, separator, rest = _partition(item[2:-1], ":")
    if not separator:
        raise Unreadable(item)
    if head.startswith("$<"):
        holds = _condition(head, exists or {})
        if holds is False:
            return None
        inner = read(rest, exists)
        if inner is None:
            return None
        if holds is True:
            return inner
        if inner.condition is not None:
            holds = All((holds, inner.condition))
        if not _possible(holds):
            return None
        return Entry(inner.value, holds)
    if head in ("BUILD_INTERFACE", "BUILD_LOCAL_INTERFACE"):
        return read(rest, exists)
    if head == "INSTALL_INTERFACE":
        return None
    raise Unreadable(item)


def text(condition: Condition) -> str:
    """Write a condition as a [when] table names it, with shorthands where there are some."""
    for name, shorthand in conditions.SHORTHANDS.items():
        if shorthand == condition:
            return name
    match condition:
        case Is(key, value):
            return f'{key} = "{value}"'
        case All(parts):
            return f"all({', '.join(map(text, parts))})"
        case Any(parts):
            return f"any({', '.join(map(text, parts))})"
        case Not(part):
            return f"not({text(part)})"


def rejoin(items: Iterable[str]) -> Iterator[str]:
    """Undo the splitting of a property at semicolons inside generator expressions, which
    CMake's lists don't know about."""
    pending = ""
    for item in items:
        pending = f"{pending};{item}" if pending else item
        if pending.count("$<") <= pending.count(">") or "$<" not in pending:
            yield pending
            pending = ""
    if pending:
        yield pending


def settled(item: str) -> bool:
    """Whether an item that could be read has conditions that CMake settled when it read the
    project, which may turn out otherwise elsewhere."""
    return re.search(r"\$<(BOOL|TARGET_EXISTS):", item) is not None


def _condition(expression: str, exists: Mapping[str, bool]) -> Condition | bool:
    if not (expression.startswith("$<") and expression.endswith(">")):
        raise Unreadable(expression)
    name, _, argument = _partition(expression[2:-1], ":")
    arguments = _split(argument, ",") if argument else []
    match name:
        case "BOOL" if "$<" not in argument and "${" not in argument:
            return _true(argument)
        case "TARGET_EXISTS" if argument in exists:
            return exists[argument]
        case "CXX_COMPILER_ID":
            return _one_of("compiler", arguments, _COMPILERS, expression)
        case "PLATFORM_ID":
            return _one_of("os", arguments, _SYSTEMS, expression)
        case "CONFIG":
            return _one_of("build_type", [a.lower() for a in arguments], _BUILD_TYPES, expression)
        case "COMPILE_LANGUAGE":
            return "CXX" in arguments
        case "AND" | "OR":
            parts = [_condition(a, exists) for a in arguments]
            if name == "AND":
                if False in parts:
                    return False
                kept = tuple(p for p in parts if not isinstance(p, bool))
                return All(kept) if len(kept) > 1 else (kept[0] if kept else True)
            if True in parts:
                return True
            kept = tuple(p for p in parts if not isinstance(p, bool))
            return Any(kept) if len(kept) > 1 else (kept[0] if kept else False)
        case "NOT" if len(arguments) == 1:
            part = _condition(arguments[0], exists)
            return (not part) if isinstance(part, bool) else Not(part)
        case "1" | "0" if not arguments:
            return name == "1"
    raise Unreadable(expression)


_FALSE = {"", "0", "OFF", "NO", "FALSE", "N", "IGNORE", "NOTFOUND"}


def _true(value: str) -> bool:
    """Whether CMake takes a value as true, as $<BOOL:...> does."""
    value = value.upper()
    return value not in _FALSE and not value.endswith("-NOTFOUND")


def _one_of(
    key: str, values: Sequence[str], known: Mapping[str, str], expression: str
) -> Condition:
    if not values or any(value not in known for value in values):
        raise Unreadable(expression)
    parts = tuple(Is(key, known[value]) for value in values)
    return parts[0] if len(parts) == 1 else Any(parts)


def _possible(condition: Condition) -> bool:
    try:
        conditions.parse(text(condition))
    except CxyError:
        return False
    return True


def _separators(text: str, separator: str) -> Iterator[int]:
    """The positions of separators outside nested generator expressions."""
    depth = 0
    index = 0
    while index < len(text):
        if text.startswith("$<", index):
            depth += 1
            index += 2
            continue
        if text[index] == ">" and depth:
            depth -= 1
        elif text[index] == separator and not depth:
            yield index
        index += 1


def _partition(text: str, separator: str) -> tuple[str, str, str]:
    index = next(_separators(text, separator), None)
    if index is None:
        return text, "", ""
    return text[:index], separator, text[index + 1 :]


def _split(text: str, separator: str) -> list[str]:
    parts, start = [], 0
    for index in _separators(text, separator):
        parts.append(text[start:index])
        start = index + 1
    return [*parts, text[start:]]


def _closes_at_end(item: str) -> bool:
    """Whether the generator expression that starts the item ends with it."""
    depth = 0
    index = 0
    while index < len(item):
        if item.startswith("$<", index):
            depth += 1
            index += 2
            continue
        if item[index] == ">" and depth:
            depth -= 1
            if not depth:
                return index == len(item) - 1
        index += 1
    return False

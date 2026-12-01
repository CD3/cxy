"""Files that CMake configures from templates, as [configure.files] declares them.

cxy finds a template's references with the same patterns that CMake's configure_file uses, so
that it can report a variable that nothing sets, which CMake would quietly replace with nothing.
Since every value is in cxy.toml, it can also perform each step of a chain, to check the next.
"""

import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from cxy.core.errors import CxyError
from cxy.core.manifest import ConfiguredFile, Manifest

DIRECTORY = "configured"
"""Where configured files go, in the build tree."""

# CMake scans from left to right and continues after each match, as re.finditer does.
_AT = re.compile(r"@([A-Za-z_0-9/.+-]+)@")
_VARIABLE = re.compile(r"\$\{([A-Za-z_0-9/.+-]+)\}")
_NESTED = re.compile(r"\$\{[^}\n]*\$\{")
_DEFINE = re.compile(r"#([ \t]*)cmakedefine(01)?[ \t]+([A-Za-z_0-9]*)")
_FALSE = {"", "0", "OFF", "FALSE", "N", "NO", "IGNORE", "NOTFOUND"}


_CMAKE_VERSION = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?")


def cmake_version(version: str) -> str | None:
    """The part of a package version that CMake's project(VERSION) takes: up to four numbers,
    so 1.4 of 1.4-rc1. None if the version doesn't start with a number."""
    match = _CMAKE_VERSION.match(version)
    return None if match is None else match[0]


def builtins(name: str, version: str) -> dict[str, str]:
    """The values that templates get without [configure.values], which can override them.

    PROJECT_NAME and the PROJECT_VERSION ones are what project() sets in the CMakeLists.txt that
    cxy writes, with only the parts that the version has. CXY_VERSION is the version as written,
    with any suffix that CMake doesn't allow, such as -rc1.
    """
    values = {"PROJECT_NAME": name, "CXY_VERSION": version}
    numbers = cmake_version(version)
    if numbers is not None:
        values["PROJECT_VERSION"] = numbers
        parts = ("MAJOR", "MINOR", "PATCH", "TWEAK")
        for part, number in zip(parts, numbers.split("."), strict=False):
            values[f"PROJECT_VERSION_{part}"] = number
    return values


def values(manifest: Manifest) -> dict[str, str]:
    """The values that templates get: the built-in ones, and [configure.values] over them."""
    return {**builtins(manifest.name, manifest.version), **manifest.configure_values}


def directory(manifest: Manifest, entry: ConfiguredFile) -> str:
    """The directory of an entry's output, relative to the build tree: the target's for one
    that a component gets, or the entry's own for an intermediate."""
    if entry.into is None:
        return f"{DIRECTORY}/_steps/{entry.name}"
    target = next(c.target for c in manifest.components if c.where == entry.into)
    return f"{DIRECTORY}/{target}"


def output(manifest: Manifest, entry: ConfiguredFile) -> str:
    """An entry's output, relative to the build tree."""
    return f"{directory(manifest, entry)}/{entry.output}"


def include_directories(manifest: Manifest) -> dict[str, str]:
    """The directories that components get configured files in, by target."""
    targets = {c.where: c.target for c in manifest.components}
    return {
        targets[entry.into]: directory(manifest, entry)
        for entry in manifest.configured_files
        if entry.into is not None
    }


def check(root: Path, manifest: Manifest, *, resolved: bool) -> None:
    """Report configured files that cannot be configured as declared.

    A ``resolved`` manifest is for one configuration: its values are all there are, and each
    step of a chain is performed to check the next. Otherwise a name set by any [when] table
    counts as set, and only the templates in the project are checked.
    """
    declared = manifest.declared or manifest
    anywhere = set(values(declared))
    for conditional in declared.when:
        anywhere.update(conditional.values)
    given = values(manifest)
    needed = set(given) if resolved else anywhere
    by_where = {c.where: c for c in manifest.components}
    performed: dict[str, str] = {}
    for entry in manifest.configured_files:
        if entry.input is not None:
            source = entry.input
            path = root / entry.input
            if not path.is_file():
                raise CxyError(f"{entry.where}.input: there is no file {entry.input}")
            text = path.read_text(encoding="utf-8", errors="replace")
        elif entry.after in performed:
            source = f"the output of configure.files.{entry.after}"
            text = performed[entry.after]
        else:
            continue
        _check_references(entry, source, text, needed, anywhere)
        if resolved:
            performed[entry.name] = perform(entry, text, given)
        if entry.into is not None:
            component = by_where[entry.into]
            for include in dict.fromkeys(
                d for d in (component.include, component.directory) if d is not None
            ):
                hidden = PurePosixPath(include, entry.output)
                if (root / hidden).exists():
                    raise CxyError(
                        f'{entry.where}: #include "{entry.output}" would find {hidden} in the '
                        f"project, not the configured file"
                    )


def references(text: str, substitute: str) -> list[str]:
    """The names of the variables that a template uses, in order, once each."""
    if substitute == "none":
        return []
    names = [m[3] for m in _DEFINE.finditer(text)]
    names += [m[1] for m in _AT.finditer(text)]
    if substitute == "all":
        names += [m[1] for m in _VARIABLE.finditer(text)]
    return list(dict.fromkeys(names))


def _check_references(
    entry: ConfiguredFile, source: str, text: str, needed: set[str], anywhere: set[str]
) -> None:
    if entry.substitute == "none":
        return
    if entry.substitute == "all" and _NESTED.search(text):
        raise CxyError(
            f"{entry.where}: {source} has a nested ${{...${{...}}}}, which cxy can't check"
        )
    missing = [m[3] for m in _DEFINE.finditer(text) if m[3] not in anywhere]
    missing += [m[1] for m in _AT.finditer(text) if m[1] not in needed]
    if entry.substitute == "all":
        missing += [m[1] for m in _VARIABLE.finditer(text) if m[1] not in needed]
    if missing:
        names = ", ".join(dict.fromkeys(missing))
        raise CxyError(
            f"{entry.where}: {source} uses {names}, which [configure.values] does not set, so "
            "CMake would write nothing for it"
        )


def perform(entry: ConfiguredFile, text: str, values: Mapping[str, str]) -> str:
    """Return what configure_file would write for an entry, given the values."""
    if entry.substitute == "none":
        return text

    def value(name: str) -> str:
        found = values.get(name, "")
        return found.replace('"', '\\"') if entry.escape_quotes else found

    def is_on(name: str) -> bool:
        found = values.get(name)
        upper = (found or "").upper()
        return found is not None and upper not in _FALSE and not upper.endswith("-NOTFOUND")

    lines = []
    for line in text.splitlines(keepends=True):
        match = _DEFINE.search(line)
        if match is not None:
            space, zero_one, name = match[1], match[2], match[3]
            end = "\n" if line.endswith("\n") else ""
            if zero_one:
                line = (
                    f"{line[: match.start()]}#{space}define {name} {int(is_on(name))}"
                    + (line[match.end() :])
                )
            elif is_on(name):
                line = f"{line[: match.start()]}#{space}define {name}{line[match.end() :]}"
            else:
                line = f"/* #{space}undef {name} */{end}"
        lines.append(line)
    result = _AT.sub(lambda m: value(m[1]), "".join(lines))
    if entry.substitute == "all":
        result = _VARIABLE.sub(lambda m: value(m[1]), result)
    return result

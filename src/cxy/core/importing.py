"""Write a cxy.toml for an existing CMake and Conan project, without changing the project.

The project's own tools say what it builds: Conan resolves its recipe, and CMake configures
it with a File API query, in cxy's build directory. What cxy cannot build the same way is
reported, never silently dropped.
"""

import ast
import json
import os
import re
import shutil
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

import tomlkit

from cxy.core import closure, configuring, genex, imported, merging, pipeline, testing, tools
from cxy.core import manifest as manifests
from cxy.core.cmake import OPENMP
from cxy.core.errors import CxyError
from cxy.core.filetypes import is_cpp
from cxy.core.manifest import STANDARDS, ConfiguredFile, Kind, Layout, Manifest, OptionValue
from cxy.core.pipeline import BuildOptions
from cxy.core.project import Project, Sources

_CLIENT = "client-cxy"
_LIBRARIES = {"STATIC_LIBRARY", "SHARED_LIBRARY", "OBJECT_LIBRARY", "MODULE_LIBRARY"}
# Commands that give a target its own settings, rather than passing on a dependency's.
_DEFINITION_COMMANDS = {
    "add_compile_definitions",
    "add_definitions",
    "set_directory_properties",
    "set_property",
    "set_target_properties",
    "target_compile_definitions",
}
_OPTION_COMMANDS = {"add_compile_options", "set_property", "target_compile_options"}
_LINK_OPTION_COMMANDS = {"add_link_options", "set_property", "target_link_options"}
_LINKED_KINDS = {"EXECUTABLE", "SHARED_LIBRARY", "MODULE_LIBRARY"}
_STANDARD_COMMANDS = {"set_property", "set_target_properties", "target_compile_features"}
_CMAKE_OPTIONS_IGNORED = {"BUILD_TESTING"}
_TARGETS_FILE = "cxy-import-targets.json"
_CONFIGURED_FILE = "cxy-import-configured.jsonl"
# CMake's File API leaves out interface libraries without sources, and the links to them, so
# a file included by project() lists the targets once the top-level directory is done.
_TARGETS_HOOK = r"""# Written by cxy import.
get_property(_cxy_import_listing GLOBAL PROPERTY CXY_IMPORT_LISTING)
if(NOT _cxy_import_listing)
  set_property(GLOBAL PROPERTY CXY_IMPORT_LISTING ON)
  # Functions keep the policies they are defined with, not the project's.
  cmake_policy(PUSH)
  cmake_policy(VERSION 3.24)

  function(_cxy_import_quote out value)
    string(REPLACE "\\" "\\\\" value "${value}")
    string(REPLACE "\"" "\\\"" value "${value}")
    string(REPLACE "\n" "\\n" value "${value}")
    string(REPLACE "\r" "\\r" value "${value}")
    string(REPLACE "\t" "\\t" value "${value}")
    set(${out} "\"${value}\"" PARENT_SCOPE)
  endfunction()

  function(_cxy_import_array out)
    set(text "")
    set(separator "")
    foreach(item IN LISTS ARGN)
      _cxy_import_quote(item "${item}")
      string(APPEND text "${separator}${item}")
      set(separator ", ")
    endforeach()
    set(${out} "[${text}]" PARENT_SCOPE)
  endfunction()

  function(_cxy_import_property out target property)
    get_target_property(value "${target}" ${property})
    if(value STREQUAL "value-NOTFOUND")
      set(value "")
    endif()
    set(${out} "${value}" PARENT_SCOPE)
  endfunction()

  # The imported targets that a directory sees: its own, and those of the directories above
  # it. An imported target that find_package makes in a subdirectory is visible only there.
  function(_cxy_import_visible out directory)
    set(visible "")
    while(directory)
      get_property(imported DIRECTORY "${directory}" PROPERTY IMPORTED_TARGETS)
      list(APPEND visible ${imported})
      get_property(directory DIRECTORY "${directory}" PROPERTY PARENT_DIRECTORY)
    endwhile()
    set(${out} "${visible}" PARENT_SCOPE)
  endfunction()

  # Whether a name is a target where a directory's targets are.
  function(_cxy_import_is_target out name visible)
    list(FIND visible "${name}" index)
    if(TARGET "${name}" OR NOT index EQUAL -1)
      set(${out} TRUE PARENT_SCOPE)
    else()
      set(${out} FALSE PARENT_SCOPE)
    endif()
  endfunction()

  # The targets that a target links, by their real names.
  function(_cxy_import_links out target type directory)
    _cxy_import_visible(visible "${directory}")
    if(type STREQUAL "INTERFACE_LIBRARY")
      _cxy_import_property(items "${target}" INTERFACE_LINK_LIBRARIES)
    else()
      _cxy_import_property(items "${target}" LINK_LIBRARIES)
    endif()
    set(links "")
    foreach(item IN LISTS items)
      if(item MATCHES "^\\$<(BUILD_INTERFACE|BUILD_LOCAL_INTERFACE|LINK_ONLY):([^<>]*)>$")
        set(item "${CMAKE_MATCH_2}")
      endif()
      # Optional dependencies: what the build would link, since the targets are all known.
      if(item MATCHES "^\\$<TARGET_NAME_IF_EXISTS:([^<>]*)>$")
        set(item "${CMAKE_MATCH_1}")
      elseif(item MATCHES "^\\$<\\$<TARGET_EXISTS:([^<>]*)>:([^<>]*)>$")
        set(linked "${CMAKE_MATCH_2}")
        _cxy_import_is_target(exists "${CMAKE_MATCH_1}" "${visible}")
        if(exists)
          set(item "${linked}")
        else()
          set(item "")
        endif()
      endif()
      if(item STREQUAL "")
        continue()
      endif()
      _cxy_import_is_target(exists "${item}" "${visible}")
      if(exists)
        if(TARGET "${item}")
          get_target_property(aliased "${item}" ALIASED_TARGET)
          if(NOT aliased STREQUAL "aliased-NOTFOUND")
            set(item "${aliased}")
          endif()
        endif()
        list(APPEND links "${item}")
      endif()
    endforeach()
    set(${out} "${links}" PARENT_SCOPE)
  endfunction()

  # Whether the targets that $<TARGET_EXISTS:...> asks about in some properties exist, which
  # is settled once CMake has read the project, as "name": true pairs.
  function(_cxy_import_exists out text directory)
    _cxy_import_visible(visible "${directory}")
    string(REGEX MATCHALL "\\$<TARGET_EXISTS:[^<>]*>" found "${text}")
    set(pairs "")
    set(separator "")
    if(found)
      list(REMOVE_DUPLICATES found)
    endif()
    foreach(test IN LISTS found)
      string(REGEX REPLACE "^\\$<TARGET_EXISTS:(.*)>$" "\\1" name "${test}")
      _cxy_import_is_target(present "${name}" "${visible}")
      _cxy_import_quote(key "${name}")
      if(present)
        string(APPEND pairs "${separator}${key}: true")
      else()
        string(APPEND pairs "${separator}${key}: false")
      endif()
      set(separator ", ")
    endforeach()
    set(${out} "${pairs}" PARENT_SCOPE)
  endfunction()

  function(_cxy_import_list_targets)
    set(entries "")
    set(separator "")
    set(directories "${CMAKE_SOURCE_DIR}")
    while(directories)
      list(POP_FRONT directories directory)
      get_property(subdirectories DIRECTORY "${directory}" PROPERTY SUBDIRECTORIES)
      list(APPEND directories ${subdirectories})
      get_property(targets DIRECTORY "${directory}" PROPERTY BUILDSYSTEM_TARGETS)
      foreach(target IN LISTS targets)
        get_target_property(type "${target}" TYPE)
        _cxy_import_links(links "${target}" "${type}" "${directory}")
        _cxy_import_array(links ${links})
        _cxy_import_quote(name "${target}")
        _cxy_import_quote(kind "${type}")
        _cxy_import_quote(where "${directory}")
        set(entry "{\"name\": ${name}, \"type\": ${kind}, \"directory\": ${where}")
        string(APPEND entry ", \"links\": ${links}")
        set(written "")
        if(type STREQUAL "INTERFACE_LIBRARY")
          foreach(field IN ITEMS includes definitions options link_options)
            if(field STREQUAL "includes")
              set(property INTERFACE_INCLUDE_DIRECTORIES)
            elseif(field STREQUAL "definitions")
              set(property INTERFACE_COMPILE_DEFINITIONS)
            elseif(field STREQUAL "options")
              set(property INTERFACE_COMPILE_OPTIONS)
            else()
              set(property INTERFACE_LINK_OPTIONS)
            endif()
            _cxy_import_property(values "${target}" ${property})
            string(APPEND written ";${values}")
            _cxy_import_array(values ${values})
            string(APPEND entry ", \"${field}\": ${values}")
          endforeach()
        elseif(NOT type STREQUAL "UTILITY")
          # As written, with generator expressions, which the File API gives evaluated.
          foreach(property IN ITEMS COMPILE_DEFINITIONS COMPILE_OPTIONS LINK_OPTIONS)
            _cxy_import_property(values "${target}" ${property})
            string(APPEND written ";${values}")
            _cxy_import_array(values ${values})
            string(APPEND entry ", \"${property}\": ${values}")
          endforeach()
        endif()
        _cxy_import_exists(exists "${written}" "${directory}")
        string(APPEND entry ", \"exists\": {${exists}}")
        string(APPEND entries "${separator}${entry}}")
        set(separator ",\n")
      endforeach()
    endwhile()
    file(WRITE "${CMAKE_BINARY_DIR}/cxy-import-targets.json" "[${entries}]\n")
  endfunction()

  # Record each configure_file call, with the values of the variables that its template uses
  # where it is called, and then make it. Its own variables have names that templates won't
  # use, since they hide the caller's.
  function(configure_file)
    get_filename_component(
      _cxy_import_in "${ARGV0}" ABSOLUTE BASE_DIR "${CMAKE_CURRENT_SOURCE_DIR}")
    get_filename_component(
      _cxy_import_out "${ARGV1}" ABSOLUTE BASE_DIR "${CMAKE_CURRENT_BINARY_DIR}")
    set(_cxy_import_options "${ARGV}")
    list(REMOVE_AT _cxy_import_options 0 1)
    set(_cxy_import_names "")
    if(EXISTS "${_cxy_import_in}" AND NOT IS_DIRECTORY "${_cxy_import_in}")
      file(READ "${_cxy_import_in}" _cxy_import_text)
      string(REGEX MATCHALL "@[A-Za-z_0-9/.+-]+@" _cxy_import_found "${_cxy_import_text}")
      foreach(_cxy_import_item IN LISTS _cxy_import_found)
        string(REGEX REPLACE "^@(.*)@$" "\\1" _cxy_import_item "${_cxy_import_item}")
        list(APPEND _cxy_import_names "${_cxy_import_item}")
      endforeach()
      string(REGEX MATCHALL "[$][{][A-Za-z_0-9/.+-]+[}]" _cxy_import_found
        "${_cxy_import_text}")
      foreach(_cxy_import_item IN LISTS _cxy_import_found)
        string(REGEX REPLACE "^[$][{](.*)[}]$" "\\1" _cxy_import_item "${_cxy_import_item}")
        list(APPEND _cxy_import_names "${_cxy_import_item}")
      endforeach()
      string(REGEX MATCHALL "#[ \t]*cmakedefine(01)?[ \t]+[A-Za-z_0-9]+" _cxy_import_found
        "${_cxy_import_text}")
      foreach(_cxy_import_item IN LISTS _cxy_import_found)
        string(REGEX REPLACE ".*[ \t]" "" _cxy_import_item "${_cxy_import_item}")
        list(APPEND _cxy_import_names "${_cxy_import_item}")
      endforeach()
      list(REMOVE_DUPLICATES _cxy_import_names)
    endif()
    set(_cxy_import_values "")
    set(_cxy_import_separator "")
    foreach(_cxy_import_item IN LISTS _cxy_import_names)
      if(DEFINED "${_cxy_import_item}")
        _cxy_import_quote(_cxy_import_value "${${_cxy_import_item}}")
      else()
        set(_cxy_import_value "null")
      endif()
      _cxy_import_quote(_cxy_import_item "${_cxy_import_item}")
      string(APPEND _cxy_import_values
        "${_cxy_import_separator}${_cxy_import_item}: ${_cxy_import_value}")
      set(_cxy_import_separator ", ")
    endforeach()
    _cxy_import_quote(_cxy_import_in "${_cxy_import_in}")
    _cxy_import_quote(_cxy_import_out "${_cxy_import_out}")
    _cxy_import_array(_cxy_import_options ${_cxy_import_options})
    file(APPEND "${CMAKE_BINARY_DIR}/cxy-import-configured.jsonl"
      "{\"input\": ${_cxy_import_in}, \"output\": ${_cxy_import_out}, "
      "\"options\": ${_cxy_import_options}, \"values\": {${_cxy_import_values}}}\n")
    _configure_file(${ARGV})
  endfunction()

  cmake_policy(POP)
  cmake_language(DEFER DIRECTORY "${CMAKE_SOURCE_DIR}" CALL _cxy_import_list_targets)
endif()
"""


@dataclass
class Findings:
    problems: list[str] = field(default_factory=list)
    """What cxy would build differently."""

    warnings: list[str] = field(default_factory=list)
    """What to check."""


@dataclass(frozen=True)
class Requirement:
    name: str
    version: str
    test: bool = False
    force: bool = False
    options: Mapping[str, OptionValue] = field(default_factory=dict)


@dataclass(frozen=True)
class Recipe:
    name: str | None = None
    version: str | None = None
    requirements: tuple[Requirement, ...] = ()
    overrides: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Target:
    name: str
    kind: str
    file_name: str | None = None
    sources: tuple[str, ...] = ()
    """Compiled project files, relative to the project root."""

    foreign: tuple[str, ...] = ()
    """Compiled files from outside the project, or generated while building."""

    languages: frozenset[str] = frozenset({"CXX"})
    includes: tuple[str, ...] = ()
    """Project directories searched for headers, relative to the project root."""
    generated_includes: tuple[str, ...] = ()
    """Directories in the build tree searched for headers, such as configured ones, relative to
    it."""

    definitions: tuple[str, ...] = ()
    """Preprocessor definitions set by the project, not by its dependencies."""

    flags: tuple[str, ...] = ()
    """Compiler options set by the project."""

    link_flags: tuple[str, ...] = ()
    """Linker options set by the project."""

    inherited: tuple[str, ...] = ()
    """Definitions, options and libraries from the targets it links, such as packages."""

    links: tuple[str, ...] = ()
    """The project's targets that it depends on."""

    unreadable: tuple[str, ...] = ()
    """What it is built with, or an interface library passes on, using generator expressions
    that cxy cannot read."""

    conditional: tuple[tuple[str, str, str], ...] = ()
    """Settings that it has only under a condition: the condition as a [when] table names it,
    the key of the setting, such as "flags", and the value."""

    received: tuple[str, ...] = ()
    """Definitions from the project's own libraries that it links."""

    settled: tuple[tuple[str, bool], ...] = ()
    """Settings under conditions that CMake settled when it configured the project here, such
    as $<BOOL:...> of a variable or $<TARGET_EXISTS:...>, and whether they held."""

    standard: int | None = None
    standard_is_explicit: bool = False
    extensions: bool | None = None
    """Whether it compiles with -std=gnu++NN rather than -std=c++NN; None if the compile
    command shows neither, as with MSVC."""
    openmp: bool = False
    """Whether it links CMake's OpenMP::OpenMP_CXX itself."""
    """Whether the project chose the standard for this target, rather than a variable."""


@dataclass(frozen=True)
class Provided:
    """What Conan's packages give the targets that use them."""

    folders: tuple[Path, ...] = ()
    system_libs: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()

    def provides(self, item: str) -> bool:
        text = item.strip()
        # Quotes around the whole item, as around a path with spaces; not those that end a
        # definition's value, such as -DLOCATION="/usr/bin".
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        if text in self.flags or text.removeprefix("-D") in self.flags:
            return True
        if text.startswith("-framework"):
            return text.split()[-1] in self.system_libs
        if text.startswith("-l"):
            return text[2:] in self.system_libs
        if text.lower().endswith(".lib") and not Path(text).is_absolute():
            return text[:-4] in self.system_libs
        for prefix in ("/LIBPATH:", "-LIBPATH:", "-Wl,-rpath,", "-Wl,-rpath-link,", "-L"):
            if text.upper().startswith(prefix.upper()):
                return all(self.provides(part) for part in text[len(prefix) :].split(os.pathsep))
        path = Path(text)
        return path.is_absolute() and any(path.resolve().is_relative_to(f) for f in self.folders)


def conan_provides(install_output: str) -> Provided:
    """Read what the packages in ``conan install --format=json`` output provide."""
    nodes = json.loads(install_output)["graph"]["nodes"].values()
    folders, libs, flags = [], set(), set()
    for node in nodes:
        if node.get("package_folder"):
            folders.append(Path(node["package_folder"]).resolve())
        for component in (node.get("cpp_info") or {}).values():
            component = component or {}
            libs.update(component.get("system_libs") or [])
            libs.update(component.get("frameworks") or [])
            for key in ("cxxflags", "cflags", "defines", "sharedlinkflags", "exelinkflags"):
                flags.update(component.get(key) or [])
    return Provided(tuple(folders), frozenset(libs), frozenset(flags))


@dataclass(frozen=True)
class ConfigureCall:
    """A configure_file call that the hook recorded."""

    input: str
    output: str
    """Both absolute. The output may be a directory, to write the input's name in."""
    options: tuple[str, ...] = ()
    values: Mapping[str, str | None] = field(default_factory=dict)
    """The variables that the input may use, and their values where it was called, or None
    for those that were not set."""


@dataclass(frozen=True)
class CMakeProject:
    name: str
    version: str | None = None
    targets: tuple[Target, ...] = ()
    mentions_standard: bool = False
    """Whether the project's CMake files set CMAKE_CXX_STANDARD."""

    toolchain_standard: int | None = None
    """The standard that the Conan toolchain set."""

    options: Mapping[str, str] = field(default_factory=dict)

    inputs: tuple[str, ...] = ()
    """The project's CMake files that configuring read, relative to the project root."""

    configured: tuple[ConfigureCall, ...] = ()
    """The configure_file calls after the first project(), in order."""


Choose = Callable[[merging.Conflict], bool]
"""Ask which value of a conflicting setting to use: True for upstream's."""


def import_project(
    root: Path,
    options: BuildOptions,
    *,
    dry_run: bool = False,
    force: bool = False,
    update: bool = False,
    resolve: str | None = None,
    choose: Choose | None = None,
    any_configuration: bool = False,
) -> None:
    """Write a cxy.toml for the project, or with ``update``, merge the project's changes into it.

    ``resolve`` ("yours" or "upstream") decides every conflict; otherwise ``choose`` is asked.
    An update with another configuration than the last import's is an error, unless
    ``any_configuration``.
    """
    target = root / manifests.FILENAME
    if update and not target.exists():
        raise CxyError(f"no {manifests.FILENAME} to update in {root}; import without --update")
    if target.exists() and not dry_run and not update:
        raise CxyError(
            f"{target} already exists; use --update to merge the project's changes into it"
        )
    if not (root / "CMakeLists.txt").is_file():
        raise CxyError(f"no CMakeLists.txt in {root}: only CMake projects can be imported for now")
    recipe_path = next(
        (root / name for name in ("conanfile.py", "conanfile.txt") if (root / name).is_file()),
        None,
    )
    if recipe_path is None:
        raise CxyError(f"no conanfile.py or conanfile.txt in {root}")

    placeholder = Project(root, Manifest(name="import", version="0"))
    pipeline.create_build_dir(placeholder)
    directory = placeholder.build_dir / "import"
    findings = Findings()
    graph = _install(root, recipe_path, directory / "conan", options)
    recipe = read_recipe(recipe_path, graph, findings)
    toolchain = next((directory / "conan").rglob("conan_toolchain.cmake"), None)
    if toolchain is None:
        raise CxyError("Conan did not write conan_toolchain.cmake")
    _configure(root, directory / "cmake", toolchain, options)
    configuration = host_configuration(graph)
    cmake = read_cmake(
        directory / "cmake", root, toolchain.read_text(encoding="utf-8"), [directory]
    )
    configured: list[str] = []
    if update:
        try:
            yours = manifests.parse(target.read_text(encoding="utf-8"))
            configured = [e.output for e in yours.configured_files if e.into is not None]
        except (OSError, CxyError, ValueError):
            pass
    text = propose(
        root,
        recipe,
        cmake,
        findings,
        conan_provides(graph),
        build=directory / "cmake",
        configured=configured,
    )
    record = imported.Record.of(root, text, [recipe_path.name, *cmake.inputs], configuration)

    for problem in findings.problems:
        tools.status("Problem", problem)
    for warning in findings.warnings:
        tools.status("Warning", warning)
    if update:
        _update(root, text, record, findings, dry_run, force, resolve, choose, any_configuration)
        return
    if dry_run or (findings.problems and not force):
        print(text, end="", flush=True)
    if dry_run:
        return
    try:
        manifests.parse(text)
    except CxyError as error:
        if not force:
            raise CxyError(
                f"cxy cannot describe this project, so {manifests.FILENAME} was not written: "
                f"{error}; use --force to write it anyway and fix it by hand"
            ) from error
    if findings.problems and not force:
        problems = tools.count(len(findings.problems), "problem")
        raise CxyError(
            f"cxy would build this project differently ({problems}), so "
            f"{manifests.FILENAME} was not written; use --force to write it anyway"
        )
    target.write_text(text, encoding="utf-8", newline="")
    record.save(root)
    tools.status("Created", f"{manifests.FILENAME}; check the warnings above, if any")


def _update(
    root: Path,
    text: str,
    record: imported.Record,
    findings: Findings,
    dry_run: bool,
    force: bool,
    resolve: str | None,
    choose: Choose | None,
    any_configuration: bool = False,
) -> None:
    """Merge a new proposal into the existing cxy.toml, using the last one as the base."""
    target = root / manifests.FILENAME
    yours = target.read_text(encoding="utf-8")
    previous = imported.Record.load(root)
    if previous is None:
        tools.status(
            "Note",
            f"there is no {imported.FILENAME} from an earlier import, so every difference "
            "from the project is a conflict",
        )
    elif (
        previous.configuration
        and record.configuration
        and previous.configuration != record.configuration
    ):
        before = imported.describe(previous.configuration)
        now = imported.describe(record.configuration)
        if not any_configuration:
            raise CxyError(
                f"{manifests.FILENAME} was last imported on {before}, but this import is on "
                f"{now}, so what the project does only on one of them would look like a change; "
                "import with a profile like the last one, or use --any-configuration to merge "
                "anyway"
            )
        tools.status("Note", f"merging an import on {now} into one on {before}")

    # Imports configure a Debug build.
    def absorbed(proposal: str, configuration: Mapping[str, str]) -> str:
        if not configuration:
            return proposal
        return merging.absorb(proposal, yours, {**configuration, "build_type": "Debug"})

    base = absorbed(previous.proposed, previous.configuration) if previous else None
    proposal = absorbed(text, record.configuration)
    plan = merging.plan(base, yours, proposal)
    if dry_run:
        for change in plan.changes:
            tools.status("Would update", merging.describe(change))
        for conflict in plan.conflicts:
            first, *rest = merging.explain(conflict)
            tools.status("Conflict", "\n".join([first, *(" " * 13 + line for line in rest)]))
        if not plan.changes and not plan.conflicts:
            tools.status("Up to date", f"{manifests.FILENAME} matches the project")
        return
    try:
        manifests.parse(text)
    except CxyError as error:
        raise CxyError(
            f"cxy cannot describe this project, so {manifests.FILENAME} was not updated: {error}"
        ) from error
    if findings.problems and not force:
        problems = tools.count(len(findings.problems), "problem")
        raise CxyError(
            f"cxy would build this project differently ({problems}), so "
            f"{manifests.FILENAME} was not updated; use --force to update it anyway"
        )

    changes = list(plan.changes)
    if plan.conflicts and resolve is None and choose is None:
        listed = "\n".join(line for c in plan.conflicts for line in merging.explain(c))
        raise CxyError(
            f"{tools.count(len(plan.conflicts), 'setting')} changed both in "
            f"{manifests.FILENAME} and in the project, so it was not updated:\n{listed}\n"
            "Run in a terminal to choose, or use --resolve yours or --resolve upstream"
        )
    for conflict in plan.conflicts:
        upstream = (
            resolve == "upstream" if resolve is not None else bool(choose and choose(conflict))
        )
        if upstream:
            changes.append(conflict.taking_upstream())

    merged = merging.apply(yours, proposal, changes) if changes else yours
    try:
        Project(root, manifests.parse(merged)).sources()
    except CxyError as error:
        raise CxyError(
            f"the merged {manifests.FILENAME} would be invalid, so it was not updated: {error}"
        ) from error
    if merged != yours:
        target.write_text(merged, encoding="utf-8", newline="")
    record.save(root)
    for change in changes:
        tools.status("Updated", merging.describe(change))
    if not changes:
        tools.status("Up to date", f"{manifests.FILENAME} matches the project")


def host_configuration(install_output: str) -> dict[str, str]:
    """The host settings that conditions test, from ``conan install --format=json`` output."""
    try:
        settings = json.loads(install_output)["graph"]["nodes"]["0"].get("settings") or {}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}
    return {key: str(settings[key]) for key in ("os", "compiler") if key in settings}


def _install(root: Path, recipe: Path, output: Path, options: BuildOptions) -> str:
    placeholder = Project(root, Manifest(name="import", version="0"))
    pipeline.ensure_profile(placeholder, options)
    tools.status("Resolving", f"the dependencies in {recipe.name}")
    # Files from an earlier install with other settings would also be found by CMake.
    shutil.rmtree(output, ignore_errors=True)
    return tools.run(
        "conan",
        "install",
        str(recipe),
        f"--profile:all={options.profile}",
        "--settings:host=build_type=Debug",
        f"--output-folder={output}",
        "--build=missing",
        "--format=json",
        "--generator=CMakeDeps",
        "--generator=CMakeToolchain",
        "--conf:host=tools.cmake.cmaketoolchain:generator=Ninja",
        # Leave the project's own files alone.
        "--conf:host=tools.cmake.cmaketoolchain:user_presets=",
        "-vverbose" if options.verbose else "-vwarning",
        cwd=root,
        capture=True,
    )


def _configure(root: Path, build: Path, toolchain: Path, options: BuildOptions) -> None:
    query = build / ".cmake" / "api" / "v1" / "query" / _CLIENT / "query.json"
    query.parent.mkdir(parents=True, exist_ok=True)
    requests = [
        {"kind": "codemodel", "version": 2},
        {"kind": "cache", "version": 2},
        {"kind": "cmakeFiles", "version": 1},
    ]
    query.write_text(json.dumps({"requests": requests}), encoding="utf-8")
    hook = build / "cxy-import-targets.cmake"
    hook.write_text(_TARGETS_HOOK, encoding="utf-8")
    (build / _TARGETS_FILE).unlink(missing_ok=True)
    (build / _CONFIGURED_FILE).unlink(missing_ok=True)
    tools.status("Configuring", "the CMake project")
    tools.run(
        "cmake",
        *(["--fresh"] if (build / "CMakeCache.txt").exists() else []),
        "-S",
        str(root),
        "-B",
        str(build),
        "-G",
        "Ninja",
        f"-DCMAKE_MAKE_PROGRAM={Path(tools.find('ninja')).as_posix()}",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain.as_posix()}",
        f"-DCMAKE_PROJECT_INCLUDE={hook.as_posix()}",
        "-DCMAKE_BUILD_TYPE=Debug",
        "--log-level=" + ("VERBOSE" if options.verbose else "WARNING"),
        cwd=root,
        capture=not options.verbose,
    )


# Conan


def read_recipe(path: Path, install_output: str, findings: Findings) -> Recipe:
    """Read a recipe's requirements from ``conan install --format=json`` and its text."""
    try:
        root = json.loads(install_output)["graph"]["nodes"]["0"]
        dependencies = list(root["dependencies"].values())
    except (ValueError, KeyError, TypeError) as error:
        raise CxyError("could not understand Conan's JSON output") from error
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        overrides, conditional = scan_recipe(text)
        declared = _option_list(root.get("default_options"))
        if conditional:
            findings.warnings.append(
                f"{path.name} chooses some requirements with conditions; these are the ones "
                "for this machine and profile"
            )
    else:
        overrides, declared = {}, _txt_options(text)

    found: list[tuple[str, str, bool, bool]] = []
    for dependency in dependencies:
        if not dependency.get("direct"):
            continue
        require = dependency.get("require") or dependency["ref"]
        if dependency.get("build") and require.partition("/")[0] in {"cmake", "ninja"}:
            findings.warnings.append(f"cxy uses its own CMake and Ninja, not {require}")
            continue
        if dependency.get("build"):
            findings.problems.append(
                f"{require} is a tool requirement, which cxy cannot use yet; the build may "
                "still find the tool on PATH"
            )
            continue
        reference = _reference(require, findings)
        if reference is None:
            continue
        name, version = reference
        if name in overrides:
            continue
        found.append((name, version, bool(dependency.get("test")), bool(dependency.get("force"))))

    options = _assign_options(declared, {name for name, *_ in found}, findings)
    requirements = tuple(
        Requirement(name, version, test=test, force=forced, options=options.get(name, {}))
        for name, version, test, forced in found
    )
    return Recipe(
        name=root.get("name"),
        version=root.get("version"),
        requirements=requirements,
        overrides=overrides,
    )


def scan_recipe(text: str) -> tuple[dict[str, str], bool]:
    """Return the overrides in a conanfile.py, and whether any requirement is conditional."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}, False
    overrides: dict[str, str] = {}
    conditional = False

    def visit(node: ast.AST, guarded: bool) -> None:
        nonlocal conditional
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"requires", "test_requires", "tool_requires", "build_requires"}
        ):
            conditional = conditional or guarded
            override = any(
                k.arg == "override" and isinstance(k.value, ast.Constant) and k.value.value is True
                for k in node.keywords
            )
            first = node.args[0] if node.args else None
            if override and isinstance(first, ast.Constant) and isinstance(first.value, str):
                name, _, version = first.value.partition("/")
                overrides[name] = version
        guarded_here = guarded or isinstance(
            node, (ast.If, ast.IfExp, ast.For, ast.While, ast.Try, ast.Match)
        )
        for child in ast.iter_child_nodes(node):
            visit(child, guarded_here)

    visit(tree, False)
    return overrides, conditional


def _reference(require: str, findings: Findings) -> tuple[str, str] | None:
    reference = require.partition("#")[0]
    if "@" in reference:
        findings.problems.append(
            f"{require} has a user or channel, which cxy cannot express; cxy.toml uses the "
            "plain name and version"
        )
        reference = reference.partition("@")[0]
    name, _, version = reference.partition("/")
    if not name or not version:
        findings.problems.append(f"cannot read the requirement {require!r}")
        return None
    return name, version


def _option_list(value: Any) -> list[tuple[str, str]]:
    # Conan ignores the spaces around keys and values, in both forms.
    if isinstance(value, Mapping):
        return [(str(k).strip(), str(v).strip()) for k, v in value.items()]
    if isinstance(value, str):
        value = [value]
    if isinstance(value, (list, tuple)):
        return [
            (key.strip(), option.strip())
            for item in value
            for key, _, option in [str(item).partition("=")]
        ]
    return []


def _txt_options(text: str) -> list[tuple[str, str]]:
    section = None
    found = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
        elif section == "options" and "=" in line:
            key, _, value = line.partition("=")
            found.append((key.strip(), value.strip()))
    return found


def _assign_options(
    declared: Iterable[tuple[str, str]], direct: set[str], findings: Findings
) -> dict[str, dict[str, OptionValue]]:
    options: dict[str, dict[str, OptionValue]] = {}
    for key, value in declared:
        match = re.fullmatch(r"([^/*:&]+)(?:/\*)?:(.+)", key)
        if match is None or match[1] not in direct:
            findings.problems.append(
                f"the option {key}={value} is not for a direct dependency, and cxy can only set "
                "options of direct dependencies"
            )
            continue
        converted: OptionValue = {"True": True, "False": False}.get(value, value)
        options.setdefault(match[1], {})[match[2]] = converted
    return options


# CMake


def read_cmake(
    build: Path, root: Path, toolchain: str, ignored: Sequence[Path] = ()
) -> CMakeProject:
    """Read a configured build's File API replies.

    Files in ``ignored`` directories, such as cxy's own, do not count as the project's.
    """
    reply = build / ".cmake" / "api" / "v1" / "reply"
    indexes = sorted(reply.glob("index-*.json"))
    if not indexes:
        raise CxyError(f"CMake wrote no File API reply in {reply}")
    try:
        index = _json(indexes[-1])
        responses = index["reply"][_CLIENT]["query.json"]["responses"]
        files = {response["kind"]: reply / response["jsonFile"] for response in responses}
        codemodel = _json(files["codemodel"])
        cache = _json(files["cache"])
        inputs = _json(files["cmakeFiles"])["inputs"]
    except (KeyError, TypeError) as error:
        raise CxyError(f"could not understand CMake's File API reply in {reply}") from error

    root = root.resolve()
    ignored = [path.resolve() for path in ignored]
    source = Path(codemodel["paths"]["source"])

    def project_path(text: str, base: Path = source) -> str | None:
        path = Path(os.path.normpath(base / text)).resolve()
        if not path.is_relative_to(root) or any(path.is_relative_to(d) for d in ignored):
            return None
        return path.relative_to(root).as_posix()

    configuration = codemodel["configurations"][0]
    project = next(p for p in configuration["projects"] if "parentIndex" not in p)
    entries = {entry["name"]: entry for entry in cache["entries"]}
    names = {summary["id"]: summary["name"] for summary in configuration["targets"]}
    targets = []
    for summary in configuration["targets"]:
        data = _json(reply / summary["jsonFile"])
        if data["type"] == "UTILITY" or data.get("isGeneratorProvided"):
            continue
        target = _target(
            data, project_path, lambda text: _built(text, build), lambda text: _below(text, build)
        )
        links = (names[d["id"]] for d in data.get("dependencies", []) if d.get("id") in names)
        targets.append(replace(target, links=tuple(links)))
    mentions = False
    read: list[str] = []
    texts: list[str] = []
    for item in inputs:
        if item.get("isExternal") or item.get("isGenerated") or item.get("isCMake"):
            continue
        relative = project_path(item["path"])
        if relative is None:
            continue
        read.append(relative)
        text = (root / relative).read_text(encoding="utf-8", errors="replace")
        texts.append(text)
        mentions = mentions or re.search(r"\bCMAKE_CXX_STANDARD\b", text) is not None

    listing = build / _TARGETS_FILE
    if listing.is_file():
        listed = _json(listing)
        platforms = _platforms(texts)
        targets = _with_interface_libraries(
            targets, listed, project_path, lambda text: _below(text, build), platforms
        )
        targets = _with_conditions(targets, listed, platforms)

    toolchain_standard = re.search(r"set\(\s*CMAKE_CXX_STANDARD\s+(\d+)\s*\)", toolchain)
    version = entries.get("CMAKE_PROJECT_VERSION", {}).get("value") or None
    return CMakeProject(
        name=project["name"],
        version=version,
        targets=tuple(targets),
        mentions_standard=mentions,
        toolchain_standard=int(toolchain_standard[1]) if toolchain_standard else None,
        options=_cmake_options(cache["entries"]),
        inputs=tuple(read),
        configured=_configure_calls(build / _CONFIGURED_FILE),
    )


def _configure_calls(path: Path) -> tuple[ConfigureCall, ...]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    calls = []
    for line in lines:
        try:
            data = json.loads(line)
            calls.append(
                ConfigureCall(
                    data["input"],
                    data["output"],
                    tuple(data["options"]),
                    dict(data["values"]),
                )
            )
        except (ValueError, KeyError, TypeError) as error:
            raise CxyError(f"could not understand {path}: {error}") from error
    return tuple(calls)


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CxyError(f"cannot read {path}: {error}") from error


def _built(text: str, build: Path) -> bool:
    """Whether a library on a link line was built by this build, rather than found."""
    path = Path(text)
    return not path.is_absolute() or path.resolve().is_relative_to(build.resolve())


_STD_FLAG = re.compile(r"(?:^|\s)-std=(gnu|c)\+\+\w+")
"""The flag that CMake adds for the C++ standard, with GCC and Clang, and its dialect."""


def _below(text: str, build: Path) -> str | None:
    """A path relative to the build tree, if it is in it."""
    path = Path(text).resolve()
    build = build.resolve()
    return path.relative_to(build).as_posix() if path.is_relative_to(build) else None


def _target(data: Mapping[str, Any], project_path: Any, built: Any, below: Any) -> Target:
    graph = data.get("backtraceGraph") or {"nodes": [], "commands": [], "files": []}

    def origin(index: int | None) -> tuple[str | None, str | None]:
        """Return the command and file that set something."""
        if index is None:
            return None, None
        node = graph["nodes"][index]
        command = graph["commands"][node["command"]] if "command" in node else None
        return command, graph["files"][node["file"]]

    def own(index: int | None, commands: set[str]) -> bool:
        command, file = origin(index)
        return command in commands and file is not None and project_path(file) is not None

    sources, foreign = [], []
    for item in data.get("sources", []):
        if "compileGroupIndex" not in item:
            continue
        relative = None if item.get("isGenerated") else project_path(item["path"])
        if relative is None:
            foreign.append(item["path"])
        else:
            sources.append(relative)

    groups = data.get("compileGroups", [])
    includes: dict[str, None] = {}
    generated: dict[str, None] = {}
    definitions: dict[str, None] = {}
    flags: dict[str, None] = {}
    link_flags: dict[str, None] = {}
    inherited: dict[str, None] = {}
    standard = None
    explicit = False
    extensions = None
    for group in groups:
        for include in group.get("includes", []):
            relative = None if include.get("isSystem") else project_path(include["path"])
            if relative is not None:
                includes[relative] = None
            elif not include.get("isSystem") and (inside := below(include["path"])) is not None:
                generated[inside] = None
        for definition in group.get("defines", []):
            if own(definition.get("backtrace"), _DEFINITION_COMMANDS):
                definitions[definition["define"]] = None
            elif definition.get("backtrace") is not None:
                inherited["-D" + definition["define"]] = None
        for fragment in group.get("compileCommandFragments", []):
            dialect = _STD_FLAG.search(fragment["fragment"])
            if dialect is not None and group.get("language") == "CXX":
                extensions = dialect[1] == "gnu"
                if dialect[0].strip() == fragment["fragment"].strip():
                    continue  # package.std says it.
            # Those without a backtrace come from variables such as CMAKE_CXX_FLAGS.
            if own(fragment.get("backtrace"), _OPTION_COMMANDS):
                flags[fragment["fragment"]] = None
            elif fragment.get("backtrace") is not None:
                inherited[fragment["fragment"]] = None
        if group.get("language") == "CXX" and "languageStandard" in group:
            text = group["languageStandard"].get("standard", "")
            if text.isdigit():
                standard = max(standard or 0, int(text))
            explicit = explicit or any(
                own(index, _STANDARD_COMMANDS)
                for index in group["languageStandard"].get("backtraces", [])
            )
    for fragment in (data.get("link") or {}).get("commandFragments", []):
        text = fragment["fragment"].strip()
        if fragment.get("backtrace") is None or not text:
            continue
        if own(fragment["backtrace"], _LINK_OPTION_COMMANDS):
            link_flags[text] = None
        elif fragment.get("role") != "libraries" or not built(text.strip('"')):
            inherited[text] = None
    return Target(
        name=data["name"],
        kind=data["type"],
        file_name=data.get("nameOnDisk"),
        sources=tuple(sources),
        foreign=tuple(foreign),
        languages=frozenset(group.get("language", "") for group in groups),
        includes=tuple(includes),
        generated_includes=tuple(generated),
        definitions=tuple(definitions),
        flags=tuple(flags),
        link_flags=tuple(link_flags),
        inherited=tuple(inherited),
        standard=standard,
        standard_is_explicit=explicit,
        extensions=extensions,
    )


def _with_interface_libraries(
    targets: Sequence[Target],
    listing: Sequence[Mapping[str, Any]],
    project_path: Any,
    below: Any,
    platforms: Sequence["_Platform"] = (),
) -> list[Target]:
    """Add the project's interface libraries, and the links to them, from the hook's listing."""
    interfaces = {
        entry["name"]: entry
        for entry in listing
        if entry["type"] == "INTERFACE_LIBRARY" and project_path(entry["directory"]) is not None
    }
    known = {target.name for target in targets} | set(interfaces)
    links = {entry["name"]: [n for n in entry["links"] if n in known] for entry in listing}
    openmp = {entry["name"] for entry in listing if OPENMP in entry["links"]}
    result = []
    for target in targets:
        if target.name in interfaces:  # One with sources, which are headers.
            continue
        added = [n for n in links.get(target.name, []) if n in interfaces]
        result.append(
            replace(
                target,
                links=tuple(dict.fromkeys((*target.links, *added))),
                openmp=target.name in openmp,
            )
        )
    for name, entry in interfaces.items():
        unreadable: list[str] = []
        conditional: list[tuple[str, str, str]] = []
        settled: list[tuple[str, bool]] = []
        exists = entry.get("exists", {})

        def plain(
            items: Sequence[str],
            key: str | None = None,
            unreadable: list[str] = unreadable,
            conditional: list[tuple[str, str, str]] = conditional,
            settled: list[tuple[str, bool]] = settled,
            exists: Mapping[str, bool] = exists,
        ) -> list[str]:
            """The items that always apply. With a key, the definitions that apply only under
            a condition are kept for [when] tables."""
            found = []
            for item in genex.rejoin(items):
                written = _with_platforms(item, platforms)
                try:
                    read = genex.read(written, exists)
                except genex.Unreadable:
                    unreadable.append(item)
                    continue
                if genex.settled(written):
                    settled.append((item, read is not None))
                if read is not None and read.condition is not None:
                    if key is None:
                        unreadable.append(item)
                        continue
                    for value in filter(None, read.value.split(";")):
                        conditional.append((genex.text(read.condition), key, value))
                    continue
                if read is not None:
                    found.extend(filter(None, read.value.split(";")))
            return found

        base = Path(entry["directory"])
        includes: list[str] = []
        generated: list[str] = []
        for item in plain(entry["includes"]):
            if (relative := project_path(item, base)) is not None:
                includes.append(relative)
            elif (inside := below(str(base / item))) is not None:
                generated.append(inside)  # Where configured headers go, for example.
        result.append(
            Target(
                name=name,
                kind="INTERFACE_LIBRARY",
                languages=frozenset(),
                includes=tuple(dict.fromkeys(includes)),
                generated_includes=tuple(dict.fromkeys(generated)),
                definitions=tuple(
                    d.removeprefix("-D") for d in plain(entry["definitions"], "defines")
                ),
                flags=tuple(plain(entry["options"])),
                link_flags=tuple(plain(entry["link_options"])),
                links=tuple(links[name]),
                unreadable=tuple(dict.fromkeys(unreadable)),
                conditional=tuple(dict.fromkeys(conditional)),
                settled=tuple(dict.fromkeys(settled)),
                openmp=name in openmp,
            )
        )
    return result


_CONDITIONAL_PROPERTIES = {
    "COMPILE_DEFINITIONS": "defines",
    "COMPILE_OPTIONS": "flags",
    "LINK_OPTIONS": "link-flags",
}


def _with_conditions(
    targets: Sequence[Target],
    listing: Sequence[Mapping[str, Any]],
    platforms: Sequence["_Platform"] = (),
) -> list[Target]:
    """Read the settings that compiled targets have only under conditions.

    The File API gives only the values that hold for this configuration, as if they always
    did, and none of the others. The hook's listing has the properties as written. Which held
    is what the File API gave, as CMake evaluated it.
    """
    entries = {entry["name"]: entry for entry in listing}
    result = []
    for target in targets:
        entry = entries.get(target.name)
        if entry is None or _is_interface(target):
            result.append(target)
            continue
        own = {
            "defines": list(target.definitions),
            "flags": list(target.flags),
            "link-flags": list(target.link_flags),
        }
        conditional: list[tuple[str, str, str]] = []
        unreadable: list[str] = list(target.unreadable)
        settled: list[tuple[str, bool]] = []
        exists = entry.get("exists", {})
        for name, key in _CONDITIONAL_PROPERTIES.items():
            plain: set[str] = set()
            found: list[str] = []
            for item in genex.rejoin(entry.get(name, [])):
                written = _with_platforms(item, platforms)
                try:
                    read = genex.read(written, exists)
                except genex.Unreadable:
                    if "$<" in item:
                        unreadable.append(item)
                    continue
                if genex.settled(written):
                    # The File API gave what held here, as it does for any setting.
                    settled.append((item, read is not None))
                if read is None:
                    continue
                values = [value for value in read.value.split(";") if value]
                if read.condition is None:
                    plain.update(values)
                    continue
                for value in values:
                    conditional.append((genex.text(read.condition), key, value))
                    found.append(value)
            # The File API gave those that hold here as if they always did.
            for value in found:
                if value in own[key] and value not in plain:
                    own[key].remove(value)
        result.append(
            replace(
                target,
                definitions=tuple(own["defines"]),
                flags=tuple(own["flags"]),
                link_flags=tuple(own["link-flags"]),
                conditional=tuple(dict.fromkeys(conditional)),
                unreadable=tuple(dict.fromkeys(unreadable)),
                settled=tuple(dict.fromkeys(settled)),
            )
        )
    return result


# CMake variables that say which platform or compiler a build is for, and the generator
# expressions that test the same, which a [when] table can say.
_PLATFORM_VARIABLES = {
    "MSVC": "$<CXX_COMPILER_ID:MSVC>",
    "WIN32": "$<PLATFORM_ID:Windows>",
    "APPLE": "$<PLATFORM_ID:Darwin>",
    "UNIX": "$<NOT:$<PLATFORM_ID:Windows>>",
}
_BOOL_OF_VARIABLE = re.compile(r"\$<BOOL:\$\{(\w+)\}>")
_VARIABLE = re.compile(r"\$\{\w+\}")


@dataclass(frozen=True)
class _Platform:
    """A generator expression in the project's CMake code that tests a platform variable, as
    $<$<BOOL:${MSVC}>:X> does: a pattern that it matches once CMake has replaced the
    variables, and the tests of the platform for the pattern's groups."""

    pattern: re.Pattern[str]
    tests: tuple[str, ...]


def _platforms(texts: Iterable[str]) -> list[_Platform]:
    """Find the generator expressions in CMake code that test platform variables with
    $<BOOL:...>. CMake replaces the variable with its value before cxy sees it, which says
    only whether it held here."""
    found: dict[str, _Platform] = {}
    for text in texts:
        for expression in _expressions(text):
            uses = _BOOL_OF_VARIABLE.findall(expression)
            if not uses or any(u not in _PLATFORM_VARIABLES for u in uses):
                continue
            pattern, tests, position = "", [], 0
            for match in re.finditer(
                f"{_BOOL_OF_VARIABLE.pattern}|{_VARIABLE.pattern}", expression
            ):
                pattern += re.escape(expression[position : match.start()])
                if match[1] is not None:
                    pattern += r"(\$<BOOL:[^<>;]*>)"
                    tests.append(_PLATFORM_VARIABLES[match[1]])
                else:
                    pattern += ".*?"
                position = match.end()
            pattern += re.escape(expression[position:])
            found.setdefault(pattern, _Platform(re.compile(pattern, re.DOTALL), tuple(tests)))
    return list(found.values())


def _expressions(text: str) -> Iterator[str]:
    """The outermost generator expressions in CMake code."""
    depth, start = 0, 0
    index = 0
    while index < len(text):
        if text.startswith("$<", index):
            if not depth:
                start = index
            depth += 1
            index += 2
            continue
        if text[index] == ">" and depth:
            depth -= 1
            if not depth:
                yield text[start : index + 1]
        elif text[index] in '\n"' and depth:
            depth = 0  # A generator expression doesn't go on past these.
        index += 1


def _with_platforms(item: str, platforms: Sequence[_Platform]) -> str:
    """Put back the platform tests that CMake replaced with the variables' values."""
    if "$<BOOL:" not in item:
        return item
    for platform in platforms:
        match = platform.pattern.fullmatch(item)
        if match is None:
            continue
        result, position = "", 0
        for group, test in enumerate(platform.tests, start=1):
            result += item[position : match.start(group)] + test
            position = match.end(group)
        return result + item[position:]
    return item


def _cmake_options(entries: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return the project's boolean cache options, which option() creates."""
    found = {}
    for entry in entries:
        name = entry["name"]
        properties = {p["name"] for p in entry.get("properties", [])}
        if (
            entry.get("type") == "BOOL"
            and "ADVANCED" not in properties
            and name not in _CMAKE_OPTIONS_IGNORED
            and not name.startswith(("CMAKE_", "FETCHCONTENT_"))
        ):
            found[name] = entry.get("value", "")
    return found


# The manifest


def propose(
    root: Path,
    recipe: Recipe,
    cmake: CMakeProject,
    findings: Findings,
    provided: Provided | None = None,
    *,
    build: Path | None = None,
    configured: Sequence[str] = (),
) -> str:
    """Return the text of a cxy.toml that builds what the CMake project builds.

    ``build`` is the CMake build tree, and ``configured`` the outputs that the cxy.toml being
    updated configures. A target that searches the build tree for headers needs one there.
    """
    name = _package_name(recipe.name or cmake.name)
    version = recipe.version or cmake.version
    if version is None:
        findings.warnings.append("found no version, so package.version is 0.1.0")
        version = "0.1.0"

    targets = []
    missing: dict[str, list[str]] = {}
    for target in cmake.targets:
        # An include directory that doesn't exist changes nothing, so it is no other directory.
        absent = [i for i in target.includes if not (root / i).is_dir()]
        if absent:
            for include in absent:
                missing.setdefault(include, []).append(target.name)
            target = replace(target, includes=tuple(i for i in target.includes if i not in absent))
        if target.foreign:
            what = "is built from" if not target.sources else "compiles"
            findings.problems.append(
                f"{target.name} {what} files that are generated or outside the project, such as "
                f"{target.foreign[0]}; cxy builds only the project's files, and needs other "
                "code as Conan packages"
            )
            if not target.sources:
                continue
        if "C" in target.languages:
            findings.problems.append(f"{target.name} compiles C, which cxy cannot build yet")
        targets.append(target)
    for include, names in missing.items():
        who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        findings.warnings.append(
            f"{who} {'searches' if len(names) == 1 else 'search'} {include} for headers, which "
            "doesn't exist, so cxy leaves it out"
        )

    for target in targets:
        if target.unreadable:
            verb = "passes on" if _is_interface(target) else "is built with"
            findings.problems.append(
                f"{target.name} {verb} what cxy cannot read: {' '.join(target.unreadable)}"
            )
        for item, held in target.settled:
            verb = "passes on" if _is_interface(target) else "is built with"
            findings.warnings.append(
                f"{target.name} {verb} {item}, under a condition that CMake settled when it "
                f"configured the project here, which {'held' if held else 'did not hold'}; "
                f"cxy {'keeps' if held else 'leaves out'} what it gives on every system"
            )
    targets = _received(targets, findings)
    # The options an interface library passes on were reported with what receives them.
    targets = [replace(t, flags=()) if _is_interface(t) else t for t in targets]
    for target in targets:
        if _is_interface(target) and not target.includes and target.definitions:
            findings.problems.append(
                f"{target.name} passes on -D{' -D'.join(target.definitions)}, but has no "
                "headers in the project, so cxy has no library for them to come from"
            )
    default = Project(root, Manifest(name=name, version=version))
    tests = [t for t in targets if t.kind == "EXECUTABLE" and _is_test(default, t)]
    libraries = [
        t
        for t in targets
        if (t.kind in _LIBRARIES and t.sources) or (_is_interface(t) and t.includes)
    ]
    programs = [t for t in targets if t.kind == "EXECUTABLE" and t not in tests]
    for library in libraries:
        if _is_interface(library):
            continue
        if library.kind not in ("STATIC_LIBRARY", "SHARED_LIBRARY"):
            findings.warnings.append(f"cxy builds {library.name} as a static library")

    tables: dict[str, dict[str, Any]] = {}
    if len(libraries) > 1 or len(programs) > 1:
        layout, tables, mapped = _components(
            root, libraries, programs, tests, default.manifest.layout, findings
        )
    else:
        library = libraries[0] if libraries else None
        program = programs[0] if programs else None
        # [layout] describes a program only if its main file is main.cpp, or main.cc and so
        # on. Otherwise a [bin.NAME] table does, beside the library that [layout] describes.
        named = program is not None and not _main_by_name(program)
        layout = _layout(
            library, program, tests, targets, default.manifest.layout, findings, named=named
        )
        mapped = []
        if library is not None:
            mapped.append(Mapped(library, Kind.LIBRARY, name))
        if program is not None:
            uses = (name,) if library else ()
            program_name = _package_name(program.name) if named else name
            if named:
                table = _program_table(root, program, findings)
                if table is not None:
                    tables["bin"] = {program_name: table}
            mapped.append(Mapped(program, Kind.PROGRAM, program_name, uses))
    std = _standard(cmake, [*(m.target for m in mapped), *tests], findings)
    std_value: int | str = std
    if _extensions([*(m.target for m in mapped), *tests], findings):
        std_value = f"gnu{std}"
    for item in mapped:
        if item.kind is Kind.PROGRAM and item.target.file_name:
            built = PurePosixPath(item.target.file_name).stem
            if built != item.name:
                findings.warnings.append(f"cxy names the program {item.name}, not {built}")
    if cmake.options:
        listed = ", ".join(f"{k}={v}" for k, v in sorted(cmake.options.items()))
        findings.warnings.append(
            f"CMake options are not used; cxy builds as with these values: {listed}"
        )

    document = _document(name, version, std_value, recipe, layout)
    for section, named in tables.items():
        document[section] = named
    _carry_configured(
        root,
        build,
        cmake,
        targets,
        mapped,
        tables,
        document,
        configured,
        findings,
        configuring.builtins(name, version),
    )
    try:
        manifest = manifests.parse(tomlkit.dumps(document))
    except CxyError as error:
        findings.problems.append(f"cxy cannot describe the project this way: {error}")
        return tomlkit.dumps(document)
    try:
        configuring.check(root, manifest, resolved=False)
    except CxyError as error:
        findings.problems.append(str(error))
    project = Project(root, manifest)
    try:
        sources = project.sources()
    except CxyError as error:
        findings.problems.append(str(error))
        return tomlkit.dumps(document)

    separate = _compare(project, sources, mapped, tests, findings)
    if separate:
        document["test"] = {"separate": True}
    _check_frameworks(project, sources, document, findings)
    objects = {f.component.name for f in sources.programs if f.sources}
    named = {(section, name) for section, table in tables.items() for name in table}
    _carry_settings(project, mapped, tests, objects, document, named, findings)
    _check_inherited(
        [t for t in targets if t.sources], provided or Provided(), _openmp_users(targets), findings
    )
    text = tomlkit.dumps(document)
    try:
        manifests.parse(text)
    except CxyError as error:
        raise CxyError(f"the proposed {manifests.FILENAME} is invalid: {error}") from error
    return text


def _received(targets: Sequence[Target], findings: Findings) -> list[Target]:
    """Set apart what targets get from the project's own libraries, rather than from outside."""
    by_name = {target.name: target for target in targets}
    result = []
    for target in targets:
        linked: set[str] = set()
        pending = list(target.links)
        while pending:
            name = pending.pop()
            if name in by_name and name not in linked:
                linked.add(name)
                pending += by_name[name].links
        definitions = {d for name in linked for d in by_name[name].definitions}
        flags = {f: name for name in sorted(linked) for f in by_name[name].flags}
        received = [i[2:] for i in target.inherited if i.startswith("-D") and i[2:] in definitions]
        for item in target.inherited:
            if item in flags:
                findings.problems.append(
                    f"{target.name} is compiled with {item} from {flags[item]}, but cxy passes a "
                    "library's options on to nothing else"
                )
        inherited = tuple(i for i in target.inherited if i not in flags and i[2:] not in received)
        result.append(replace(target, inherited=inherited, received=tuple(received)))
    return result


def _is_interface(target: Target) -> bool:
    return target.kind == "INTERFACE_LIBRARY"


def _home(target: Target) -> str:
    """The directory of a library's code: its sources, or a header-only one's headers."""
    if not target.sources and target.includes:
        return target.includes[0]
    return _common(target.sources) or "."


def _package_name(text: str) -> str:
    name = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")
    name = re.sub(r"^[^a-z]+", "", name)
    try:
        manifests.check_name(name)
    except CxyError:
        return "project"
    return name


def _is_test(project: Project, target: Target) -> bool:
    patterns = project.manifest.layout.test_patterns
    return any(
        fnmatchcase(PurePosixPath(source).name, pattern)
        for source in target.sources
        for pattern in patterns
    ) or any(testing.detect(project, source) for source in target.sources)


@dataclass(frozen=True)
class Mapped:
    """A CMake target, and the component that cxy builds instead."""

    target: Target
    kind: Kind
    name: str
    uses: tuple[str, ...] = ()


_MAIN = re.compile(r"\bint\s+main\s*\(")


def _components(
    root: Path,
    libraries: Sequence[Target],
    programs: Sequence[Target],
    tests: Sequence[Target],
    default: Layout,
    findings: Findings,
) -> tuple[dict[str, str], dict[str, dict[str, Any]], list[Mapped]]:
    """Describe several libraries and programs in [lib.NAME] and [bin.NAME] tables.

    Return the layout settings, the tables, and which target each describes.
    """
    names: dict[str, str] = {}
    for target in (*libraries, *programs):
        base = _package_name(target.name)
        name, number = base, 2
        while name in names.values():
            name, number = f"{base}-{number}", number + 1
        names[target.name] = name
    by_name = {t.name: t for t in libraries}

    def uses(target: Target) -> tuple[str, ...]:
        return tuple(dict.fromkeys(names[link] for link in target.links if link in by_name))

    publics: dict[str, str] = {}

    def public(target: Target, visiting: tuple[str, ...] = ()) -> str:
        """Its public include directory: one that the libraries it uses do not provide."""
        if target.name in publics:
            return publics[target.name]
        own = _home(target)
        provided: set[str] = set()
        for link in target.links:
            if link in by_name and link not in visiting:
                used = by_name[link]
                provided |= {public(used, (*visiting, target.name)), _home(used)}
        if target.sources:
            candidates = [i for i in target.includes if i != own and i not in provided]
        else:  # A header-only library's own are all it passes on.
            candidates = list(target.includes)
        if len(candidates) > 1:
            findings.problems.append(
                f"{target.name} uses several include directories ({', '.join(candidates)}), but "
                f"cxy gives a library one: {candidates[0]}"
            )
        publics[target.name] = candidates[0] if candidates else own
        return publics[target.name]

    lib: dict[str, Any] = {}
    mapped = []
    for target in libraries:
        name = names[target.name]
        own = _home(target)
        table: dict[str, Any] = {"sources": own}
        if (include := public(target)) != own:
            table["include"] = include
        if used := uses(target):
            table["uses"] = list(used)
        if target.kind == "SHARED_LIBRARY":
            table["shared"] = True
        lib[name] = table
        mapped.append(Mapped(target, Kind.LIBRARY, name, used))

    bins: dict[str, Any] = {}
    every = tuple(names[t.name] for t in libraries)
    for target in programs:
        name = names[target.name]
        program = _program_table(root, target, findings)
        if program is None:
            continue
        used = uses(target)
        # Its own include directories: not its sources, nor what the libraries it uses give.
        provided = {program.get("sources")}
        for link in target.links:
            if link in by_name:
                provided |= {public(by_name[link]), _home(by_name[link])}
        candidates = [i for i in target.includes if i not in provided]
        if len(candidates) > 1:
            findings.problems.append(
                f"{target.name} uses several include directories ({', '.join(candidates)}), but "
                f"cxy gives a program one: {candidates[0]}"
            )
        if candidates:
            program["include"] = candidates[0]
        if set(used) != set(every):
            program["uses"] = list(used)
        bins[name] = program
        mapped.append(Mapped(target, Kind.PROGRAM, name, used if "uses" in program else every))

    layout = {}
    tests_dir = _tests_dir(libraries, tests, default)
    if tests_dir is not None and tests_dir not in (default.tests, "."):
        layout["tests"] = tests_dir
    tables = {key: value for key, value in (("lib", lib), ("bin", bins)) if value}
    return layout, tables, mapped


def _program_table(root: Path, target: Target, findings: Findings) -> dict[str, Any] | None:
    """A [bin.NAME] table's sources and main file, or None if its main file can't be found."""
    mains = _main_by_name(target)
    if not mains and len(target.sources) == 1:
        mains = list(target.sources)
    if len(mains) != 1:
        mains = [
            s
            for s in target.sources
            if _MAIN.search((root / s).read_text(encoding="utf-8", errors="replace"))
        ]
    if len(mains) != 1:
        findings.problems.append(
            f"cannot tell which file of {target.name} has main(): {', '.join(target.sources)}"
        )
        return None
    main = mains[0]
    others = [s for s in target.sources if s != main]
    table: dict[str, Any] = {}
    directory = _common(others) if others else None
    if directory is not None:
        table["sources"] = directory
    if directory is None or PurePosixPath(main) != PurePosixPath(directory, "main.cpp"):
        table["main"] = main
    return table


def _carry_configured(
    root: Path,
    build: Path | None,
    cmake: CMakeProject,
    targets: Sequence[Target],
    mapped: Sequence[Mapped],
    tables: Mapping[str, Any],
    document: tomlkit.TOMLDocument,
    configured: Sequence[str],
    findings: Findings,
    builtins: Mapping[str, str],
) -> None:
    """Write [configure] for the project's configure_file calls, and report the directories in
    the build tree that targets search for headers that the calls don't account for.

    ``configured`` holds the outputs that the cxy.toml being updated configures, and
    ``builtins`` the values that cxy gives templates, which [configure.values] needn't repeat.
    """
    searching: dict[str, list[Target]] = {}
    every_output: set[Path] = set()
    """Every file that a configure_file call wrote, cxy's or not."""
    for target in targets:
        for directory in target.generated_includes:
            searching.setdefault(directory, []).append(target)
    components = {item.target.name: item for item in mapped}
    accounted: set[str] = set()
    values: dict[str, str] = {}
    set_by: dict[str, str] = {}
    files: dict[str, dict[str, Any]] = {}
    if build is not None:
        root = root.resolve()
        build = build.resolve()
        outputs = []
        for call in cmake.configured:
            output = Path(call.output)
            if output.is_dir():
                output = output / Path(call.input).name
            outputs.append(output.resolve())
        every_output.update(outputs)
        read = {Path(call.input).resolve() for call in cmake.configured}
        written: dict[Path, str] = {}
        # What each call wrote, as performed here: a later call may have overwritten the file.
        texts: dict[Path, str] = {}
        for call, output in zip(cmake.configured, outputs, strict=True):
            source = Path(call.input).resolve()
            entry: dict[str, Any] = {}
            if source in written:
                entry["from"] = written[source]
                what = f"the output of configure.files.{written[source]}"
            elif source.is_relative_to(root) and not source.is_relative_to(build):
                entry["input"] = what = source.relative_to(root).as_posix()
            else:
                continue  # CMake's own modules, for example
            if not output.is_relative_to(build):
                findings.problems.append(
                    f"configure_file writes {output} from {what}, outside the build tree, "
                    "which cxy does not do"
                )
                continue
            below = PurePosixPath(output.relative_to(build).as_posix())
            homes = [
                (directory, target)
                for directory, searchers in searching.items()
                if below.is_relative_to(directory)
                for target in searchers
                if target.name in components
            ]
            if homes:
                # The deepest directory is the one that #include names the file from, and a
                # library that has it passes it on to what uses it.
                deepest = max(len(PurePosixPath(d).parts) for d, _ in homes)
                homes = [(d, t) for d, t in homes if len(PurePosixPath(d).parts) == deepest]
                directory, target = next(
                    ((d, t) for d, t in homes if components[t.name].kind is Kind.LIBRARY),
                    homes[0],
                )
                item = components[target.name]
                section = "lib" if item.kind is Kind.LIBRARY else "bin"
                entry["output"] = below.relative_to(directory).as_posix()
                entry["into"] = f"{section}.{item.name}" if section in tables else section
                accounted.add(directory)
            elif output in read:
                entry["output"] = below.name
            else:
                findings.warnings.append(
                    f"cxy leaves out the configure_file call for {what}, since nothing includes "
                    f"{below} from the build tree"
                )
                continue
            options = set(call.options)
            if "COPYONLY" in options:
                entry["substitute"] = "none"
            elif "@ONLY" not in options:
                entry["substitute"] = "all"
            if "ESCAPE_QUOTES" in options:
                entry["escape-quotes"] = True
            if "NEWLINE_STYLE" in options:
                findings.warnings.append(
                    f"cxy configures {what} with the template's own line endings, not "
                    "NEWLINE_STYLE's"
                )
            if source in texts:
                text = texts[source]
            else:
                text = source.read_text(encoding="utf-8", errors="replace")
            for variable in configuring.references(text, entry.get("substitute", "at")):
                value = call.values.get(variable)
                if value is None:
                    findings.warnings.append(
                        f"{variable} is not set where {what} is configured, so its value is empty"
                    )
                    value = ""
                if "\n" in value or "\r" in value:
                    findings.problems.append(
                        f"{variable} has more than one line where {what} is configured, which "
                        "[configure.values] cannot hold"
                    )
                elif variable in values and values[variable] != value:
                    findings.problems.append(
                        f"{variable} is {values[variable]!r} where {set_by[variable]} is "
                        f"configured, but {value!r} where {what} is; [configure.values] holds "
                        "one value for each name"
                    )
                elif variable not in values:
                    values[variable] = value
                    set_by[variable] = what
            texts[output] = configuring.perform(
                ConfiguredFile(
                    "",
                    "",
                    substitute=entry.get("substitute", "at"),
                    escape_quotes=entry.get("escape-quotes", False),
                ),
                text,
                {k: v for k, v in call.values.items() if v is not None},
            )
            if output in written:
                # A later call overwrites the file, as one configuring a file in place does,
                # so what the earlier call wrote is only a step towards it.
                step = _make_step(files, written[output], below.name)
                if entry.get("from") == written[output]:
                    entry["from"] = step
            base = _package_name(PurePosixPath(entry["output"]).name.split(".")[0])
            if "into" not in entry:
                base = f"{base}-step"
            name = _unused(files, base)
            files[name] = entry
            written[output] = name
        # Intermediates that no entry reads any more, since what read them was left out.
        while unread := [
            n
            for n, e in files.items()
            if "into" not in e and not any(o.get("from") == n for o in files.values())
        ]:
            for name in unread:
                del files[name]
    for directory, searchers in searching.items():
        names = [t.name for t in searchers]
        who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        verb = "includes" if len(names) == 1 else "include"
        # What else is there after configuring, such as headers that execute_process or file()
        # copied or wrote. A directory with one configured file may have others.
        others = []
        if build is not None:
            # With --update, what the cxy.toml being updated configures counts as written too.
            ours = {(build / directory / o).resolve() for o in configured}
            others = _unconfigured(build / directory, every_output | ours)
        if others:
            shown = ", ".join(others[:3]) + (
                f" and {len(others) - 3} more" if len(others) > 3 else ""
            )
            findings.problems.append(
                f"{who} {verb} headers from {directory} in the build tree that no configure_file "
                f"call writes: {shown}; cxy writes only configured files there"
            )
            continue
        if directory in accounted:
            continue
        if build is not None and any((build / directory / o).is_file() for o in configured):
            continue
        if (
            build is not None
            and not _has_files(build / directory)
            and _built_into(build, directory) is False
        ):
            # Nothing can be included from it, as from directories that don't exist.
            findings.warnings.append(
                f"{who} {'searches' if len(names) == 1 else 'search'} {directory} in the build "
                "tree for headers, but nothing configures or builds any there, so cxy leaves "
                "it out"
            )
            continue
        findings.problems.append(
            f"{who} {verb} headers from {directory} in the build tree, which no configure_file "
            "call that cxy can describe writes; cxy writes only configured files there"
        )
    if not files:
        return
    values = {k: v for k, v in values.items() if builtins.get(k) != v}
    configure = tomlkit.table(is_super_table=True)
    if values:
        configure["values"] = values
    entries = tomlkit.table(is_super_table=True)
    for name, entry in files.items():
        entries[name] = entry
    configure["files"] = entries
    document["configure"] = configure


_NINJA_BUILD = re.compile(r"build ((?:\$.|[^:$])*):")
_NINJA_PATH = re.compile(r"(?:\$.|[^ $])+")


def _built_into(build: Path, directory: str) -> bool | None:
    """Whether building writes files into a directory of the build tree, as custom commands
    may, from Ninja's build statements; None if there are none to read."""
    try:
        text = (build / "build.ninja").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    inside = (build / directory).resolve()
    for line in text.splitlines():
        match = _NINJA_BUILD.match(line)
        if match is None:
            continue
        for written in _NINJA_PATH.findall(match[1]):
            path = re.sub(r"\$(.)", r"\1", written)
            if (build / path).resolve().is_relative_to(inside):
                return True
    return False


def _has_files(directory: Path) -> bool:
    """Whether a directory has any files, CMake's own aside."""
    if not directory.is_dir():
        return False
    return any(
        path.is_file() and "CMakeFiles" not in path.relative_to(directory).parts
        for path in directory.rglob("*")
    )


def _unconfigured(directory: Path, written: set[Path]) -> list[str]:
    """The C++ files in a build-tree directory that no configure_file call wrote, relative to
    it, leaving out CMake's own files and the dependencies that FetchContent puts there."""
    if not directory.is_dir():
        return []
    found = []
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if (
            path.is_file()
            and is_cpp(path)
            and not {"CMakeFiles", "_deps"} & set(relative.parts)
            and path.resolve() not in written
        ):
            found.append(relative.as_posix())
    return found


def _unused(files: Mapping[str, Any], base: str) -> str:
    name, number = base, 2
    while name in files:
        name, number = f"{base}-{number}", number + 1
    return name


def _make_step(files: dict[str, dict[str, Any]], name: str, output: str) -> str:
    """Turn an entry into an intermediate, renamed with -step, that later entries read from,
    and return its name."""
    if "into" not in files[name]:
        return name
    step = _unused(files, f"{name}-step")
    entry = files[name]
    del entry["into"]
    entry["output"] = output
    renamed = {(step if n == name else n): e for n, e in files.items()}
    files.clear()
    files.update(renamed)
    for other in files.values():
        if other.get("from") == name:
            other["from"] = step
    return step


def _main_by_name(program: Target) -> list[str]:
    """Its main file, if exactly one of its sources is named main, or else nothing."""
    mains = [s for s in program.sources if PurePosixPath(s).stem == "main"]
    return mains if len(mains) == 1 else []


def _common(paths: Iterable[str]) -> str | None:
    parents = [str(PurePosixPath(path).parent) for path in paths]
    if not parents:
        return None
    return PurePosixPath(os.path.commonpath(parents)).as_posix() if len(parents) > 1 else parents[0]


def _layout(
    library: Target | None,
    program: Target | None,
    tests: Sequence[Target],
    targets: Sequence[Target],
    default: Layout,
    findings: Findings,
    *,
    named: bool = False,
) -> dict[str, str]:
    """Return the layout settings that differ from cxy's defaults.

    ``named`` is whether a [bin.NAME] table describes the program instead.
    """
    layout: dict[str, str] = {}
    lib_dir = _common(library.sources) if library else None
    if lib_dir is not None and lib_dir != default.lib:
        layout["lib"] = lib_dir

    src_dir = None
    if program is not None and not named:
        src_dir = str(PurePosixPath(_main_by_name(program)[0]).parent)
        if src_dir != default.src:
            layout["src"] = src_dir

    tests_dir = _tests_dir([library] if library else [], tests, default)
    if tests_dir is not None and tests_dir not in (default.tests, "."):
        layout["tests"] = tests_dir

    own_dirs = {d for d in (lib_dir, src_dir, tests_dir) if d is not None}
    candidates = list(
        dict.fromkeys(
            include
            for target in (library, program, *tests, *targets)
            if target is not None
            for include in target.includes
            if include not in own_dirs
        )
    )
    include_dir = candidates[0] if candidates else lib_dir if library else None
    if len(candidates) > 1:
        findings.problems.append(
            f"the project uses several include directories ({', '.join(candidates)}), but "
            f"cxy uses one: {candidates[0]}"
        )
    if include_dir is not None and include_dir != default.include:
        layout["include"] = include_dir

    return layout


def _tests_dir(libraries: Sequence[Target], tests: Sequence[Target], default: Layout) -> str | None:
    """The directory of the tests that are not beside the code they test."""
    compiled = {source for library in libraries for source in library.sources}
    others = [
        source
        for target in tests
        for source in target.sources
        if source not in compiled
        and not any(fnmatchcase(PurePosixPath(source).name, p) for p in default.test_patterns)
    ]
    return _common(others)


def _standard(cmake: CMakeProject, targets: Sequence[Target], findings: Findings) -> int:
    standards = [t.standard for t in targets if t.standard is not None]
    if not standards:
        findings.warnings.append(
            "the project does not choose a C++ standard, so package.std is 20; set the one it needs"
        )
        return 20
    std = max(standards)
    explicit = cmake.mentions_standard or any(t.standard_is_explicit for t in targets)
    if not explicit and cmake.toolchain_standard == std:
        findings.warnings.append(
            f"the project does not choose a C++ standard, so package.std is {std}, from your "
            "Conan profile; set the one it needs"
        )
    if std not in STANDARDS:
        newer = min((s for s in STANDARDS if s >= std), default=STANDARDS[-1])
        findings.problems.append(f"cxy cannot build C++{std}, so package.std is {newer}")
        return newer
    return std


def _extensions(targets: Sequence[Target], findings: Findings) -> bool:
    """Whether the project compiles in the GNU dialect, as CMake does unless told otherwise."""
    gnu = [t.name for t in targets if t.extensions is True]
    strict = [t.name for t in targets if t.extensions is False]
    if gnu and strict:
        findings.warnings.append(
            f"{', '.join(gnu)} {'compiles' if len(gnu) == 1 else 'compile'} with the GNU dialect "
            f"of C++, but {', '.join(strict)} without it; cxy compiles everything with it"
        )
    return bool(gnu)


def _document(
    name: str, version: str, std: int | str, recipe: Recipe, layout: Mapping[str, str]
) -> tomlkit.TOMLDocument:
    document = tomlkit.document()
    document["package"] = {"name": name, "version": version, "std": std}
    for section, test in (("dependencies", False), ("dev-dependencies", True)):
        table = tomlkit.table()
        for requirement in recipe.requirements:
            if requirement.test == test:
                table[requirement.name] = _requirement(requirement)
        document[section] = table
    if recipe.overrides:
        document["dependency-overrides"] = dict(recipe.overrides)
    if layout:
        document["layout"] = dict(layout)
    return document


def _requirement(requirement: Requirement) -> Any:
    if not requirement.force and not requirement.options:
        return requirement.version
    value = tomlkit.inline_table()
    value["version"] = requirement.version
    if requirement.force:
        value["force"] = True
    if requirement.options:
        options = tomlkit.inline_table()
        options.update(requirement.options)
        value["options"] = options
    return value


def _compare(
    project: Project,
    sources: Sources,
    mapped: Sequence[Mapped],
    tests: Sequence[Target],
    findings: Findings,
) -> bool:
    """Report files that cxy would build differently, and return whether tests are separate."""
    tests_dir = project.manifest.layout.tests
    found = {(f.component.kind, f.component.name): f for f in sources.components}
    built: set[str] = set()
    for item in mapped:
        built |= set(item.target.sources)
        ours: set[str] = set()
        if (component := found.pop((item.kind, item.name), None)) is not None:
            ours = {*component.sources, *([component.main] if component.main else [])}
        _differences(set(item.target.sources), ours, item.target.name, findings.problems)
    for component in found.values():
        if files := {*component.sources, *([component.main] if component.main else [])}:
            what = "a library or program that CMake does not build"
            _differences(set(), files, what, findings.problems)

    tested = {source for target in tests for source in target.sources} - built
    _differences(tested, {*sources.unit_tests, *sources.tests}, "the tests", findings.warnings)

    bundled = [t for t in tests if len([s for s in t.sources if s in sources.unit_tests]) > 1]
    for target in bundled:
        findings.warnings.append(
            f"cxy builds each test beside the code as its own program; CMake builds "
            f"{target.name} from several"
        )

    in_tests = [s for s in sources.tests if testing.is_test(project, s)]
    if len(in_tests) < 2:
        return False
    counts = [
        len([s for s in target.sources if s in in_tests])
        for target in tests
        if any(s in in_tests for s in target.sources)
    ]
    if counts and all(count == 1 for count in counts):
        return True
    if counts != [len(in_tests)]:
        findings.warnings.append(
            f"CMake groups the tests in {tests_dir}/ into programs in a way cxy cannot; cxy "
            "builds them as one program (or one each, with separate = true in [test])"
        )
    return False


def _differences(theirs: set[str], ours: set[str], what: str, into: list[str]) -> None:
    if missing := sorted(theirs - ours):
        into.append(f"cxy would not compile these files of {what}: {', '.join(missing)}")
    if extra := sorted(ours - theirs):
        into.append(
            f"cxy would also compile these files as part of {what}, which CMake does not: "
            f"{', '.join(extra)}"
        )


def _check_frameworks(
    project: Project,
    sources: Sources,
    document: tomlkit.TOMLDocument,
    findings: Findings,
) -> None:
    used = set().union(*(testing.detect(project, s) for s in (*sources.unit_tests, *sources.tests)))
    dependencies: Any = document["dependencies"]
    dev: Any = document["dev-dependencies"]
    for framework in sorted(used):
        if framework in dev:
            continue
        if framework in dependencies:
            dev[framework] = dependencies[framework]
            del dependencies[framework]
            findings.warnings.append(
                f"{framework} is a test framework, so it is in [dev-dependencies]"
            )
        else:
            findings.problems.append(
                f"the tests use {framework}, which the recipe does not require"
            )
    try:
        manifest = manifests.parse(tomlkit.dumps(document))
        testing.plan(Project(project.root, manifest), sources)
    except CxyError as error:
        findings.problems.append(str(error))


def _carry_settings(
    project: Project,
    mapped: Sequence[Mapped],
    tests: Sequence[Target],
    objects: set[str],
    document: tomlkit.TOMLDocument,
    named: Set[tuple[str, str]],
    findings: Findings,
) -> None:
    """Carry the definitions and options that the project sets into the manifest.

    cxy gives every target the [build] settings, and passes a library's definitions on to
    whatever uses it, and to the tests. A program's reach the tests if they link its
    ``objects``. ``named`` holds the [lib.NAME] and [bin.NAME] tables, as (section, name).
    """
    everything = [*(item.target for item in mapped), *tests]
    if not everything:
        return
    items = {item.target.name: item for item in mapped}

    def common(values: Sequence[tuple[str, ...]]) -> list[str]:
        return [v for v in values[0] if all(v in other for other in values[1:])]

    # cxy links everything with the [build] options, and a program with its own too.
    linked = [t for t in everything if t.kind in _LINKED_KINDS]
    build_link_flags = common([t.link_flags for t in linked]) if linked else []
    link_flags: dict[str, list[str]] = {}
    for target in everything:
        extra = [f for f in target.link_flags if f not in build_link_flags]
        item = items.get(target.name)
        if extra and item is not None and item.kind is Kind.PROGRAM:
            link_flags[target.name] = extra
        elif extra:
            findings.problems.append(
                f"{target.name} is linked with options cxy cannot set for it: {' '.join(extra)}"
            )
    usable = {d for t in everything for d in t.definitions if manifests.is_definition(d)}
    for definition in sorted({d for t in everything for d in t.definitions} - usable):
        findings.problems.append(f"cxy cannot set -D{definition}, which is not NAME or NAME=value")

    # What compiles nothing does not decide what everything is compiled with.
    compiling = [t for t in everything if t.sources] or everything
    build_defines = [d for d in common([t.definitions for t in compiling]) if d in usable]
    build_flags = common([t.flags for t in compiling])
    defines = {
        name: [d for d in item.target.definitions if d in usable and d not in build_defines]
        for name, item in items.items()
    }
    flags = {
        name: [f for f in item.target.flags if f not in build_flags] for name, item in items.items()
    }
    libraries = {item.name: item for item in mapped if item.kind is Kind.LIBRARY}

    def reached(names: Iterable[str]) -> set[str]:
        """The libraries used, directly or not."""
        found: set[str] = set()
        pending = list(names)
        while pending:
            name = pending.pop()
            if name in libraries and name not in found:
                found.add(name)
                pending += libraries[name].uses
        return found

    def given(target: Target) -> set[str]:
        """The definitions that cxy would compile a target with."""
        result = set(build_defines)
        item = items.get(target.name)
        if item is None:  # A test links every library, and the programs' objects.
            used = set(libraries)
            for program in mapped:
                if program.kind is Kind.PROGRAM and program.name in objects:
                    result |= set(defines[program.target.name])
        else:
            result |= set(defines[target.name])
            used = reached(item.uses)
        for name in used:
            result |= set(defines[libraries[name].target.name])
        return result

    dropped: dict[tuple[str, bool], list[str]] = {}
    for target in everything:
        allowed = {*build_flags, *flags.get(target.name, [])}
        files = _compiled_files(project, target.sources)

        def uses(definition: str, files: Mapping[str, str] = files) -> bool:
            macro = re.split(r"[=(]", definition, maxsplit=1)[0]
            pattern = re.compile(rf"\b{re.escape(macro)}\b")
            return any(pattern.search(text) for text in files.values())

        cxy_defines = given(target)
        cmake_defines = {*target.definitions, *target.received}
        for definition in sorted(cxy_defines - cmake_defines):
            if uses(definition):
                findings.problems.append(
                    f"cxy would also compile {target.name} with -D{definition}, which it uses"
                )
        for definition in target.definitions:
            if definition in usable and definition not in cxy_defines:
                dropped.setdefault((definition, uses(definition)), []).append(target.name)
        if extra := [f for f in target.flags if f not in allowed]:
            findings.problems.append(
                f"{target.name} is compiled with options cxy cannot set for it: {' '.join(extra)}"
            )
    for (definition, used), names in dropped.items():
        where = names[0] if len(names) == 1 else f"{len(names)} targets ({_some(names)})"
        verb = "is" if len(names) == 1 else "are"
        message = f"{where} {verb} compiled with -D{definition}, which cxy cannot set for them"
        if used:
            findings.problems.append(message)
        else:
            findings.warnings.append(f"{message}; nothing they compile uses it, so it is left out")

    # OpenMP, in [build] if everything links it, or if only the tests do, since cxy has no
    # settings for the tests alone. A library passes it on, so a test that uses one has it.
    build_openmp = all(t.openmp for t in everything)
    libraries_openmp = any(i.target.openmp for i in mapped if i.kind is Kind.LIBRARY)
    testing = [t.name for t in tests if t.openmp]
    if testing and not build_openmp and not libraries_openmp:
        build_openmp = True
        findings.warnings.append(
            f"only {_some(testing)} {'links' if len(testing) == 1 else 'link'} OpenMP, but "
            "cxy has no settings for the tests alone, so everything is built with it"
        )

    def settings(
        item_defines: list[str],
        item_flags: list[str],
        item_link_flags: list[str],
        openmp: bool = False,
    ) -> dict[str, Any]:
        table: dict[str, Any] = {}
        if item_defines:
            table["defines"] = item_defines
        if item_flags:
            table["flags"] = item_flags
        if item_link_flags:
            table["link-flags"] = item_link_flags
        if openmp:
            table["openmp"] = True
        return table

    if table := settings(build_defines, build_flags, build_link_flags, build_openmp):
        document["build"] = table
    for item in mapped:
        name = item.target.name
        table = settings(
            defines[name],
            flags[name],
            link_flags.get(name, []),
            item.target.openmp and not build_openmp,
        )
        section = "lib" if item.kind is Kind.LIBRARY else "bin"
        if (section, item.name) in named:
            existing: Any = document[section]
            existing[item.name].update(table)
            continue
        if item.kind is Kind.LIBRARY and item.target.kind == "SHARED_LIBRARY":
            table = {"shared": True, **table}
        if table:
            document[section] = table
    _carry_conditions(mapped, everything, compiling, linked, document, named, findings)


def _carry_conditions(
    mapped: Sequence[Mapped],
    everything: Sequence[Target],
    compiling: Sequence[Target],
    linked: Sequence[Target],
    document: tomlkit.TOMLDocument,
    named: Set[tuple[str, str]],
    findings: Findings,
) -> None:
    """Write [when] tables for the settings that targets have only under conditions."""
    items = {item.target.name: item for item in mapped}
    has = {target.name: set(target.conditional) for target in everything}
    when: dict[str, dict[tuple[str, ...], dict[str, list[str]]]] = {}

    def put(condition: str, path: tuple[str, ...], key: str, value: str) -> None:
        values = when.setdefault(condition, {}).setdefault(path, {}).setdefault(key, [])
        if value not in values:
            values.append(value)

    for entry in dict.fromkeys(c for t in everything for c in t.conditional):
        condition, key, value = entry
        if key == "defines" and not manifests.is_definition(value):
            findings.problems.append(
                f"cxy cannot set -D{value}, which is not NAME or NAME=value, when {condition}"
            )
            continue
        # As for other settings: what everything has goes in [build].
        group = linked if key == "link-flags" else compiling
        if group and all(entry in has[t.name] for t in group):
            put(condition, ("build",), key, value)
            continue
        for target in everything:
            if entry not in has[target.name]:
                continue
            item = items.get(target.name)
            if item is None or (key == "link-flags" and item.kind is Kind.LIBRARY):
                what = "linked" if key == "link-flags" else "compiled"
                findings.problems.append(
                    f"{target.name} is {what} with {value} when {condition}, which cxy cannot "
                    "set for it"
                )
                continue
            section = "lib" if item.kind is Kind.LIBRARY else "bin"
            path = (section, item.name) if (section, item.name) in named else (section,)
            put(condition, path, key, value)
    if not when:
        return
    tables = tomlkit.table(is_super_table=True)
    for condition, places in when.items():
        within = tomlkit.table(is_super_table=True)
        for path, values in places.items():
            table = tomlkit.table()
            for key, value in values.items():
                table[key] = value
            if len(path) == 1:
                within[path[0]] = table
            else:
                if path[0] not in within:
                    within[path[0]] = tomlkit.table(is_super_table=True)
                within[path[0]][path[1]] = table
        tables[condition] = within
    document["when"] = tables


_OPENMP_ITEM = re.compile(
    r"-f?openmp(=\S+)?|/openmp(:\S+)?|-Xclang -fopenmp|-qopenmp|-l(gomp|omp|iomp5)"
    r"|.*[/\\](lib)?(gomp|omp|iomp5|vcomp\w*)\.(so[.\d]*|a|dylib|lib)"
    # libgomp needs threads, which FindOpenMP links too.
    r"|-pthread|-lpthread|.*[/\\]libpthread\.(so[.\d]*|a)"
)
"""What CMake's OpenMP::OpenMP_CXX gives a target, with GCC, Clang and MSVC."""


def _openmp_users(targets: Sequence[Target]) -> set[str]:
    """The targets that link OpenMP, themselves or through the project's libraries."""
    by_name = {target.name: target for target in targets}
    users: set[str] = set()

    def uses(target: Target, visiting: frozenset[str] = frozenset()) -> bool:
        if target.openmp or target.name in users:
            return True
        return any(
            uses(by_name[link], visiting | {target.name})
            for link in target.links
            if link in by_name and link not in visiting
        )

    for target in targets:
        if uses(target):
            users.add(target.name)
    return users


def _check_inherited(
    targets: Sequence[Target], provided: Provided, openmp: Set[str], findings: Findings
) -> None:
    """Report what targets get from somewhere other than Conan, such as CMake's find modules,
    apart from what OpenMP gives those in ``openmp``, which cxy links with openmp = true."""
    groups: dict[tuple[str, ...], list[str]] = {}
    for target in targets:
        items = tuple(
            item
            for item in target.inherited
            if not provided.provides(item)
            and not (target.name in openmp and _OPENMP_ITEM.fullmatch(item.strip().strip('"')))
        )
        if items:
            groups.setdefault(items, []).append(target.name)
    for items, names in groups.items():
        where = names[0] if len(names) == 1 else f"{len(names)} targets ({_some(names)})"
        verb = "is" if len(names) == 1 else "are"
        findings.problems.append(
            f"{where} {verb} built with {' '.join(items)}, which come from something other than "
            "a Conan package, such as a CMake find module; cxy builds only with Conan packages"
        )


def _some(names: Sequence[str], limit: int = 3) -> str:
    shown = ", ".join(names[:limit])
    return shown if len(names) <= limit else f"{shown}, ..."


def _compiled_files(project: Project, sources: Iterable[str]) -> dict[str, str]:
    """Return the project files compiled with these sources, with their text."""
    found: dict[str, str] = {}
    pending = list(sources)
    while pending:
        current = pending.pop()
        if current in found:
            continue
        path = project.root / current
        if not path.is_file():
            continue
        found[current] = path.read_text(encoding="utf-8", errors="replace")
        pending += closure.included_files(project, current)
    return found

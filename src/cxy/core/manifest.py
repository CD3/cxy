"""The cxy.toml model."""

import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, fields, replace
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from cxy.core import conditions
from cxy.core.conditions import Condition
from cxy.core.errors import CxyError

FILENAME = "cxy.toml"
TOOLS = ("clang-format", "clang-tidy", "cmake-lint", "cppcheck", "gersemi", "ruff")
TEST_FRAMEWORKS = ("catch2", "gtest")
STANDARDS = (11, 14, 17, 20, 23, 26)
RESERVED_NAMES = {"all", "clean", "help", "install", "package", "test"}
_PACKAGE_NAME = re.compile(r"[a-z][a-z0-9_-]*")
_TOOL_VERSION = re.compile(r"[0-9][0-9A-Za-z.]*")
_CONAN_NAME = re.compile(r"[a-z0-9_][a-z0-9_+.-]+")
_DEFINE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(=.*)?", re.DOTALL)
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_SYSTEM_LIBRARY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")
LIBRARY_KEYS = frozenset({"defines", "flags", "system-libs", "openmp"})
"""The settings of a library, as of anything else that compiles."""
PROGRAM_KEYS = LIBRARY_KEYS | {"link-flags"}
"""The settings of a program, or of everything, which is also linked."""

OptionValue = str | bool | int
SOURCE_SUFFIXES = {".cpp", ".cc", ".cxx", ".c++"}
HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx"}


@dataclass(frozen=True)
class Dependency:
    name: str
    version: str
    options: Mapping[str, OptionValue] = field(default_factory=dict)
    force: bool = False
    cmake_package: str | None = None
    cmake_targets: tuple[str, ...] = ()

    @property
    def ref(self) -> str:
        return f"{self.name}/{self.version}"


@dataclass(frozen=True)
class Layout:
    lib: str = "lib"
    src: str = "src"
    include: str = "include"
    tests: str = "tests"
    build: str = "build"
    test_patterns: tuple[str, ...] = ("*_test.cpp", "*.test.cpp")


@dataclass(frozen=True)
class Settings:
    """How to compile something."""

    defines: tuple[str, ...] = ()
    """Preprocessor definitions, as NAME or NAME=value."""
    flags: tuple[str, ...] = ()
    """Compiler options, passed as they are."""
    link_flags: tuple[str, ...] = ()
    """Linker options, passed as they are. Only programs, and everything, have them."""
    system_libs: tuple[str, ...] = ()
    """Libraries of the system to link, such as ws2_32 or dl."""
    openmp: bool = False
    """Whether it compiles and links with OpenMP, which comes with the compiler. A library's
    passes on to whatever uses it."""

    def __bool__(self) -> bool:
        return any(getattr(self, f.name) for f in fields(self) if f.name != "shared")


@dataclass(frozen=True)
class LibrarySettings(Settings):
    shared: bool = False


@dataclass(frozen=True)
class Conditional:
    """Settings that apply only when a condition holds, from a [when.'<condition>'] table."""

    text: str
    """The condition as written."""
    condition: Condition
    build: Settings = Settings()
    library: Settings = Settings()
    """For the library that [layout] describes."""
    program: Settings = Settings()
    """For the program that [layout] describes."""
    libraries: Mapping[str, Settings] = field(default_factory=dict)
    """For [lib.NAME] libraries, by name."""
    programs: Mapping[str, Settings] = field(default_factory=dict)
    """For [bin.NAME] programs, by name."""
    dependencies: tuple[Dependency, ...] = ()
    dev_dependencies: tuple[Dependency, ...] = ()
    shared: Mapping[str, bool] = field(default_factory=dict)
    """Whether libraries are shared, by where they are in cxy.toml, such as lib.core."""
    sources: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Directories with more sources of components, by where they are in cxy.toml."""
    values: Mapping[str, str] = field(default_factory=dict)
    """Values for configured files, which replace those in [configure.values]."""

    @property
    def where(self) -> str:
        """Where it is in cxy.toml."""
        return f"when.{toml_key(self.text)}"


_CONFIGURE_NAME = re.compile(r"[A-Za-z_0-9/.+-]+")
"""What CMake allows between the @s of a reference in a configured file."""
SUBSTITUTIONS = ("at", "all", "none")
"""How configured files are substituted: @VAR@ only, ${VAR} too, or not at all."""


@dataclass(frozen=True)
class ConfiguredFile:
    """A file that CMake configures from a template, from a [configure.files.NAME] table."""

    name: str
    output: str
    """Its path in the build tree, as #include names it."""
    input: str | None = None
    """A template in the project, relative to the root, or None if ``after`` gives it."""
    after: str | None = None
    """The entry whose output is its input, from its ``from`` key."""
    into: str | None = None
    """Where the component whose include directories have it is described, such as lib.core, or
    None for an intermediate, which another entry reads."""
    substitute: str = "at"
    escape_quotes: bool = False

    @property
    def where(self) -> str:
        """Where it is in cxy.toml."""
        return f"configure.files.{toml_key(self.name)}"


class Kind(StrEnum):
    LIBRARY = "library"
    PROGRAM = "program"


@dataclass(frozen=True)
class Component:
    """Where to find the files of a library or program that the project builds."""

    name: str
    kind: Kind
    directory: str | None
    """Its sources and private headers. A program may have only a main file."""
    include: str | None = None
    """A library's public headers, or a directory of headers that a program's sources include."""
    main: str | None = None
    """A program's main file. Without a suffix, it may have that of any source, and must be in
    the program's directory."""
    uses: tuple[str, ...] = ()
    """The libraries that it links."""
    settings: Settings = Settings()
    """Its definitions reach whatever uses it; its flags apply only to its own sources."""
    shared: bool = False

    @property
    def target(self) -> str:
        return f"{self.name}_lib" if self.kind is Kind.LIBRARY else self.name

    @property
    def objects(self) -> str:
        """The target for a program's sources apart from its main file, which tests link."""
        return f"{self.name}_app"

    @property
    def where(self) -> str:
        """Where it is described in cxy.toml."""
        return f"{'lib' if self.kind is Kind.LIBRARY else 'bin'}.{self.name}"

    def is_main(self, path: PurePosixPath, owned: bool) -> bool:
        """Whether a file is this program's main file. ``owned`` is whether it is in the
        program's directory, rather than a deeper one of another component."""
        if self.main is None:
            return False
        main = PurePosixPath(self.main)
        if main.suffix in SOURCE_SUFFIXES:
            return path == main
        return owned and path.suffix in SOURCE_SUFFIXES and path.with_suffix("") == main


@dataclass(frozen=True)
class Metadata:
    """What [package] says about the project for those who find its package, which a recipe
    carries, and where its releases can be downloaded."""

    description: str | None = None
    license: str | None = None
    """An SPDX expression, such as "MIT" or "Apache-2.0"."""
    homepage: str | None = None
    repository: str | None = None
    topics: tuple[str, ...] = ()
    license_files: tuple[str, ...] | None = None
    """Patterns, relative to the project root; if None, the root's LICENSE and COPYING files."""
    source: str | None = None
    """The URL of a release's source archive, with {version} for the version."""

    def source_url(self, version: str) -> str | None:
        """Where the source archive of a version is, by default a GitHub repository's tag
        v{version}."""
        template = self.source
        if template is None and self.repository is not None:
            repository = self.repository.rstrip("/").removesuffix(".git")
            if repository.startswith("https://github.com/"):
                template = f"{repository}/archive/refs/tags/v{{version}}.tar.gz"
        return None if template is None else template.replace("{version}", version)


METADATA_KEYS = {
    "description",
    "license",
    "homepage",
    "repository",
    "topics",
    "license-files",
    "source",
}


@dataclass(frozen=True)
class Manifest:
    name: str
    version: str
    std: int = 20
    extensions: bool = False
    """Whether the compiler's extensions are on, as with std = "gnu20": -std=gnu++20 rather than
    -std=c++20 with GCC and Clang. MSVC has no such mode."""
    dependencies: tuple[Dependency, ...] = ()
    dev_dependencies: tuple[Dependency, ...] = ()
    overrides: Mapping[str, str] = field(default_factory=dict)
    layout: Layout = field(default_factory=Layout)
    test_framework: str | None = None
    """The framework of tests that do not show which they use."""

    test_working_directory: str | None = None
    """Where tests run, relative to the project root; by default, the build directory."""

    test_separate: bool = False
    """Whether each test in the tests directory is its own program."""

    tools: Mapping[str, str] = field(default_factory=dict)
    """Pinned versions of formatters and linters."""

    build: Settings = Settings()
    """Settings for everything the project compiles, tests included."""
    library: LibrarySettings = LibrarySettings()
    """Settings for the library that [layout] describes."""
    program: Settings = Settings()
    """Settings for the program that [layout] describes."""
    libraries: tuple[Component, ...] = ()
    """Those in [lib.NAME] tables, which replace the one that [layout] describes."""
    programs: tuple[Component, ...] = ()
    """Those in [bin.NAME] tables, which replace the one that [layout] describes."""
    when: tuple[Conditional, ...] = ()
    """Settings that depend on the platform, compiler or build type."""
    configure_values: Mapping[str, str] = field(default_factory=dict)
    """The variables that configured files use, from [configure.values]."""
    configured_files: tuple[ConfiguredFile, ...] = ()
    """From [configure.files], with each entry after the one it reads."""
    metadata: Metadata = Metadata()
    """What a package's recipe says about the project."""
    declared: "Manifest | None" = field(default=None, compare=False, repr=False)
    """For a manifest whose conditions are resolved, the manifest as written."""

    def resolve(self, settings: Mapping[str, str]) -> "Manifest":
        """Return the manifest for a configuration, given its Conan host settings, with the
        settings of each [when] table that applies added to the others."""
        manifest = replace(self, when=(), declared=self.declared or self)
        for conditional in self.when:
            if not conditions.evaluate(conditional.condition, settings):
                continue
            manifest = replace(
                manifest,
                build=_added(manifest.build, conditional.build),
                program=_added(manifest.program, conditional.program),
                library=replace(
                    _added(manifest.library, conditional.library),
                    shared=conditional.shared.get(f"lib.{self.name}", manifest.library.shared),
                ),
                libraries=tuple(
                    replace(
                        c,
                        settings=_added(c.settings, conditional.libraries.get(c.name)),
                        shared=conditional.shared.get(c.where, c.shared),
                    )
                    for c in manifest.libraries
                ),
                programs=tuple(
                    replace(c, settings=_added(c.settings, conditional.programs.get(c.name)))
                    for c in manifest.programs
                ),
                dependencies=(*manifest.dependencies, *conditional.dependencies),
                dev_dependencies=(*manifest.dev_dependencies, *conditional.dev_dependencies),
                configure_values={**manifest.configure_values, **conditional.values},
            )
        return manifest

    def conditional(self, component: Component) -> list[tuple[Conditional, Settings]]:
        """The [when] tables with settings for a component, and those settings."""
        named = self.libraries if component.kind is Kind.LIBRARY else self.programs
        result = []
        for conditional in self.when:
            if named:
                by_name = (
                    conditional.libraries
                    if component.kind is Kind.LIBRARY
                    else conditional.programs
                )
                settings = by_name.get(component.name, Settings())
            elif component.kind is Kind.LIBRARY:
                settings = conditional.library
            else:
                settings = conditional.program
            if settings:
                result.append((conditional, settings))
        return result

    @property
    def cppstd(self) -> str:
        """The standard as Conan's compiler.cppstd spells it, such as 20 or gnu20."""
        return f"gnu{self.std}" if self.extensions else str(self.std)

    @property
    def components(self) -> tuple[Component, ...]:
        """The libraries, then the programs."""
        layout = self.layout
        libraries = self.libraries or (
            Component(
                self.name,
                Kind.LIBRARY,
                layout.lib,
                include=layout.include,
                settings=Settings(
                    self.library.defines,
                    self.library.flags,
                    system_libs=self.library.system_libs,
                    openmp=self.library.openmp,
                ),
                shared=self.library.shared,
            ),
        )
        programs = self.programs or (
            Component(
                self.name,
                Kind.PROGRAM,
                layout.src,
                main=PurePosixPath(layout.src, "main").as_posix(),
                uses=tuple(library.name for library in libraries),
                settings=self.program,
            ),
        )
        return (*libraries, *programs)

    @property
    def include_directories(self) -> tuple[str, ...]:
        """Where the project's own includes are found, after the including file's directory."""
        components = self.components
        public = (c.include for c in components if c.include is not None)
        return (*public, *(c.directory for c in components if c.directory is not None))


def _standard(value: Any) -> tuple[int, bool]:
    """package.std: a number for standard C++, or gnu and a number for the GNU dialect."""
    text = value if isinstance(value, str) else None
    number = value.removeprefix("gnu") if text is not None else value
    if text is not None and text.startswith("gnu") and number.isdigit():
        number = int(number)
    if isinstance(number, int) and not isinstance(number, bool) and number in STANDARDS:
        return number, text is not None
    listed = ", ".join(map(str, STANDARDS))
    raise CxyError(
        f'package.std must be one of {listed}, or "gnu" and one of them, such as "gnu20" for '
        "GCC's and Clang's extensions"
    )


def load(path: Path) -> Manifest:
    try:
        return parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise CxyError(f"cannot read {path}: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise CxyError(f"{path}: {error}") from error
    except CxyError as error:
        raise CxyError(f"{path}: {error}") from error


def parse(text: str) -> Manifest:
    data = tomllib.loads(text)
    _known(
        data,
        {
            "package",
            "dependencies",
            "dev-dependencies",
            "dependency-overrides",
            "layout",
            "test",
            "tools",
            "build",
            "lib",
            "bin",
            "when",
            "configure",
        },
        "top level",
    )
    package = _table(data, "package")
    _known(package, {"name", "version", "std", *METADATA_KEYS}, "[package]")
    name = _string(package.get("name"), "package.name")
    check_name(name)
    std, extensions = _standard(package.get("std", 20))

    dependencies = _dependencies(data, "dependencies")
    dev_dependencies = _dependencies(data, "dev-dependencies")
    overrides = {
        _conan_name(key): _string(value, f"dependency-overrides.{key}")
        for key, value in _table(data, "dependency-overrides").items()
    }
    direct = {dependency.name for dependency in dependencies}
    if duplicate := sorted(direct & {dependency.name for dependency in dev_dependencies}):
        raise CxyError(f"{duplicate[0]!r} is in both dependencies and dev-dependencies")
    for dependency in (*dependencies, *dev_dependencies):
        if dependency.name in overrides:
            raise CxyError(
                f"{dependency.name!r} is a direct dependency, so it cannot be in "
                "[dependency-overrides]; set its version there and add force = true"
            )
    layout = _layout(_table(data, "layout"))
    library, libraries = _libraries(_table(data, "lib"), layout)
    program, programs = _programs(_table(data, "bin"), layout, libraries or (name,))
    manifest = Manifest(
        name=name,
        version=_string(package.get("version"), "package.version"),
        std=std,
        extensions=extensions,
        dependencies=dependencies,
        dev_dependencies=dev_dependencies,
        overrides=overrides,
        layout=layout,
        test_framework=_test_framework(_table(data, "test")),
        test_working_directory=_test_working_directory(_table(data, "test")),
        test_separate=_boolean(_table(data, "test").get("separate", False), "test.separate"),
        tools=_tools(_table(data, "tools")),
        build=_settings(_table(data, "build"), "build", PROGRAM_KEYS, known=True),
        library=library,
        program=program,
        libraries=libraries,
        programs=programs,
        when=_conditionals(_table(data, "when"), name, layout, libraries, programs),
        metadata=_metadata(package),
    )
    values, files = _configure(_table(data, "configure"), manifest.components, manifest)
    manifest = replace(manifest, configure_values=values, configured_files=files)
    _check_components(manifest.components)
    _check_conditional_dependencies(manifest)
    _check_conditional_components(manifest)
    return manifest


def _metadata(package: Mapping[str, Any]) -> Metadata:
    def text(key: str) -> str | None:
        value = package.get(key)
        return None if value is None else _string(value, f"package.{key}")

    source = text("source")
    if source is not None and "{version}" not in source:
        raise CxyError(
            "package.source must contain {version}, where each release's version goes, as in "
            '"https://example.com/demo-{version}.tar.gz"'
        )
    files = package.get("license-files")
    return Metadata(
        description=text("description"),
        license=text("license"),
        homepage=text("homepage"),
        repository=text("repository"),
        topics=_strings(package.get("topics", []), "package.topics"),
        license_files=None if files is None else _strings(files, "package.license-files"),
        source=source,
    )


def is_definition(text: str) -> bool:
    """Whether a preprocessor definition is NAME or NAME=value."""
    return _DEFINE.fullmatch(text) is not None


def toml_key(key: str) -> str:
    """Write a key as it would appear in a dotted TOML key."""
    if _BARE_KEY.fullmatch(key):
        return key
    return f"'{key}'" if "'" not in key and key.isprintable() else json.dumps(key)


def check_name(name: str) -> None:
    if not _PACKAGE_NAME.fullmatch(name) or name in RESERVED_NAMES:
        raise CxyError(
            f"invalid package name {name!r}: use lowercase letters, digits, '-' and '_', "
            "starting with a letter, and avoid CMake's built-in target names"
        )


def check_dependency_name(name: str) -> None:
    _conan_name(name)


def _dependencies(data: Mapping[str, Any], section: str, where: str = "") -> tuple[Dependency, ...]:
    prefix = f"{where}.{section}" if where else section
    return tuple(
        _dependency(_conan_name(name), value, f"{prefix}.{name}")
        for name, value in _table(data, section, where).items()
    )


def _dependency(name: str, value: Any, where: str) -> Dependency:
    if isinstance(value, str):
        return Dependency(name, _string(value, where))
    if not isinstance(value, dict):
        raise CxyError(f"{where} must be a version string or a table")
    _known(value, {"version", "options", "force", "cmake"}, where)
    force = _boolean(value.get("force", False), f"{where}.force")
    options = _table(value, "options", where)
    for key, option in options.items():
        if not isinstance(option, (str, bool, int)):
            raise CxyError(f"{where}.options.{key} must be a string, boolean or integer")
    cmake = _table(value, "cmake", where)
    _known(cmake, {"package", "targets"}, f"{where}.cmake")
    package = cmake.get("package")
    return Dependency(
        name=name,
        version=_string(value.get("version"), f"{where}.version"),
        options=options,
        force=force,
        cmake_package=None if package is None else _string(package, f"{where}.cmake.package"),
        cmake_targets=_strings(cmake.get("targets", []), f"{where}.cmake.targets"),
    )


def _settings(
    table: Mapping[str, Any], where: str, keys: frozenset[str], known: bool = False
) -> Settings:
    if "link-flags" in table and "link-flags" not in keys:
        raise CxyError(
            f"{where}.link-flags: only programs have their own link options; use build.link-flags"
        )
    if known:
        _known(table, keys, f"[{where}]")
    defines = _strings(table.get("defines", []), f"{where}.defines")
    for define in defines:
        if not is_definition(define):
            raise CxyError(f"{where}.defines: {define!r} is not NAME or NAME=value")
    flags = _strings(table.get("flags", []), f"{where}.flags")
    for flag in flags:
        if flag.startswith(("-D", "/D")):
            raise CxyError(f"{where}.flags: put {flag!r} in {where}.defines, without -D")
    link_flags = _strings(table.get("link-flags", []), f"{where}.link-flags")
    for flag in link_flags:
        if name := _library_name(flag):
            raise CxyError(f"{where}.link-flags: put {flag!r} in {where}.system-libs, as {name!r}")
    system_libs = _strings(table.get("system-libs", []), f"{where}.system-libs")
    for library in system_libs:
        if (name := _library_name(library)) and name != library:
            raise CxyError(f"{where}.system-libs: write {library!r} as {name!r}")
        if not _SYSTEM_LIBRARY.fullmatch(library):
            raise CxyError(
                f"{where}.system-libs: {library!r} is not the name of a library, such as ws2_32"
            )
    openmp = _boolean(table.get("openmp", False), f"{where}.openmp")
    return Settings(defines, flags, link_flags, tuple(dict.fromkeys(system_libs)), openmp)


def _library_name(text: str) -> str | None:
    """The name of a library that a linker option names, as in -lws2_32 or ws2_32.lib."""
    if text.startswith("-l") and len(text) > 2:
        return text[2:]
    if text.lower().endswith(".lib") and len(text) > 4 and not re.search(r"[/\\:]", text):
        return text[:-4]
    return None


def _added(settings: Any, extra: Settings | None) -> Any:
    """Add a [when] table's settings to others. Definitions are not repeated; flags are
    passed as they are, since a repeated flag may matter."""
    if extra is None:
        return settings
    return replace(
        settings,
        defines=tuple(dict.fromkeys((*settings.defines, *extra.defines))),
        flags=(*settings.flags, *extra.flags),
        link_flags=(*settings.link_flags, *extra.link_flags),
        system_libs=tuple(dict.fromkeys((*settings.system_libs, *extra.system_libs))),
        openmp=settings.openmp or extra.openmp,
    )


def _conditionals(
    table: Mapping[str, Any],
    package: str,
    layout: Layout,
    libraries: Sequence[Component],
    programs: Sequence[Component],
) -> tuple[Conditional, ...]:
    result = []
    for text, value in table.items():
        where = f"when.{toml_key(text)}"
        try:
            condition = conditions.parse(text)
        except CxyError as error:
            raise CxyError(f"[{where}]: {error}") from error
        if not isinstance(value, dict):
            raise CxyError(f"{where} must be a table")
        _known(
            value,
            {"build", "lib", "bin", "dependencies", "dev-dependencies", "configure"},
            f"[{where}]",
        )
        configure = _table(value, "configure", where)
        if "files" in configure:
            raise CxyError(f"{where}.configure.files: configured files cannot depend on conditions")
        _known(configure, {"values"}, f"[{where}.configure]")
        shared: dict[str, bool] = {}
        sources: dict[str, tuple[str, ...]] = {}
        library, named_libraries = _conditional_components(
            _table(value, "lib", where),
            f"{where}.lib",
            libraries,
            "lib",
            package,
            layout,
            shared,
            sources,
        )
        program, named_programs = _conditional_components(
            _table(value, "bin", where),
            f"{where}.bin",
            programs,
            "bin",
            package,
            layout,
            shared,
            sources,
        )
        result.append(
            Conditional(
                text,
                condition,
                build=_settings(
                    _table(value, "build", where), f"{where}.build", PROGRAM_KEYS, known=True
                ),
                library=library,
                program=program,
                libraries=named_libraries,
                programs=named_programs,
                dependencies=_dependencies(value, "dependencies", where),
                dev_dependencies=_dependencies(value, "dev-dependencies", where),
                shared=shared,
                sources=sources,
                values=_configure_values(
                    _table(configure, "values", f"{where}.configure"),
                    f"{where}.configure.values",
                ),
            )
        )
    return tuple(result)


def _check_conditional_components(manifest: Manifest) -> None:
    """Check what [when] tables say about the kind and sources of components."""
    components = manifest.components
    directories = {c.directory: c.where for c in components if c.directory is not None}
    claimed: dict[str, tuple[str, Conditional]] = {}
    for index, conditional in enumerate(manifest.when):
        for component, value in conditional.shared.items():
            where = f"{conditional.where}.{component}.shared"
            if conditions.needs_generator_expression(conditional.condition):
                raise CxyError(
                    f"{where}: whether a library is shared cannot depend on the build type, "
                    "since CMake chooses it before the build type"
                )
            for other in manifest.when[:index]:
                if other.shared.get(component, value) != value and conditions.can_both_hold(
                    other.condition, conditional.condition
                ):
                    raise CxyError(
                        f"{where} and {other.where}.{component}.shared differ, and both can "
                        "apply at once"
                    )
        for component, extra in conditional.sources.items():
            where = f"{conditional.where}.{component}.extra-sources"
            for directory in extra:
                if directory in directories:
                    raise CxyError(
                        f"{where}: {directory} is the sources directory of "
                        f"{directories[directory]}, whatever the platform"
                    )
                if directory in claimed:
                    owner, other = claimed[directory]
                    raise CxyError(
                        f"{where}: {directory} is also in {other.where}.{owner}.extra-sources; "
                        "to compile it under either condition, combine them with any(...)"
                    )
                claimed[directory] = (component, conditional)


def _configure(
    table: Mapping[str, Any], components: Sequence[Component], manifest: Manifest
) -> tuple[dict[str, str], tuple[ConfiguredFile, ...]]:
    """Read [configure]: the values, and the files in the order to configure them."""
    _known(table, {"values", "files"}, "[configure]")
    values = _configure_values(_table(table, "values", "configure"), "configure.values")
    layout = manifest.layout
    wheres = {c.where for c in components}
    # The library and program that [layout] describes are lib and bin.
    short = {
        "lib": None if manifest.libraries else f"lib.{manifest.name}",
        "bin": None if manifest.programs else f"bin.{manifest.name}",
    }
    entries: dict[str, ConfiguredFile] = {}
    for name, value in _table(table, "files", "configure").items():
        where = f"configure.files.{toml_key(name)}"
        if not isinstance(value, dict):
            raise CxyError(f"{where} must be a table")
        if not _PACKAGE_NAME.fullmatch(name):
            raise CxyError(
                f"invalid name {where}: use lowercase letters, digits, '-' and '_', starting "
                "with a letter"
            )
        _known(
            value, {"input", "from", "output", "into", "substitute", "escape-quotes"}, f"[{where}]"
        )
        if ("input" in value) == ("from" in value):
            raise CxyError(f"{where} needs either input, a template in the project, or from")
        input_path = None
        if "input" in value:
            input_path = _inside(value["input"], f"{where}.input")
            path = PurePosixPath(input_path)
            if path.suffix in SOURCE_SUFFIXES | HEADER_SUFFIXES:
                raise CxyError(
                    f"{where}.input must not be named like C++, since cxy would also compile, "
                    f"format or lint it; name it {path.name}.in"
                )
            if path.is_relative_to(layout.build):
                raise CxyError(f"{where}.input cannot be inside layout.build")
        output = _inside(value.get("output"), f"{where}.output")
        if PurePosixPath(output).suffix in SOURCE_SUFFIXES:
            raise CxyError(f"{where}.output: configured sources are not supported yet")
        into = None
        if "into" in value:
            written = _string(value["into"], f"{where}.into")
            into = short.get(written, written)
            if into is None or into not in wheres:
                hint = (
                    f"; with [{written}.NAME] tables, use {written}.NAME"
                    if written in short
                    else ""
                )
                raise CxyError(f"{where}.into: there is no component {written}{hint}")
        substitute = value.get("substitute", "at")
        if substitute not in SUBSTITUTIONS:
            raise CxyError(
                f"{where}.substitute must be one of {', '.join(map(repr, SUBSTITUTIONS))}"
            )
        entries[name] = ConfiguredFile(
            name,
            output,
            input=input_path,
            after=_string(value["from"], f"{where}.from") if "from" in value else None,
            into=into,
            substitute=substitute,
            escape_quotes=_boolean(value.get("escape-quotes", False), f"{where}.escape-quotes"),
        )
    read = {entry.after for entry in entries.values()}
    written: dict[tuple[str, str], str] = {}
    for entry in entries.values():
        if entry.after is not None and entry.after not in entries:
            raise CxyError(f"{entry.where}.from: there is no entry {entry.after!r}")
        if entry.into is None and entry.name not in read:
            raise CxyError(
                f"{entry.where} has no into, so it is an intermediate, but no entry reads it "
                "with from"
            )
        if entry.into is not None:
            key = (entry.into, entry.output)
            if key in written:
                raise CxyError(
                    f"{written[key]} and {entry.where} both write {entry.output} into {entry.into}"
                )
            written[key] = entry.where
    ordered: list[ConfiguredFile] = []

    def visit(entry: ConfiguredFile, path: tuple[str, ...]) -> None:
        if entry in ordered:
            return
        if entry.name in path:
            cycle = " -> ".join((*path[path.index(entry.name) :], entry.name))
            raise CxyError(f"configured files cannot read each other in a cycle: {cycle}")
        if entry.after is not None:
            visit(entries[entry.after], (*path, entry.name))
        ordered.append(entry)

    for entry in entries.values():
        visit(entry, ())
    for index, conditional in enumerate(manifest.when):
        if not conditional.values:
            continue
        where = f"{conditional.where}.configure.values"
        if conditions.needs_generator_expression(conditional.condition):
            raise CxyError(
                f"{where}: values cannot depend on the build type, since files are configured "
                "before the build type is known"
            )
        for other in manifest.when[:index]:
            for key, text in conditional.values.items():
                if other.values.get(key, text) != text and conditions.can_both_hold(
                    other.condition, conditional.condition
                ):
                    raise CxyError(
                        f"{where}.{toml_key(key)} and {other.where}.configure.values."
                        f"{toml_key(key)} differ, and both can apply at once"
                    )
    return values, tuple(ordered)


def _configure_values(table: Mapping[str, Any], where: str) -> dict[str, str]:
    """Read values for configured files, as CMake will see them."""
    values = {}
    for name, value in table.items():
        if not _CONFIGURE_NAME.fullmatch(name):
            raise CxyError(
                f"invalid name {where}.{toml_key(name)}: use letters, digits and _ / . + -"
            )
        if isinstance(value, bool):
            values[name] = "1" if value else "0"
        elif isinstance(value, int):
            values[name] = str(value)
        elif isinstance(value, str) and "\n" not in value and "\r" not in value:
            values[name] = value
        else:
            raise CxyError(
                f"{where}.{toml_key(name)} must be a string on one line, an integer, or true "
                "or false"
            )
    return values


def _check_conditional_dependencies(manifest: Manifest) -> None:
    """A dependency is either always needed, or only when one condition holds."""
    always = {
        **{d.name: "dependencies" for d in manifest.dependencies},
        **{d.name: "dev-dependencies" for d in manifest.dev_dependencies},
        **{name: "dependency-overrides" for name in manifest.overrides},
    }
    seen: dict[str, Conditional] = {}
    for conditional in manifest.when:
        sections = (
            ("dependencies", conditional.dependencies),
            ("dev-dependencies", conditional.dev_dependencies),
        )
        for section, dependencies in sections:
            where = f"{conditional.where}.{section}"
            if dependencies and conditions.needs_generator_expression(conditional.condition):
                raise CxyError(
                    f"[{where}]: dependencies cannot depend on the build type, since CMake "
                    "finds packages before choosing it"
                )
            for dependency in dependencies:
                name = dependency.name
                if name in always:
                    raise CxyError(
                        f"{where}.{name}: {name} is also in [{always[name]}]; a dependency is "
                        "needed either always or only when a condition holds"
                    )
                if section == "dev-dependencies" and name in TEST_FRAMEWORKS:
                    raise CxyError(
                        f"{where}.{name}: a test framework must be in [dev-dependencies], "
                        "since every platform runs the tests"
                    )
                other = seen.get(name)
                if other is not None and conditions.can_both_hold(
                    other.condition, conditional.condition
                ):
                    raise CxyError(
                        f"{where}.{name}: {name} is also in [{other.where}], and both can apply "
                        "at once; give it one condition, or conditions that exclude each other"
                    )
                seen[name] = conditional


def _conditional_components(
    table: Mapping[str, Any],
    where: str,
    components: Sequence[Component],
    section: str,
    package: str,
    layout: Layout,
    shared: dict[str, bool],
    sources: dict[str, tuple[str, ...]],
) -> tuple[Settings, dict[str, Settings]]:
    """Read the [when.X.lib] or [when.X.bin] table of a [when] table, adding to ``shared``
    and ``sources`` what it says about components."""
    keys = LIBRARY_KEYS if section == "lib" else PROGRAM_KEYS
    extra = {"shared", "extra-sources"} if section == "lib" else {"extra-sources"}

    def read(value: Mapping[str, Any], at: str, component: str) -> Settings:
        settings = _settings(value, at, keys | extra, known=True)
        if "shared" in value:
            shared[component] = _boolean(value["shared"], f"{at}.shared")
        if "extra-sources" in value:
            directories = _strings(value["extra-sources"], f"{at}.extra-sources")
            sources[component] = tuple(
                _directory(d, f"{at}.extra-sources", layout) for d in directories
            )
        return settings

    named = {key: value for key, value in table.items() if isinstance(value, dict)}
    if not named:
        if table and components:
            raise CxyError(
                f"[{where}] is for the {section} that [layout] describes, but there are "
                f"[{section}.NAME] tables; use [{where}.NAME]"
            )
        return read(table, where, f"{section}.{package}"), {}
    if len(named) != len(table):
        raise CxyError(
            f"[{where}] holds either settings or named components such as "
            f"[{where}.{next(iter(named))}], not both"
        )
    names = {component.name for component in components}
    result = {}
    for name, value in named.items():
        if name not in names:
            raise CxyError(f"[{where}.{name}]: there is no [{section}.{name}]")
        result[name] = read(value, f"{where}.{name}", f"{section}.{name}")
    return Settings(), result


def _named(table: Mapping[str, Any], where: str) -> dict[str, dict[str, Any]] | None:
    """Return the named components in a table, or None if it holds settings."""
    named = {key: value for key, value in table.items() if isinstance(value, dict)}
    if not named:
        return None
    if len(named) != len(table):
        example = next(iter(named))
        raise CxyError(
            f"[{where}] holds either settings or named components such as "
            f"[{where}.{example}], not both"
        )
    for name in named:
        if not _PACKAGE_NAME.fullmatch(name) or name in RESERVED_NAMES:
            raise CxyError(
                f"invalid name {where}.{name}: use lowercase letters, digits, '-' and '_', "
                "starting with a letter"
            )
    return named


def _libraries(
    table: Mapping[str, Any], layout: Layout
) -> tuple[LibrarySettings, tuple[Component, ...]]:
    named = _named(table, "lib")
    if named is None:
        settings = _settings(table, "lib", LIBRARY_KEYS)
        _known(table, LIBRARY_KEYS | {"shared"}, "[lib]")
        shared = _boolean(table.get("shared", False), "lib.shared")
        return LibrarySettings(**vars(settings), shared=shared), ()
    libraries = []
    for name, value in named.items():
        where = f"lib.{name}"
        settings = _settings(value, where, LIBRARY_KEYS)
        _known(value, LIBRARY_KEYS | {"sources", "include", "uses", "shared"}, f"[{where}]")
        if "sources" not in value:
            raise CxyError(f"{where}.sources is required: the directory with the library's files")
        directory = _directory(value["sources"], f"{where}.sources", layout)
        include = directory
        if "include" in value:
            include = _directory(value["include"], f"{where}.include", layout)
        libraries.append(
            Component(
                name,
                Kind.LIBRARY,
                directory,
                include=include,
                uses=_strings(value.get("uses", []), f"{where}.uses"),
                settings=settings,
                shared=_boolean(value.get("shared", False), f"{where}.shared"),
            )
        )
    return LibrarySettings(), tuple(libraries)


def _programs(
    table: Mapping[str, Any], layout: Layout, libraries: Sequence[Component | str]
) -> tuple[Settings, tuple[Component, ...]]:
    named = _named(table, "bin")
    if named is None:
        return _settings(table, "bin", PROGRAM_KEYS, known=True), ()
    names = tuple(lib if isinstance(lib, str) else lib.name for lib in libraries)
    programs = []
    for name, value in named.items():
        where = f"bin.{name}"
        _known(value, PROGRAM_KEYS | {"sources", "main", "include", "uses"}, f"[{where}]")
        directory = None
        if "sources" in value:
            directory = _directory(value["sources"], f"{where}.sources", layout)
        include = None
        if "include" in value:
            include = _directory(value["include"], f"{where}.include", layout)
        if "main" in value:
            main = _inside(value["main"], f"{where}.main")
            if PurePosixPath(main).suffix not in SOURCE_SUFFIXES:
                raise CxyError(f"{where}.main must be a C++ source file")
        elif directory is not None:
            main = PurePosixPath(directory, "main").as_posix()
        else:
            raise CxyError(
                f"{where} needs main, the file with main(), or sources, a directory with main.cpp"
            )
        uses = _strings(value["uses"], f"{where}.uses") if "uses" in value else names
        programs.append(
            Component(
                name,
                Kind.PROGRAM,
                directory,
                include=include,
                main=main,
                uses=uses,
                settings=_settings(value, where, PROGRAM_KEYS),
            )
        )
    return Settings(), tuple(programs)


def _directory(value: Any, where: str, layout: Layout) -> str:
    directory = _inside(value, where)
    build = PurePosixPath(layout.build)
    if PurePosixPath(directory).is_relative_to(build):
        raise CxyError(f"{where} cannot be inside layout.build")
    if directory != "." and build.is_relative_to(directory):
        raise CxyError(f"layout.build cannot be inside {where}")
    return directory


def _check_components(components: Sequence[Component]) -> None:
    libraries = {c.name: c for c in components if c.kind is Kind.LIBRARY}
    for component in components:
        for used in component.uses:
            if used not in libraries:
                raise CxyError(f"{component.where}.uses: there is no library called {used!r}")
            if used == component.name and component.kind is Kind.LIBRARY:
                raise CxyError(f"{component.where}.uses: a library cannot use itself")

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in path:
            cycle = " -> ".join((*path[path.index(name) :], name))
            raise CxyError(f"libraries cannot use each other in a cycle: {cycle}")
        for used in libraries[name].uses:
            visit(used, (*path, name))

    for name in libraries:
        visit(name, ())

    seen: dict[str, str] = {}
    for component in components:
        targets = [component.target]
        if component.kind is Kind.PROGRAM:
            targets.append(component.objects)
        for target in targets:
            if target in seen:
                raise CxyError(
                    f"{seen[target]} and {component.where} would both make the target {target}"
                )
            seen[target] = component.where
    for kind in Kind:
        directories: dict[str, str] = {}
        for component in components:
            if component.kind is kind and component.directory is not None:
                if component.directory in directories:
                    raise CxyError(
                        f"{directories[component.directory]} and {component.where} have the same "
                        "sources directory"
                    )
                directories[component.directory] = component.where


def _layout(table: Mapping[str, Any]) -> Layout:
    directories = {f.name for f in fields(Layout)} - {"test_patterns"}
    _known(table, directories | {"test-patterns"}, "[layout]")
    values: dict[str, str] = {}
    for key in directories & table.keys():
        values[key] = _inside(table[key], f"layout.{key}")
    if values.get("build") == ".":
        raise CxyError("layout.build cannot be the project directory")
    patterns = Layout.test_patterns
    if "test-patterns" in table:
        patterns = _strings(table["test-patterns"], "layout.test-patterns")
    layout = Layout(**values, test_patterns=patterns)
    build = PurePosixPath(layout.build)
    for key in ("lib", "src", "include", "tests"):
        if PurePosixPath(getattr(layout, key)).is_relative_to(build):
            raise CxyError(f"layout.{key} cannot be inside layout.build")
        # Only the project directory itself may contain the build directory.
        parent = getattr(layout, key)
        if parent != "." and build.is_relative_to(parent):
            raise CxyError(f"layout.build cannot be inside layout.{key}")
    return layout


def _inside(value: Any, where: str) -> str:
    """Return a path inside the project, relative to its root."""
    text = _string(value, where)
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts or "\\" in text or ":" in text:
        raise CxyError(f"{where} must be a relative path inside the project")
    return path.as_posix()


def _test_working_directory(table: Mapping[str, Any]) -> str | None:
    if "working-directory" not in table:
        return None
    return _inside(table["working-directory"], "test.working-directory")


def _test_framework(table: Mapping[str, Any]) -> str | None:
    _known(table, {"framework", "separate", "working-directory"}, "[test]")
    framework = table.get("framework")
    if framework is not None and framework not in TEST_FRAMEWORKS:
        raise CxyError(f"test.framework must be one of {', '.join(TEST_FRAMEWORKS)}")
    return framework


def _tools(table: Mapping[str, Any]) -> dict[str, str]:
    _known(table, set(TOOLS), "[tools]")
    for name, value in table.items():
        if not _TOOL_VERSION.fullmatch(_string(value, f"tools.{name}")):
            raise CxyError(f"tools.{name} must be an exact version, such as 18.1.8")
    return dict(table)


def _conan_name(name: str) -> str:
    if not _CONAN_NAME.fullmatch(name):
        raise CxyError(f"invalid Conan package name {name!r}")
    return name


def _known(table: Mapping[str, Any], allowed: AbstractSet[str], where: str) -> None:
    if unknown := sorted(table.keys() - allowed):
        raise CxyError(f"unknown key {unknown[0]!r} in {where}")


def _table(data: Mapping[str, Any], key: str, where: str = "") -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise CxyError(f"{where + '.' if where else ''}{key} must be a table")
    return value


def _string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise CxyError(f"{where} must be a non-empty string")
    return value


def _boolean(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise CxyError(f"{where} must be true or false")
    return value


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise CxyError(f"{where} must be a list of strings")
    return tuple(_string(item, where) for item in value)

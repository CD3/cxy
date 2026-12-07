"""Drive Conan, CMake and Ninja, running each only when needed."""

import json
import os
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from cxy.core import (
    closure,
    cmake,
    conan,
    configuring,
    formatting,
    imported,
    index,
    test_package,
    testing,
    tools,
)
from cxy.core import lock as locks
from cxy.core import manifest as manifests
from cxy.core import options as package_options
from cxy.core.conan import CMakeInfo
from cxy.core.errors import CxyError
from cxy.core.lock import Lock
from cxy.core.manifest import Manifest
from cxy.core.project import Project, Sources
from cxy.core.stamp import Stamp, digest, write_if_changed
from cxy.core.testing import TestProgram

NO_TESTS_RUN = 2
CACHE_MARKER = "CACHEDIR.TAG"
_CACHE_TEXT = "Signature: 8a477f597d28d172789f06886806bc55\n# Created by cxy.\n"


@dataclass(frozen=True)
class BuildOptions:
    release: bool = False
    profile: str = "default"
    jobs: int | None = None
    refresh: bool = False
    locked: bool = False
    verbose: bool = False
    defines: tuple[str, ...] = ()
    """Definitions for this build only, added to those in [build]."""

    @property
    def build_type(self) -> str:
        return "Release" if self.release else "Debug"


def build(project: Project, options: BuildOptions) -> None:
    _build(project, options, ["all"])


def default_prefix() -> Path:
    """Where programs are installed by default, as uv and pipx install theirs: ~/.local."""
    return Path.home() / ".local"


def install(project: Project, options: BuildOptions, prefix: Path) -> None:
    """Build the programs and install them, with the shared libraries they need, to a prefix."""
    programs = [found.component.target for found in project.sources().programs]
    if not programs:
        raise CxyError("nothing to install: the project has no programs")
    directory = _build(project, options, programs)
    tools.status("Installing", f"{', '.join(programs)} to {prefix}")
    output = tools.run(
        "cmake",
        *("--install", str(directory), "--prefix", str(prefix)),
        *("--component", cmake.INSTALL_COMPONENT),
        cwd=project.root,
        capture=not options.verbose,
    )
    for line in output.splitlines():
        for prefix_text, verb in (
            ("-- Installing: ", "Installed"),
            ("-- Up-to-date: ", "Unchanged"),
        ):
            if line.startswith(prefix_text):
                tools.status(verb, line.removeprefix(prefix_text))
    _warn_about_shared_packages(directory)
    bin_dir = (prefix / "bin").resolve()
    on_path = any(
        Path(entry).resolve() == bin_dir
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry
    )
    if not on_path:
        tools.status("Note", f"{bin_dir} is not on PATH, so run the programs from there")


def _warn_about_shared_packages(directory: Path) -> None:
    """The shared libraries of Conan packages are not installed with the programs."""
    try:
        nodes = json.loads((directory / "conan" / "graph.json").read_text(encoding="utf-8"))
        nodes = nodes["graph"]["nodes"].values()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    shared = sorted(
        node["name"]
        for node in nodes
        if node.get("context") == "host"
        and node.get("package_type") == "shared-library"
        and not node.get("test")
    )
    if shared:
        tools.status(
            "Warning",
            f"the programs need shared libraries from {', '.join(shared)}, which were not "
            "installed; build those packages static, the default, with shared = false",
        )


def run(
    project: Project, options: BuildOptions, arguments: Sequence[str], name: str | None = None
) -> int:
    programs = [found.component.name for found in project.sources().programs]
    if not programs:
        if project.manifest.programs:
            raise CxyError("nothing to run: no program has its main file")
        raise CxyError(f"nothing to run: no main.cpp in {project.manifest.layout.src}/")
    if name is None:
        if len(programs) > 1:
            raise CxyError(f"choose a program with --bin: {', '.join(programs)}")
        name = programs[0]
    elif name not in programs:
        raise CxyError(f"no program called {name!r}; available: {', '.join(programs)}")
    target = name
    directory = _build(project, options, [target])
    _find_shared_libraries(directory)
    return tools.execute(_program(directory, target), arguments)


def test(
    project: Project,
    options: BuildOptions,
    arguments: Sequence[str],
    names: Sequence[str] = (),
    isolated: bool = False,
    name_filter: str | None = None,
    ctest: bool = False,
) -> int:
    sources = project.sources()
    programs = testing.plan(project, sources)
    if not programs:
        raise CxyError("no tests found")
    setting = project.manifest.test_working_directory
    if setting is not None and not (project.root / setting).is_dir():
        raise CxyError(f"test.working-directory {setting} is not a directory")
    everything = programs
    programs = _select(project, programs, names)
    used = {program.framework.package for program in programs}
    if arguments and len(used) > 1 and not ctest:
        raise CxyError(
            f"these tests use {' and '.join(sorted(used))}, which take different arguments; "
            "use --filter, or --test to choose tests that use one of them"
        )
    needed = None
    if isolated:
        if ctest:
            raise CxyError("--isolated and --ctest cannot be combined")
        if not names:
            raise CxyError("--isolated needs --test to choose the tests to build")
        if not all(program.is_unit for program in programs):
            directory = project.manifest.layout.tests
            raise CxyError(
                f"--isolated needs a test that is its own program, and those in {directory}/ "
                "share one; set separate = true in the [test] section of cxy.toml, or move the "
                "test beside its source"
            )
        needed = {
            program.sources[0]: sorted(
                {file for s in program.sources for file in closure.needed(project, sources, s)}
            )
            for program in everything
            if program.is_unit
        }
    targets = [(p, p.isolated_target if isolated else p.target) for p in programs]
    directory = _build(project, options, [target for _, target in targets], needed)
    _find_shared_libraries(directory)

    if ctest:
        chosen = [program.target for program in programs] if names else []
        return _run_ctest(directory, options, chosen, name_filter, arguments)

    # The same as under CTest, wherever cxy was called from.
    cwd = directory if setting is None else project.root / setting
    failed: list[tuple[str, int]] = []
    matched = False
    for program, target in targets:
        framework = program.framework
        executable = _program(directory, target)
        tools.status("Running", target)
        chosen = framework.filter_arguments(name_filter) if name_filter else []
        chosen += arguments
        code = tools.execute(executable, chosen, cwd)
        if framework.ran_nothing(executable, chosen, code, cwd):
            # A filter need not match something in every program.
            continue
        matched = True
        if code:
            failed.append((target, code))
    if not matched:
        tools.status("Failed", "no tests matched")
        return NO_TESTS_RUN
    if failed:
        tools.status("Failed", ", ".join(target for target, _ in failed))
    return failed[0][1] if failed else 0


def _run_ctest(
    directory: Path,
    options: BuildOptions,
    targets: Sequence[str],
    name_filter: str | None,
    arguments: Sequence[str],
) -> int:
    command = ["--no-tests=error", "--verbose" if options.verbose else "--output-on-failure"]
    if options.jobs is not None:
        command += ["--parallel", str(options.jobs)]
    if targets or name_filter:
        command += ["--tests-regex", ctest_pattern(targets, name_filter)]
    # Prefer the one that belongs to the CMake that configured the project.
    cmake_path = Path(tools.find("cmake"))
    program = cmake_path.with_name(f"ctest{cmake_path.suffix}")
    if not program.is_file():
        program = Path(tools.find("ctest"))
    tools.status("Running", "ctest")
    return tools.execute(program, [*command, *arguments], directory)


def ctest_pattern(targets: Sequence[str], name_filter: str | None) -> str:
    """Return a regular expression for tests, which are named "<target>:<name>"."""

    def escape(text: str) -> str:
        return re.sub(r"([.^$*+?()\[\]|\\])", r"\\\1", text)

    # Without a target, any: but only look for the text after the prefix.
    prefix = f"({'|'.join(map(escape, targets))})" if targets else "[^:]*"
    return f"^{prefix}:" + (f".*{escape(name_filter)}" if name_filter else "")


def _select(
    project: Project, programs: list[TestProgram], names: Sequence[str]
) -> list[TestProgram]:
    if not names:
        return programs
    selected: list[TestProgram] = []
    together = (project.manifest.layout.tests, f"{project.manifest.name}_tests")
    for name in names:
        path = Path(os.path.abspath(name))
        matches = [
            program
            for program in programs
            if name == program.target
            or (
                program.is_unit
                and (
                    name in closure.test_names(project, program.sources[0])
                    or path == project.root / program.sources[0]
                )
            )
            or (program.in_tests and name in together)
        ]
        if not matches:
            available = ", ".join(p.sources[0] if p.is_unit else p.target for p in programs)
            raise CxyError(f"no test called {name!r}; available: {available}")
        selected += [program for program in matches if program not in selected]
    return selected


def export(project: Project, options: BuildOptions, force: bool = False) -> None:
    """Write Conan and CMake files to the project root for use without cxy."""
    sources = project.sources()
    directory = _prepare(project, options, sources)
    graph = _export_names(project, _install(_for_host(project, options), options, directory))
    files = {
        project.root / "conanfile.py": conan.conanfile(
            project.manifest,
            standalone=True,
            shared=cmake.shared_default(sources, project.manifest),
            sources=sources,
            licenses=license_files(project),
        ),
        project.root / "CMakeLists.txt": cmake.cmakelists(
            project.manifest, sources, graph, programs=testing.plan(project, sources)
        ),
    }
    if (lock := Lock.load(project.root / locks.FILENAME)) is not None:
        files[project.root / "conan.lock"] = lock.conan_text()
    record = project.build_dir / "exported.json"
    exported = _read_exported(record)
    conflicts = []
    for path, text in files.items():
        formatted = _format_export(project, path, text)
        files[path] = formatted
        if path.exists():
            current = path.read_text(encoding="utf-8", errors="replace")
            # Unformatted files are ours too, from before the formatter was available.
            ours = digest(path) == exported.get(_key(project, path))
            if not ours and current not in (text, formatted):
                conflicts.append(_key(project, path))
    if conflicts and not force:
        raise CxyError(
            f"{' and '.join(conflicts)} would be replaced, but cxy did not write what is there "
            "now; use --force to replace"
        )
    for path, text in files.items():
        if write_if_changed(path, text):
            tools.status("Wrote", _key(project, path))
        else:
            tools.status("Unchanged", _key(project, path))
    # Files that have not been edited since may be replaced without asking.
    write_if_changed(record, json.dumps({_key(project, p): digest(p) for p in files}, indent=4))


def _key(project: Project, path: Path) -> str:
    return path.relative_to(project.root).as_posix()


def _generated_test_package(project: Project, sources: Sources) -> dict[str, str]:
    """The files of the test_package that cxy writes, by path relative to its folder."""
    files = test_package.files(
        project.manifest,
        sources,
        test_package.headers(project.root, project.manifest, sources),
    )
    prefix = f"{test_package.FOLDER}/"
    return {key.removeprefix(prefix): text for key, text in files.items()}


def _test_folder(project: Project, sources: Sources | None = None) -> Path | None:
    """The test_package that tests the package: the project's own, in its root, or else one
    that cxy writes in the build directory. None if there is none: a package of programs
    alone has no test that cxy can write."""
    own = project.root / test_package.FOLDER
    if (own / "conanfile.py").is_file():
        return own
    files = _generated_test_package(project, sources or project.sources())
    if not files:
        return None
    create_build_dir(project)
    folder = project.build_dir / test_package.FOLDER
    for key, text in files.items():
        write_if_changed(folder / key, text)
    return folder


def _reference(project: Project, user: str | None, channel: str | None) -> str:
    manifest = project.manifest
    reference = f"{manifest.name}/{manifest.version}"
    if user is not None:
        reference += f"@{user}" + (f"/{channel}" if channel is not None else "")
    elif channel is not None:
        raise CxyError("--channel needs --user too")
    return reference


def license_files(project: Project) -> list[str]:
    """The patterns of the files that a package carries as its licenses: those that
    package.license-files gives, or the root's LICENSE and COPYING files."""
    given = project.manifest.metadata.license_files
    if given is not None:
        return list(given)
    return sorted(
        path.name
        for path in project.root.iterdir()
        if path.is_file() and path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING"))
    )


def package(
    project: Project,
    options: BuildOptions,
    *,
    force: bool = False,
    create: bool = True,
    test: bool = True,
    user: str | None = None,
    channel: str | None = None,
) -> None:
    """Export the project, whose recipe packages it, and have Conan make the package in its
    cache, from which other projects can require it, and test it with the test_package."""
    manifest = project.manifest
    reference = _reference(project, user, channel)
    export(project, options, force=force)
    if not create:
        return
    folder = _test_folder(project) if test else None
    arguments = [
        "create",
        str(project.root),
        *_conan_arguments(project, options),
        *([f"--user={user}"] if user is not None else []),
        *([f"--channel={channel}"] if channel is not None else []),
        "--build=missing",
        # The tests ran with cxy test; a package needs only what it installs.
        "--conf:host=tools.build:skip_test=True",
        "--conf:host=tools.cmake.cmaketoolchain:generator=Ninja",
        # An empty one tests nothing.
        f"--test-folder={folder or ''}",
    ]
    lock = project.root / "conan.lock"
    if lock.is_file():
        # The package itself isn't in the lockfile.
        arguments += [f"--lockfile={lock}", "--lockfile-partial"]
    tools.status("Packaging", f"{reference} ({options.build_type})")
    tools.run("conan", *arguments, cwd=project.root, capture=not options.verbose)
    tools.status("Packaged", f"{reference}; other projects can now require {manifest.name}")


def test_packaged(
    project: Project,
    options: BuildOptions,
    *,
    user: str | None = None,
    channel: str | None = None,
) -> None:
    """Test the package in Conan's cache, which cxy package made, with the test_package,
    without making the package again."""
    reference = _reference(project, user, channel)
    folder = _test_folder(project)
    if folder is None:
        raise CxyError(
            f"nothing to test: a package of programs alone has no test that cxy can write; "
            f"write one in {test_package.FOLDER}/"
        )
    arguments = [
        "test",
        str(folder),
        reference,
        *_conan_arguments(project, options),
        "--conf:host=tools.cmake.cmaketoolchain:generator=Ninja",
    ]
    lock = project.root / "conan.lock"
    if lock.is_file():
        arguments += [f"--lockfile={lock}", "--lockfile-partial"]
    tools.status("Testing", f"{reference} ({options.build_type})")
    try:
        tools.run("conan", *arguments, cwd=project.root, capture=not options.verbose)
    except CxyError as error:
        raise CxyError(
            f"{error}; if {reference} is not in Conan's cache for this build, make it with "
            f"cxy package{' --debug' if not options.release else ''}"
        ) from error
    tools.status("Tested", reference)


def recipe(
    project: Project,
    options: BuildOptions,
    root: Path,
    *,
    folder: str = "all",
    url: str = conan.CONAN_CENTER_INDEX,
    source: str | None = None,
    sha256: str | None = None,
    upstream_cmake: bool = False,
    force: bool = False,
    create: bool = False,
) -> None:
    """Add the project's version to an index of recipes laid out as conan-center-index is,
    under ``root``, with a recipe that downloads the version's sources."""
    manifest = project.manifest
    metadata = manifest.metadata
    version = manifest.version
    if missing := [key for key in ("description", "license") if getattr(metadata, key) is None]:
        raise CxyError(f"a recipe for an index needs package.{' and package.'.join(missing)}")
    source = source.replace("{version}", version) if source else metadata.source_url(version)
    if source is None:
        raise CxyError(
            "cxy does not know where the sources of a release are: set package.source to the "
            'URL of its archive, as in "https://example.com/demo-{version}.tar.gz", set '
            "package.repository to its GitHub repository, whose tags are v{version}, or use "
            "--source"
        )
    licenses = license_files(project)
    if not licenses:
        raise CxyError(
            "a recipe for an index needs a license file: add a LICENSE file, or set "
            "package.license-files"
        )
    sources = project.sources()
    directory = _prepare(project, options, sources)
    graph = _export_names(project, _install(_for_host(project, options), options, directory))

    base = root / "recipes" / manifest.name
    target = base / folder
    # What the versions in the folder share, and what is this version's own.
    shared = {
        target / "conanfile.py": conan.conanfile(
            manifest,
            standalone=True,
            shared=cmake.shared_default(sources, manifest),
            sources=sources,
            licenses=licenses,
            index=conan.Index(url, upstream_cmake),
        )
    }
    tests = _own_test_package(project) or _generated_test_package(project, sources)
    shared |= {target / test_package.FOLDER / key: text for key, text in tests.items()}
    own = {}
    if not upstream_cmake:
        # The CMakeLists.txt names the sources, which differ between versions.
        own[target / "cmake" / version / "CMakeLists.txt"] = cmake.cmakelists(
            manifest, sources, graph
        )
    for path, text in (*shared.items(), *own.items()):
        key = f"recipe/{path.relative_to(base).as_posix()}"
        if path in shared:
            shared[path] = _format_export(project, path, text, key)
        else:
            own[path] = _format_export(project, path, text, key)

    config = base / "config.yml"
    config_text = config.read_text(encoding="utf-8") if config.is_file() else None
    others = [v for v in index.folder_versions(config_text, folder) if v != version]
    changed = [
        path.relative_to(root).as_posix()
        for path, text in shared.items()
        if path.is_file() and path.read_text(encoding="utf-8", errors="replace") != text
    ]
    if changed and others and not force:
        raise CxyError(
            f"{' and '.join(changed)} would change, but {', '.join(others)} "
            f"{'uses' if len(others) == 1 else 'use'} the recipe in {folder}/ too: use "
            f"--folder to give {version} a folder of its own, or --force to change it for "
            "them all"
        )
    if sha256 is None:
        tools.status("Downloading", source)
        sha256 = index.sha256(source)
    data = target / "conandata.yml"
    files = {
        config: index.config(config_text, version, folder),
        data: index.conandata(
            data.read_text(encoding="utf-8") if data.is_file() else None, version, source, sha256
        ),
        **shared,
        **own,
    }
    for path, text in files.items():
        verb = "Wrote" if write_if_changed(path, text) else "Unchanged"
        tools.status(verb, tools.relative(path))
    if upstream_cmake:
        tools.status(
            "Note",
            f"the recipe builds with the CMakeLists.txt in the source archive of {version}, "
            "which cxy export writes",
        )
    if create:
        tools.status("Packaging", f"{manifest.name}/{version} from {tools.relative(target)}")
        arguments = [
            "create",
            str(target),
            f"--version={version}",
            *_conan_arguments(project, options),
            "--build=missing",
        ]
        tools.run("conan", *arguments, cwd=project.root, capture=not options.verbose)
        tools.status("Packaged", f"{manifest.name}/{version}")
    else:
        tools.status(
            "Note",
            f"test it with: conan create {tools.relative(target)} --version {version}",
        )
    tools.status(
        "Note",
        f"use the index with: conan remote add NAME {tools.relative(root)} "
        "--type=local-recipes-index",
    )


def _own_test_package(project: Project) -> dict[str, str]:
    """The files of the project's own test_package, by path relative to its folder, without
    what building it leaves."""
    folder = project.root / test_package.FOLDER
    if not (folder / "conanfile.py").is_file():
        return {}
    files = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if not path.is_file() or relative.parts[0].startswith("build"):
            continue
        if relative.name == "CMakeUserPresets.json":
            continue
        files[relative.as_posix()] = path.read_text(encoding="utf-8")
    return files


def _export_names(project: Project, graph: Mapping[str, CMakeInfo]) -> dict[str, CMakeInfo]:
    """Add the CMake names of dependencies that this platform doesn't need, as cxy.lock
    recorded them where they were needed."""
    lock = Lock.load(project.root / locks.FILENAME)
    recorded = lock.cmake if lock is not None else {}
    names = dict(graph)
    manifest = project.manifest
    for conditional in manifest.when:
        for dependency in (*conditional.dependencies, *conditional.dev_dependencies):
            name = dependency.name
            if name in names or dependency.cmake_targets:
                continue
            if name in recorded:
                names[name] = CMakeInfo(recorded[name]["package"], recorded[name]["target"])
                continue
            where = f"{conditional.where}.dependencies.{name}"
            raise CxyError(
                f"cxy does not know the CMake names of {name}, which this platform doesn't "
                f"need: build once where it is needed, which records them in {locks.FILENAME}, "
                f'or set them in {where}, as cmake = {{ package = "...", targets = ["..."] }}'
            )
    return names


def _for_host(project: Project, options: BuildOptions) -> Project:
    """The project as built with a profile, with its conditions resolved."""
    if not project.manifest.when:
        return project
    directory = project.build_dir / options.build_type.lower()
    settings = host_settings(project, options, directory)
    return replace(project, manifest=project.manifest.resolve(settings))


def _read_exported(record: Path) -> dict[str, str]:
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def lock(
    project: Project,
    options: BuildOptions,
    *,
    check: bool = False,
    upgrade: bool = False,
    upgrade_packages: Sequence[str] = (),
    profiles: Sequence[str] = (),
) -> None:
    """Bring cxy.lock up to date without installing anything.

    With several ``profiles``, cxy.lock covers them all, so that one machine can lock what
    other platforms need.
    """
    create_build_dir(project)
    path = project.root / locks.FILENAME
    if check:
        if upgrade or upgrade_packages:
            raise CxyError("--check cannot be combined with upgrading")
        _require_current(project, Lock.load(path))
    changed = False
    for number, profile in enumerate(dict.fromkeys(profiles or [options.profile])):
        # After the first, the lock has the upgrades, and keeps what the others need.
        first = number == 0
        changed |= _lock_with(
            project,
            replace(options, profile=profile),
            check=check,
            upgrade=upgrade and first,
            upgrade_packages=upgrade_packages if first else (),
        )
    if check:
        tools.status("Checked", f"{locks.FILENAME} is up to date")
    elif not changed:
        tools.status("Unchanged", locks.FILENAME)


def _lock_with(
    project: Project,
    options: BuildOptions,
    *,
    check: bool,
    upgrade: bool,
    upgrade_packages: Sequence[str],
) -> bool:
    """Lock for one profile, returning whether cxy.lock changed."""
    ensure_profile(project, options)
    project = _for_host(project, options)
    conanfile = _write_conanfile(project)
    directory = project.build_dir / options.build_type.lower()
    current = Lock.load(project.root / locks.FILENAME)
    base = current
    update: list[str] = []
    if upgrade:
        base = None
        update = ["--update"]
    else:
        for name in upgrade_packages:
            if base is None:
                raise CxyError(f"there is no {locks.FILENAME} to upgrade")
            base = base.without_package(name)
            update.append(f"--update={name}")
    arguments, output = _lock_arguments(project, directory, base, locked=check)
    arguments += update
    # "lock create" accepts requirements that are not locked, whatever its arguments, so
    # checking relies on this alone.
    if check or _has_options(project):
        _inspect_graph(project, options, conanfile, arguments, locked=check)
    if check:
        return False
    tools.run(
        "conan",
        *("lock", "create", str(conanfile)),
        *_conan_arguments(project, options),
        *arguments,
        cwd=project.root,
        capture=True,
    )
    return _save_lock(project, current, output)


def _lock_arguments(
    project: Project, directory: Path, base: Lock | None, *, locked: bool
) -> tuple[list[str], Path]:
    """Return Conan's lockfile arguments, and where it will write the new lockfile."""
    output = directory / "lock" / "out.lock"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    arguments = [f"--lockfile-out={output}"]
    if base is None:
        return ["--lockfile=", *arguments], output
    source = directory / "lock" / "in.lock"
    arguments.append(f"--lockfile={source}")
    if not locked:
        arguments.append("--lockfile-partial")
        if not base.matches(project.manifest):
            # Drop what is no longer needed. Otherwise keep everything, since some of it may
            # be for other platforms.
            arguments.append("--lockfile-clean")
        base = base.without_overrides()
    write_if_changed(source, base.conan_text())
    return arguments, output


def _save_lock(
    project: Project,
    before: Lock | None,
    output: Path,
    graph: Mapping[str, CMakeInfo] | None = None,
) -> bool:
    """Update cxy.lock from a lockfile written by Conan, and with the CMake names of
    conditional dependencies in an installed ``graph``."""
    try:
        conan_lock = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CxyError(f"cannot read the lockfile that Conan wrote: {error}") from error
    conditional = locks.conditional_names(project.manifest)
    names = {k: v for k, v in (before.cmake if before else {}).items() if k in conditional}
    for name, info in (graph or {}).items():
        if name in conditional:
            names[name] = {"package": info.package, "target": info.target}
    after = Lock(locks.inputs(project.manifest), conan_lock, names)
    if not after.save(project.root / locks.FILENAME):
        return False
    if before is not None and before.conan == after.conan and before.inputs == after.inputs:
        return True
    tools.status("Locked", f"{tools.count(len(after.packages()), 'package')}")
    if before is not None:
        for change in locks.changes(before, after):
            tools.status("", change)
    return True


def _require_current(project: Project, lock: Lock | None) -> None:
    if lock is None:
        raise CxyError(f"there is no {locks.FILENAME}; run 'cxy lock'")
    if not lock.matches(project.manifest):
        raise CxyError(f"{locks.FILENAME} does not match cxy.toml; run 'cxy lock'")


def _run_locked(
    project: Project, locked: bool, command: Sequence[str], arguments: Sequence[str]
) -> str:
    try:
        return tools.run("conan", *command, *arguments, cwd=project.root, capture=True)
    except CxyError as error:
        if not locked:
            raise
        raise CxyError(
            f"{error}; if a requirement is not in {locks.FILENAME}, run 'cxy lock' with this "
            "platform and profile"
        ) from error


def _has_options(project: Project) -> bool:
    manifest = project.manifest
    return any(d.options for d in (*manifest.dependencies, *manifest.dev_dependencies))


def _inspect_graph(
    project: Project,
    options: BuildOptions,
    conanfile: Path,
    arguments: Sequence[str],
    *,
    locked: bool,
) -> None:
    """Resolve dependencies without installing them, and check the options given to them."""
    graph = _run_locked(
        project,
        locked,
        ["graph", "info", str(conanfile), *_conan_arguments(project, options)],
        # Nothing is built, but this avoids warnings about binaries that do not exist yet.
        [*arguments, "--build=missing", "--format=json"],
    )
    package_options.check(project.manifest, graph, project.root)


def _write_conanfile(project: Project) -> Path:
    path = project.build_dir / "conanfile.py"
    write_if_changed(path, conan.conanfile(project.manifest))
    return path


def _conan_arguments(
    project: Project, options: BuildOptions, cppstd: str | None = None
) -> list[str]:
    if cppstd is None:
        cppstd = _cppstd(project, options)
    return [
        f"--profile:all={options.profile}",
        f"--settings:host=build_type={options.build_type}",
        f"--settings:host=compiler.cppstd={cppstd}",
        "-vverbose" if options.verbose else "-vwarning",
    ]


def _format_export(project: Project, path: Path, text: str, key: str | None = None) -> str:
    """Format a file to be written, which the formatter sees as ``key``, relative to the build
    directory's drafts, if it is not in the project."""
    draft = project.build_dir / "export" / (key or _key(project, path))
    write_if_changed(draft, text)
    try:
        return formatting.format_text(text, draft, path, project.manifest.tools)
    except CxyError as error:
        tools.status("Note", f"{path.name} is not formatted: {error}")
        return text


def clean(project: Project) -> None:
    directory = project.build_dir
    if not directory.exists():
        return
    # layout.build is user input: never delete a directory that cxy did not create.
    if not (directory / CACHE_MARKER).is_file():
        raise CxyError(f"{directory} was not created by cxy, so it will not be deleted")
    shutil.rmtree(directory)
    tools.status("Removed", str(directory))


def _prepare(project: Project, options: BuildOptions, sources: Sources) -> Path:
    _warn_if_project_changed(project)
    # Report project errors before running tools.
    manifest = _with_defines(project.manifest, options)
    cmake.cmakelists(manifest, sources, {}, programs=testing.plan(project, sources))
    configuring.check(project.root, project.manifest, resolved=False)
    create_build_dir(project)
    return project.build_dir / options.build_type.lower()


def _warn_if_project_changed(project: Project) -> None:
    """Say when the CMake or Conan files a cxy.toml was imported from have changed."""
    record = imported.Record.load(project.root)
    changed = record.changed(project.root) if record is not None else []
    if changed:
        files = (
            changed[0] if len(changed) == 1 else f"{tools.count(len(changed))} ({changed[0]}, ...)"
        )
        verb = "has" if len(changed) == 1 else "have"
        tools.status(
            "Warning",
            f"{files} {verb} changed since {manifests.FILENAME} was imported; "
            "run cxy import --update",
        )


def _build(
    project: Project,
    options: BuildOptions,
    targets: Sequence[str],
    isolated: Mapping[str, Sequence[str]] | None = None,
) -> Path:
    directory = configure(project, options, isolated)
    tools.status("Building", f"{project.manifest.name} ({options.build_type})")
    arguments = ["--build", str(directory), "--target", *targets]
    if options.jobs is not None:
        arguments += ["--parallel", str(options.jobs)]
    if options.verbose:
        arguments.append("--verbose")
    tools.run("cmake", *arguments, cwd=project.root)
    return directory


def _find_shared_libraries(directory: Path) -> None:
    """Let the programs that cxy starts find the DLLs of shared dependencies, on Windows,
    which has no RPATH: put their folders on PATH, which the programs inherit."""
    if os.name != "nt":
        return
    try:
        output = (directory / "conan" / "graph.json").read_text(encoding="utf-8")
    except OSError:
        return
    folders = [f for f in conan.runtime_dirs(output) if Path(f).is_dir()]
    if folders:
        os.environ["PATH"] = os.pathsep.join([*folders, os.environ.get("PATH", "")])


def configure(
    project: Project,
    options: BuildOptions,
    isolated: Mapping[str, Sequence[str]] | None = None,
) -> Path:
    """Bring the CMake build directory up to date, and return it."""
    sources = project.sources()
    directory = _prepare(project, options, sources)
    built = _for_host(project, options)
    graph = _install(built, options, directory)
    manifest = built.manifest
    configuring.check(project.root, manifest, resolved=True)
    if project.manifest.when:
        # The sources in [when] tables that apply. Their settings are cached by now.
        sources = sources.for_host(host_settings(project, options, directory))
    root = Path(os.path.relpath(project.root, _generated(project, options))).as_posix()
    text = cmake.cmakelists(
        _with_defines(manifest, options),
        sources,
        graph,
        programs=testing.plan(project, sources),
        root=root,
        isolated=isolated,
    )
    _configure(project, options, directory, text)
    _share_database(project, directory)
    return directory


EDITOR_DATABASE = "compile_commands.json"


def _share_database(project: Project, directory: Path) -> None:
    """Copy the compile database to the build directory, where clangd looks for it.

    clangd searches the directories above each file, and a build directory in each, so
    ``build/compile_commands.json`` serves the whole project. One that cxy did not write, such
    as a CMake build's of an imported project, is left alone.
    """
    source = directory / EDITOR_DATABASE
    if not source.is_file():
        return
    target = project.root / project.manifest.layout.build / EDITOR_DATABASE
    record = project.build_dir / "editor.json"
    try:
        state = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    if target.is_file() and digest(target) != state.get("written"):
        current = digest(target)
        if current != state.get("left"):
            tools.status(
                "Note",
                f"{target.relative_to(project.root).as_posix()} was not written by cxy, so "
                "editors use it rather than cxy's; delete it to use cxy's",
            )
            write_if_changed(record, json.dumps({**state, "left": current}))
        return
    # The paths in it are absolute, so it works from anywhere.
    write_if_changed(target, source.read_text(encoding="utf-8"))
    write_if_changed(record, json.dumps({"written": digest(target)}))


def _cppstd(project: Project, options: BuildOptions) -> str:
    """The standard as Conan spells it for this build. MSVC has no GNU dialect, and Conan
    refuses gnu20 for it, so it gets the plain standard."""
    manifest = project.manifest
    if not manifest.extensions:
        return manifest.cppstd
    directory = project.build_dir / options.build_type.lower()
    return host_settings(project, options, directory)["compiler.cppstd"]


def _for_compiler(manifest: Manifest, compiler: str | None) -> str:
    return str(manifest.std) if compiler == "msvc" else manifest.cppstd


def host_settings(project: Project, options: BuildOptions, directory: Path) -> dict[str, str]:
    """Return the Conan host settings of a build, which [when] conditions test."""
    path = directory / "host.json"
    stamp = Stamp(
        directory / "host.stamp",
        options.profile,
        _conan_config(options.profile),
        options.build_type,
        project.manifest.cppstd,
        tools.identity("conan"),
    )
    if not options.refresh and stamp.is_current(path):
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = None
        if isinstance(settings, dict):
            return settings
    stamp.clear()
    ensure_profile(project, options)
    output = tools.run(
        "conan",
        # The plain standard, which every compiler accepts, until the compiler is known.
        "profile",
        "show",
        *_conan_arguments(project, options, str(project.manifest.std)),
        "--format=json",
        cwd=project.root,
        capture=True,
    )
    try:
        settings = json.loads(output)["host"]["settings"]
    except (ValueError, KeyError, TypeError) as error:
        raise CxyError("could not understand the profile that Conan showed") from error
    if not isinstance(settings, dict):
        raise CxyError("could not understand the profile that Conan showed")
    settings = {str(key): str(value) for key, value in settings.items()}
    settings["compiler.cppstd"] = _for_compiler(project.manifest, settings.get("compiler"))
    write_if_changed(path, json.dumps(settings, indent=4))
    stamp.save()
    return settings


def _with_defines(manifest: Manifest, options: BuildOptions) -> Manifest:
    if not options.defines:
        return manifest
    for define in options.defines:
        if not manifests.is_definition(define):
            raise CxyError(f"-D {define}: a definition must be NAME or NAME=value")
    defines = tuple(dict.fromkeys((*manifest.build.defines, *options.defines)))
    return replace(manifest, build=replace(manifest.build, defines=defines))


def create_build_dir(project: Project) -> None:
    directory = project.build_dir
    if directory.exists():
        return
    directory.mkdir(parents=True)
    (directory / CACHE_MARKER).write_text(_CACHE_TEXT, encoding="utf-8")


def _install(project: Project, options: BuildOptions, directory: Path) -> dict[str, CMakeInfo]:
    conanfile = _write_conanfile(project)
    lock_path = project.root / locks.FILENAME
    lock = Lock.load(lock_path)
    if options.locked:
        _require_current(project, lock)

    output = directory / "conan"
    graph_file = output / "graph.json"
    toolchain = output / "conan_toolchain.cmake"
    ensure_profile(project, options)

    def stamp() -> Stamp:
        return Stamp(
            directory / "conan.stamp",
            conan.conanfile(project.manifest),
            options.profile,
            _conan_config(options.profile),
            project.manifest.cppstd,
            tools.identity("conan"),
            lock_path.read_text(encoding="utf-8") if lock_path.exists() else None,
        )

    if lock is not None and not options.refresh and stamp().is_current(graph_file, toolchain):
        return conan.read_graph(graph_file.read_text(encoding="utf-8"))

    stamp().clear()
    tools.status("Resolving", "dependencies")
    arguments, new_lock = _lock_arguments(project, directory, lock, locked=options.locked)
    if _has_options(project):
        # Before installing, which may spend a long time building the wrong thing.
        _inspect_graph(project, options, conanfile, arguments, locked=options.locked)
    stdout = _run_locked(
        project,
        options.locked,
        ["install", str(conanfile), *_conan_arguments(project, options)],
        [
            *arguments,
            f"--output-folder={output}",
            "--build=missing",
            "--format=json",
            "--conf:host=tools.cmake.cmaketoolchain:generator=Ninja",
            "--conf:host=tools.cmake.cmaketoolchain:user_presets=",
        ],
    )
    graph = conan.read_graph(stdout)
    write_if_changed(graph_file, stdout)
    if not options.locked:
        _save_lock(project, lock, new_lock, graph)
    # Saving the lock changes the inputs.
    stamp().save()
    return graph


def _generated(project: Project, options: BuildOptions) -> Path:
    """Where the CMakeLists.txt of a managed build goes. Each build type has its own, since
    they can differ, as with conditions on the build type."""
    return project.build_dir / "source" / options.build_type.lower()


def _configure(project: Project, options: BuildOptions, directory: Path, text: str) -> None:
    generated = _generated(project, options)
    write_if_changed(generated / "CMakeLists.txt", text)

    toolchain = directory / "conan" / "conan_toolchain.cmake"
    # Dependency files can change while the toolchain stays the same, so the stamp covers
    # everything Conan generated.
    conan_files = sorted((directory / "conan").glob("*.cmake"))
    stamp = Stamp(
        directory / "cmake.stamp",
        text,
        [[p.name, p.read_text(encoding="utf-8")] for p in conan_files],
        tools.identity("cmake"),
        tools.identity("ninja"),
        [os.environ.get(name) for name in ("CC", "CXX", "CXXFLAGS", "LDFLAGS")],
    )
    if not options.refresh and stamp.is_current(directory / "build.ninja"):
        return
    stamp.clear()
    tools.status("Configuring", project.manifest.name)
    tools.run(
        "cmake",
        *(["--fresh"] if (directory / "CMakeCache.txt").exists() else []),
        "-S",
        str(generated),
        "-B",
        str(directory),
        "-G",
        "Ninja",
        f"-DCMAKE_MAKE_PROGRAM={Path(tools.find('ninja')).as_posix()}",
        f"-DCMAKE_TOOLCHAIN_FILE={toolchain.as_posix()}",
        f"-DCMAKE_BUILD_TYPE={options.build_type}",
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        "--log-level=" + ("VERBOSE" if options.verbose else "WARNING"),
        cwd=project.root,
        # CMake reports results on stdout; only its warnings and errors matter here.
        capture=not options.verbose,
    )
    stamp.save()


def _conan_home() -> Path:
    return Path(os.environ.get("CONAN_HOME") or Path.home() / ".conan2")


def ensure_profile(project: Project, options: BuildOptions) -> None:
    if options.profile != "default" or os.environ.get("CONAN_DEFAULT_PROFILE"):
        return
    home = _conan_home()
    if not (home / "profiles" / "default").exists():
        tools.status("Detecting", "compiler for the default Conan profile")
        tools.run("conan", "profile", "detect", "-vwarning", cwd=project.root)


def _conan_config(profile: str) -> list[list[str]]:
    """Read the configuration that affects an install, including any included profiles."""
    home = _conan_home()
    paths = [home / "global.conf", home / "settings.yml", home / "remotes.json", Path(profile)]
    paths += sorted((home / "profiles").rglob("*"))
    return [
        [str(path), path.read_text(encoding="utf-8", errors="replace")]
        for path in paths
        if path.is_file()
    ]


def _program(directory: Path, name: str) -> Path:
    return directory / "bin" / (f"{name}.exe" if sys.platform == "win32" else name)

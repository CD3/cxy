from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from cxy.core import pipeline, tools
from cxy.core.project import Project


@Parameter(name="*")
@dataclass(frozen=True)
class ResolveOptions:
    release: Annotated[bool, Parameter(name=["--release", "-r"], negative="")] = False
    """Build with optimizations."""

    profile: str = "default"
    """Conan profile for the host and build contexts."""

    verbose: Annotated[bool, Parameter(name=["--verbose", "-v"], negative="")] = False
    """Show full tool output."""

    def to_core(self) -> pipeline.BuildOptions:
        return pipeline.BuildOptions(**asdict(self))


@Parameter(name="*")
@dataclass(frozen=True)
class CommonOptions(ResolveOptions):
    refresh: Annotated[bool, Parameter(negative="")] = False
    """Rerun Conan and CMake even if nothing has changed."""

    locked: Annotated[bool, Parameter(negative="")] = False
    """Fail if cxy.lock is missing or out of date, instead of updating it."""


@Parameter(name="*")
@dataclass(frozen=True)
class Options(CommonOptions):
    jobs: Annotated[int | None, Parameter(name=["--jobs", "-j"])] = None
    """Number of parallel build jobs."""

    defines: Annotated[tuple[str, ...], Parameter(name=["--define", "-D"], negative="")] = ()
    """A preprocessor definition for this build, NAME or NAME=value, added to those in [build].
    May be repeated."""


def configure(*, options: CommonOptions | None = None) -> None:
    """Resolve dependencies and configure the build, without compiling.

    This writes build/compile_commands.json, which clangd and other editors' language servers
    read, so that they work before the first build.
    """
    project = Project.find()
    pipeline.configure(project, (options or CommonOptions()).to_core())
    tools.status("Configured", project.manifest.name)


def install(
    *,
    prefix: Path | None = None,
    debug: Annotated[bool, Parameter(negative="")] = False,
    profile: str = "default",
    jobs: Annotated[int | None, Parameter(name=["--jobs", "-j"])] = None,
    locked: Annotated[bool, Parameter(negative="")] = False,
    refresh: Annotated[bool, Parameter(negative="")] = False,
    verbose: Annotated[bool, Parameter(name=["--verbose", "-v"], negative="")] = False,
) -> None:
    """Build the programs with optimizations and install them.

    The programs go in PREFIX/bin, with the project's shared libraries that they use in
    PREFIX/lib, or beside them on Windows. CMake installs them, so an exported project can be
    installed the same way, with cmake --install.

    Parameters
    ----------
    prefix
        Where to install; by default ~/.local, so that programs go in ~/.local/bin.
    debug
        Install a Debug build instead.
    profile
        Conan profile for the host and build contexts.
    jobs
        Number of parallel build jobs.
    locked
        Fail if cxy.lock is missing or out of date, instead of updating it.
    refresh
        Rerun Conan and CMake even if nothing has changed.
    verbose
        Show full tool output.
    """
    options = pipeline.BuildOptions(
        release=not debug,
        profile=profile,
        jobs=jobs,
        locked=locked,
        refresh=refresh,
        verbose=verbose,
    )
    target = (prefix or pipeline.default_prefix()).expanduser().absolute()
    pipeline.install(Project.find(), options, target)


def build(*, options: Options | None = None) -> None:
    """Build the project, including its tests."""
    pipeline.build(Project.find(), (options or Options()).to_core())


def run(
    *args: str,
    program: Annotated[str | None, Parameter(name=["--bin", "-b"])] = None,
    options: Options | None = None,
) -> int:
    """Build and run the application.

    Parameters
    ----------
    args
        Arguments for the application. Put them after ``--``.
    program
        The program to run, if there is more than one.
    """
    return pipeline.run(Project.find(), (options or Options()).to_core(), args, program)


def test(
    *args: str,
    tests: Annotated[tuple[str, ...], Parameter(name=["--test", "-t"], negative="")] = (),
    name_filter: Annotated[str | None, Parameter(name=["--filter", "-f"])] = None,
    isolated: Annotated[bool, Parameter(negative="")] = False,
    ctest: Annotated[bool, Parameter(negative="")] = False,
    options: Options | None = None,
) -> int:
    """Build and run the tests.

    Parameters
    ----------
    args
        Arguments for the test programs, such as ``--help``. Put them after ``--``.
    tests
        Only build and run this test: a file, its name, or the name of the source it tests.
        May be repeated.
    name_filter
        Only run tests with this text in their names, whichever framework they use.
    isolated
        Compile only the sources that the chosen tests need, found by following their
        includes, so that code elsewhere may be broken.
    ctest
        Run each test case in its own process with CTest. Arguments after ``--`` go to CTest, and
        ``--jobs`` also sets how many tests run at once.
    """
    core = (options or Options()).to_core()
    return pipeline.test(
        Project.find(),
        core,
        args,
        names=tests,
        isolated=isolated,
        name_filter=name_filter,
        ctest=ctest,
    )

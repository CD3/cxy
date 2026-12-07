from typing import Annotated

from cyclopts import Parameter

from cxy.core import pipeline
from cxy.core.project import Project


def package(
    *,
    no_create: Annotated[bool, Parameter(negative="")] = False,
    no_test: Annotated[bool, Parameter(negative="")] = False,
    user: str | None = None,
    channel: str | None = None,
    debug: Annotated[bool, Parameter(negative="")] = False,
    profile: str = "default",
    force: Annotated[bool, Parameter(negative="")] = False,
    locked: Annotated[bool, Parameter(negative="")] = False,
    verbose: Annotated[bool, Parameter(name=["--verbose", "-v"], negative="")] = False,
) -> None:
    """Make a Conan package of the project, which other projects can require.

    This writes what cxy export does, whose conanfile.py also packages the project, and runs
    conan create on it, which builds the project from those files in Conan's cache. A
    package has the libraries, their headers and the programs, and tells those who require it
    what each library needs, as Conan components named after the libraries.

    Conan then tests the package with the project's test_package/, or else with one that cxy
    writes in the build directory: a program that finds the package with CMake, includes a
    header of each library and links them all. cxy test-package runs the test again.

    Parameters
    ----------
    no_create
        Only write the files, for conan create to use later.
    no_test
        Don't test the package.
    user
        Conan's user field of the package reference, as in name/version@user.
    channel
        Conan's channel field, as in name/version@user/channel.
    debug
        Package a Debug build instead of a Release one.
    profile
        Conan profile for the host and build contexts.
    force
        Replace conanfile.py and CMakeLists.txt even if they were edited.
    locked
        Fail if cxy.lock is missing or out of date, instead of updating it.
    verbose
        Show Conan's and CMake's output.
    """
    options = pipeline.BuildOptions(
        release=not debug, profile=profile, locked=locked, verbose=verbose
    )
    pipeline.package(
        Project.find(),
        options,
        force=force,
        create=not no_create,
        test=not no_test,
        user=user,
        channel=channel,
    )


def test_package(
    *,
    user: str | None = None,
    channel: str | None = None,
    debug: Annotated[bool, Parameter(negative="")] = False,
    profile: str = "default",
    verbose: Annotated[bool, Parameter(name=["--verbose", "-v"], negative="")] = False,
) -> None:
    """Test the project's package in Conan's cache, which cxy package made, again.

    This builds and runs the project's test_package/, or else the one that cxy writes in the
    build directory, against the package, without making the package again: to try a
    test_package while writing it, or to test a package for other settings.

    Parameters
    ----------
    user
        Conan's user field of the package reference, as in name/version@user.
    channel
        Conan's channel field, as in name/version@user/channel.
    debug
        Test a Debug build of the package instead of a Release one.
    profile
        Conan profile for the host and build contexts.
    verbose
        Show Conan's and CMake's output.
    """
    options = pipeline.BuildOptions(release=not debug, profile=profile, verbose=verbose)
    pipeline.test_packaged(Project.find(), options, user=user, channel=channel)

from typing import Annotated

from cyclopts import Parameter

from cxy.core import pipeline
from cxy.core.project import Project


def package(
    *,
    no_create: Annotated[bool, Parameter(negative="")] = False,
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

    Parameters
    ----------
    no_create
        Only write the files, for conan create to use later.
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
        user=user,
        channel=channel,
    )

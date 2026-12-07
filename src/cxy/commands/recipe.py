from pathlib import Path
from typing import Annotated

from cyclopts import Parameter

from cxy.core import conan, pipeline
from cxy.core.project import Project


def recipe(
    index: Path,
    /,
    *,
    folder: str = "all",
    url: str = conan.CONAN_CENTER_INDEX,
    source: str | None = None,
    sha256: str | None = None,
    upstream_cmake: Annotated[bool, Parameter(negative="")] = False,
    create: Annotated[bool, Parameter(negative="")] = False,
    profile: str = "default",
    force: Annotated[bool, Parameter(negative="")] = False,
    locked: Annotated[bool, Parameter(negative="")] = False,
    verbose: Annotated[bool, Parameter(name=["--verbose", "-v"], negative="")] = False,
) -> None:
    """Add the project's version to an index of Conan recipes, laid out as conan-center-index.

    This writes recipes/NAME/config.yml, and in the version's folder, conanfile.py,
    conandata.yml, the test_package, and the CMakeLists.txt of the version, in cmake/VERSION/.
    The recipe downloads the version's source archive, whose SHA-256 conandata.yml records,
    and builds it with that CMakeLists.txt, so that neither the archive nor those who use the
    recipe need cxy. The versions in a folder share its recipe and test_package. An index in a
    folder of its own can be used as a Conan remote of type local-recipes-index.

    A recipe needs package.description, package.license and a license file, and the URL of
    the source archive: package.source, or package.repository for a GitHub repository whose
    tags are v{version}.

    Parameters
    ----------
    index
        The index's folder, which has the recipes/ folder.
    folder
        The folder of the version's recipe, in recipes/NAME/.
    url
        The index's own URL, which the recipe gives as its url.
    source
        The URL of the version's source archive, instead of what cxy.toml says, with
        {version} for the version.
    sha256
        The archive's SHA-256, instead of downloading it to find out.
    upstream_cmake
        Build with the CMakeLists.txt in the source archive, which cxy export writes, rather
        than one in the recipe.
    create
        Build the package from the recipe with conan create, and test it.
    profile
        Conan profile for the host and build contexts.
    force
        Change a recipe or test_package that other versions use.
    locked
        Fail if cxy.lock is missing or out of date, instead of updating it.
    verbose
        Show Conan's and CMake's output.
    """
    options = pipeline.BuildOptions(release=True, profile=profile, locked=locked, verbose=verbose)
    pipeline.recipe(
        Project.find(),
        options,
        index.resolve(),
        folder=folder,
        url=url,
        source=source,
        sha256=sha256,
        upstream_cmake=upstream_cmake,
        force=force,
        create=create,
    )

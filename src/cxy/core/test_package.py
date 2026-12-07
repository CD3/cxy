"""Generate a test_package, which Conan builds against a package to check that it can be used.

The test finds the package with CMake, links each of its libraries, and includes a public
header of each: it checks what a package can get wrong, the headers, components and links,
without knowing the libraries' API. Projects can write their own instead.
"""

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from cxy.core.manifest import HEADER_SUFFIXES, Manifest
from cxy.core.project import Sources

FOLDER = "test_package"

_CONANFILE = """\
import os

from conan import ConanFile
from conan.tools.build import can_run
from conan.tools.cmake import CMake, cmake_layout


class TestPackageConan(ConanFile):
    settings = "os", "compiler", "build_type", "arch"
    generators = "CMakeDeps", "CMakeToolchain", "VirtualRunEnv"
    test_type = "explicit"

    def requirements(self):
        self.requires(self.tested_reference_str)

    def layout(self):
        cmake_layout(self)

    def build(self):
        cmake = CMake(self)
        cmake.configure()
        cmake.build()

    def test(self):
        if can_run(self):
            program = os.path.join(self.cpp.build.bindir, "test_package")
            self.run(program, env="conanrun")
"""


def headers(root: Path, manifest: Manifest, sources: Sources) -> dict[str, str]:
    """A public header of each library that has some, as those who use it include it."""
    found: dict[str, str] = {}
    for library in sources.described_by(manifest).libraries:
        component = library.component
        if not library.has_headers:
            continue
        directory = root / (component.include or component.directory or ".")
        paths = sorted(
            path.relative_to(directory).as_posix()
            for path in directory.rglob("*")
            if path.suffix in HEADER_SUFFIXES and path.is_file()
        )
        if paths:
            # One named after the library, as libraries that share a directory have, else the
            # shallowest, which is more likely to be the main header.
            found[component.name] = min(paths, key=lambda path: _rank(component.name, path))
    return found


def _rank(library: str, path: str) -> tuple[bool, int]:
    parts = PurePosixPath(path).parts
    named = PurePosixPath(path).stem == library or (len(parts) > 1 and parts[0] == library)
    return not named, len(parts)


def files(manifest: Manifest, sources: Sources, headers: Mapping[str, str]) -> dict[str, str]:
    """The test_package's files, by path relative to the project root, or none for a package
    that has only programs, which the test cannot know how to run."""
    libraries = [found.component.name for found in sources.described_by(manifest).libraries]
    if not libraries:
        return {}
    name = manifest.name
    if len(libraries) == 1:
        targets = [f"{name}::{name}"]
    else:
        targets = [f"{name}::{library}" for library in libraries]
    cmakelists = "\n".join(
        [
            "cmake_minimum_required(VERSION 3.15)",
            "project(test_package LANGUAGES CXX)",
            "",
            f"find_package({name} REQUIRED CONFIG)",
            "",
            "add_executable(test_package test_package.cpp)",
            f"target_link_libraries(test_package PRIVATE {' '.join(targets)})",
            f"target_compile_features(test_package PRIVATE cxx_std_{manifest.std})",
            "",
        ]
    )
    includes = list(
        dict.fromkeys(
            f"#include <{headers[library]}>" for library in libraries if library in headers
        )
    )
    source = "\n".join(
        [
            *includes,
            *([""] if includes else []),
            "int main() {",
            "    return 0;",
            "}",
            "",
        ]
    )
    return {
        f"{FOLDER}/conanfile.py": _CONANFILE,
        f"{FOLDER}/CMakeLists.txt": cmakelists,
        f"{FOLDER}/test_package.cpp": source,
    }

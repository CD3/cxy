import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from cxy.core import importing
from cxy.core import manifest as manifests
from cxy.core.importing import (
    CMakeProject,
    ConfigureCall,
    Findings,
    Recipe,
    Requirement,
    Target,
)


def install_output(*dependencies, **root):
    nodes = {"0": {"dependencies": dict(enumerate(dependencies)), **root}}
    return json.dumps({"graph": {"nodes": nodes}})


def dependency(require, **traits):
    return {"ref": require, "require": require, "direct": True, **traits}


def read(tmp_path, name, text, output):
    (tmp_path / name).write_text(text)
    findings = Findings()
    return importing.read_recipe(tmp_path / name, output, findings), findings


def test_scan_recipe():
    overrides, conditional = importing.scan_recipe(
        "class P:\n"
        "    def requirements(self):\n"
        '        self.requires("fmt/10.2.1")\n'
        '        self.requires("zlib/1.3.1", override=True)\n'
    )
    assert overrides == {"zlib": "1.3.1"}
    assert not conditional
    _, conditional = importing.scan_recipe(
        "class P:\n"
        "    def requirements(self):\n"
        '        if self.settings.os == "Windows":\n'
        '            self.requires("fmt/10.2.1")\n'
    )
    assert conditional


def test_read_conanfile_py(tmp_path):
    output = install_output(
        dependency("fmt/[>=10 <11]"),
        dependency("boost/1.86.0", force=True),
        dependency("gtest/1.17.0", test=True),
        dependency("zlib/1.3.1", direct=False),
        dependency("cmake/4.5.0", build=True),
        dependency("protobuf/5.27.0", build=True),
        # Spaces as in libIntegrate's recipe, which Conan ignores.
        default_options={"boost/*:header_only ": " True", "zlib/*:shared": "True"},
        name="demo",
        version="1.0",
    )
    recipe, findings = read(tmp_path, "conanfile.py", "", output)
    assert recipe == Recipe(
        name="demo",
        version="1.0",
        requirements=(
            Requirement("fmt", "[>=10 <11]"),
            Requirement("boost", "1.86.0", force=True, options={"header_only": True}),
            Requirement("gtest", "1.17.0", test=True),
        ),
    )
    assert len(findings.problems) == 2
    assert "protobuf/5.27.0 is a tool requirement" in findings.problems[0]
    assert findings.warnings == ["cxy uses its own CMake and Ninja, not cmake/4.5.0"]
    assert "zlib/*:shared=True is not for a direct dependency" in findings.problems[1]


def test_read_conanfile_txt(tmp_path):
    text = "[requires]\nfmt/10.2.1\n\n[options]\nfmt/*:header_only=True  # comment\n"
    recipe, findings = read(
        tmp_path, "conanfile.txt", text, install_output(dependency("fmt/10.2.1"))
    )
    assert recipe.requirements == (Requirement("fmt", "10.2.1", options={"header_only": True}),)
    assert findings == Findings()


def test_overrides_are_not_requirements(tmp_path):
    text = 'def requirements(self):\n    self.requires("fmt/10.2.0", override=True)\n'
    output = install_output(dependency("fmt/10.2.0"))
    recipe, _ = read(tmp_path, "conanfile.py", text, output)
    assert recipe.requirements == ()
    assert recipe.overrides == {"fmt": "10.2.0"}


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


GTEST = "#include <gtest/gtest.h>\nTEST(A, b) {}\n"
RECIPE = Recipe(requirements=(Requirement("gtest", "1.17.0", test=True),))


def propose(root, targets, recipe=RECIPE, **cmake):
    findings = Findings()
    text = importing.propose(
        root, recipe, CMakeProject("Demo", "1.0", tuple(targets), **cmake), findings
    )
    return manifests.parse(text), findings


def test_standard_layout(tmp_path):
    write(
        tmp_path,
        {
            "include/demo/a.hpp": "",
            "lib/a.cpp": "",
            "lib/a_test.cpp": GTEST,
            "src/main.cpp": "",
            "tests/one.cpp": GTEST,
            "tests/two.cpp": GTEST,
        },
    )
    include = ("include",)
    manifest, findings = propose(
        tmp_path,
        [
            Target("demo_lib", "STATIC_LIBRARY", sources=("lib/a.cpp",), includes=include),
            Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",), includes=include),
            Target("a_test", "EXECUTABLE", sources=("lib/a_test.cpp",), includes=include),
            Target("one", "EXECUTABLE", sources=("tests/one.cpp",), includes=include),
            Target("two", "EXECUTABLE", sources=("tests/two.cpp",), includes=include),
            Target("deps", "INTERFACE_LIBRARY"),
        ],
    )
    assert findings.problems == []
    assert manifest.name == "demo" and manifest.version == "1.0"
    assert manifest.layout == manifests.Layout()
    assert manifest.test_separate
    assert [d.name for d in manifest.dev_dependencies] == ["gtest"]
    assert any("does not choose a C++ standard" in w for w in findings.warnings)


def test_headers_beside_sources(tmp_path):
    write(tmp_path, {"src/a.hpp": "", "src/a.cpp": "", "src/main.cpp": "", "tests/a.cpp": GTEST})
    manifest, findings = propose(
        tmp_path,
        [
            Target("core", "STATIC_LIBRARY", sources=("src/a.cpp",), includes=("src",)),
            Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",), includes=("src",)),
            Target("tests", "EXECUTABLE", sources=("tests/a.cpp",), includes=("src",)),
        ],
    )
    assert findings.problems == []
    assert manifest.layout.lib == manifest.layout.include == manifest.layout.src == "src"
    assert not manifest.test_separate


def test_what_cxy_cannot_build(tmp_path):
    write(tmp_path, {"lib/a.cpp": "", "lib/unused.cpp": "", "src/app.cpp": "", "src/b.cpp": ""})
    _, findings = propose(
        tmp_path,
        [
            Target("a", "STATIC_LIBRARY", sources=("lib/a.cpp",)),
            Target("app", "EXECUTABLE", sources=("src/app.cpp", "src/b.cpp")),
            Target("vendored", "STATIC_LIBRARY", foreign=("/elsewhere/x.cpp",)),
        ],
        recipe=Recipe(),
    )
    problems = "\n".join(findings.problems)
    assert "vendored is built from files that are generated or outside" in problems
    assert "cannot tell which file of app has main(): src/app.cpp, src/b.cpp" in problems
    assert "would also compile" in problems and "lib/unused.cpp" in problems


def test_program_include_directories(tmp_path):
    write(
        tmp_path,
        {
            "include/demo/a.hpp": "",
            "lib/a.cpp": "",
            "src/main.cpp": "",
            "testing/include/catch.hpp": "",
            "testing/more/extra.hpp": "",
            "testing/src/main.cpp": "",
            "testing/src/one.cpp": "",
        },
    )
    library = Target("demo_lib", "STATIC_LIBRARY", sources=("lib/a.cpp",), includes=("include",))
    tests = ("testing/src/main.cpp", "testing/src/one.cpp")

    def runner(*includes):
        return Target(
            "unittests", "EXECUTABLE", "unittests", tests, includes=includes, links=("demo_lib",)
        )

    app = Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",), links=("demo_lib",))
    # The library's include directory comes with it; the program's own is its include.
    manifest, findings = propose(tmp_path, [library, app, runner("include", "testing/include")])
    assert findings.problems == []
    program = next(c for c in manifest.components if c.name == "unittests")
    assert (program.directory, program.include) == ("testing/src", "testing/include")
    # Several are reported, not dropped.
    _, findings = propose(
        tmp_path, [library, app, runner("testing/include", "testing/more", "include")]
    )
    assert findings.problems == [
        "unittests uses several include directories (testing/include, testing/more), but cxy "
        "gives a program one: testing/include"
    ]


def test_include_directories_that_do_not_exist(tmp_path):
    write(tmp_path, {"src/demo/a.hpp": "", "src/a.cpp": "", "testing/main.cpp": GTEST})
    manifest, findings = propose(
        tmp_path,
        [
            Target("demo_lib", "STATIC_LIBRARY", sources=("src/a.cpp",), includes=("src",)),
            # As libIntegrate's tests, with a testing/include that isn't there.
            Target(
                "demo_tests",
                "EXECUTABLE",
                "demo_tests",
                ("testing/main.cpp",),
                includes=("src", "testing/include"),
                links=("demo_lib",),
            ),
        ],
    )
    assert findings.problems == []
    assert findings.warnings[0] == (
        "demo_tests searches testing/include for headers, which doesn't exist, so cxy leaves it out"
    )
    assert manifest.layout.include == "src"


def test_gnu_dialect(tmp_path):
    def target(name, *fragments):
        data = {
            "name": name,
            "type": "EXECUTABLE",
            "sources": [{"path": str(tmp_path / "src/main.cpp"), "compileGroupIndex": 0}],
            "compileGroups": [
                {
                    "language": "CXX",
                    "languageStandard": {"standard": "20"},
                    "compileCommandFragments": [{"fragment": f} for f in fragments],
                }
            ],
        }

        def project_path(text, base=tmp_path):
            return Path(base, text).resolve().relative_to(tmp_path.resolve()).as_posix()

        return importing._target(data, project_path, lambda _: False, lambda _: None)

    # As CMake writes it, with other flags from CMAKE_CXX_FLAGS in the same fragment.
    gnu = target("demo", "-m64 -g -std=gnu++20", "-fopenmp")
    assert (gnu.extensions, gnu.standard, gnu.flags) == (True, 20, ())
    assert target("strict", "-std=c++20").extensions is False
    assert target("msvc", "/std:c++20").extensions is None

    write(tmp_path, {"src/main.cpp": "int main() {}\n"})
    manifest, findings = propose(tmp_path, [gnu], recipe=Recipe())
    assert (manifest.std, manifest.extensions) == (20, True)
    assert not any("GNU" in w for w in findings.warnings)
    manifest, findings = propose(tmp_path, [target("strict", "-std=c++20")], recipe=Recipe())
    assert (manifest.std, manifest.extensions) == (20, False)


def test_openmp(tmp_path):
    write(tmp_path, {"include/demo/a.hpp": "", "lib/a.cpp": "", "src/main.cpp": ""})
    gomp = ("-fopenmp", "/usr/lib/gcc/x86_64-linux-gnu/13/libgomp.so", "/usr/lib/libpthread.a")
    library = Target(
        "demo_lib",
        "STATIC_LIBRARY",
        sources=("lib/a.cpp",),
        includes=("include",),
        openmp=True,
        inherited=gomp,
    )
    # The program gets OpenMP through the library, as in CMake.
    program = Target(
        "demo", "EXECUTABLE", "demo", ("src/main.cpp",), links=("demo_lib",), inherited=gomp
    )
    manifest, findings = propose(tmp_path, [library, program])
    assert findings.problems == []
    assert manifest.components[0].settings.openmp
    assert not manifest.build.openmp and not manifest.components[1].settings.openmp
    # Without OpenMP, they are still what a find module gives.
    _, findings = propose(tmp_path, [replace(library, openmp=False), program])
    assert "-fopenmp" in findings.problems[0]


def test_openmp_only_in_the_tests(tmp_path):
    write(tmp_path, {"include/demo/a.hpp": "", "tests/one.cpp": GTEST})
    header = Target("demo", "INTERFACE_LIBRARY", includes=("include",))
    tests = Target(
        "demo_tests",
        "EXECUTABLE",
        "demo_tests",
        ("tests/one.cpp",),
        links=("demo",),
        openmp=True,
        inherited=("-fopenmp", "-lgomp"),
    )
    manifest, findings = propose(tmp_path, [header, tests])
    assert findings.problems == []
    assert manifest.build.openmp
    assert findings.warnings[-1] == (
        "only demo_tests links OpenMP, but cxy has no settings for the tests alone, so "
        "everything is built with it"
    )


def test_program_with_another_main_file(tmp_path):
    write(
        tmp_path,
        {
            "include/demo/a.hpp": "",
            "lib/a.cpp": "",
            "src/app.cpp": "int main() {}\n",
            "src/args.cpp": "",
        },
    )
    include = ("include",)
    manifest, findings = propose(
        tmp_path,
        [
            Target("demo_lib", "STATIC_LIBRARY", sources=("lib/a.cpp",), includes=include),
            Target(
                "demo", "EXECUTABLE", "demo", ("src/app.cpp", "src/args.cpp"), links=("demo_lib",)
            ),
        ],
    )
    assert findings.problems == []
    # [layout] still describes the library, so it keeps the project's name.
    assert manifest.layout == manifests.Layout()
    library, program = manifest.components
    assert (library.name, library.directory, library.include) == ("demo", "lib", "include")
    assert (program.name, program.directory, program.main, program.uses) == (
        "demo",
        "src",
        "src/app.cpp",
        (library.name,),
    )

    # A program built from one file needs no main() search.
    solo = tmp_path / "solo"
    write(solo, {"tools/one.cpp": ""})
    manifest, findings = propose(solo, [Target("one", "EXECUTABLE", "one", ("tools/one.cpp",))])
    assert findings.problems == []
    program = manifest.components[-1]
    assert (program.name, program.directory, program.main) == ("one", None, "tools/one.cpp")


def test_configured_headers(tmp_path):
    write(tmp_path, {"include/demo/a.hpp": "", "lib/a.cpp": "", "src/main.cpp": ""})
    build = tmp_path / "build"
    write(build, {"generated/demo/version.h": ""})
    targets = [
        Target(
            "demo_lib",
            "STATIC_LIBRARY",
            sources=("lib/a.cpp",),
            includes=("include",),
            generated_includes=("generated",),
        ),
        Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",), generated_includes=("generated",)),
    ]
    findings = Findings()
    cmake = CMakeProject("Demo", "1.0", tuple(targets))
    importing.propose(tmp_path, RECIPE, cmake, findings, build=build)
    assert findings.problems == [
        "demo_lib and demo include headers from generated in the build tree that no "
        "configure_file call writes: demo/version.h; cxy writes only configured files there"
    ]
    # Once cxy.toml configures a file that is there, the directory is accounted for.
    findings = Findings()
    importing.propose(tmp_path, RECIPE, cmake, findings, build=build, configured=["demo/version.h"])
    assert findings.problems == []
    # But not the other files there, such as headers that execute_process copied.
    write(build, {f"generated/demo/copied{i}.hpp": "" for i in range(4)})
    write(build, {"generated/CMakeFiles/x.cpp": "", "generated/demo/notes.txt": ""})
    findings = Findings()
    importing.propose(tmp_path, RECIPE, cmake, findings, build=build, configured=["demo/version.h"])
    assert findings.problems == [
        "demo_lib and demo include headers from generated in the build tree that no "
        "configure_file call writes: demo/copied0.hpp, demo/copied1.hpp, demo/copied2.hpp and "
        "1 more; cxy writes only configured files there"
    ]
    # An empty directory is still reported if a build step may write into it, or if there is
    # no build.ninja to tell.
    (build / "generated").rename(build / "gone")
    problem = (
        "demo_lib and demo include headers from generated in the build tree, which no "
        "configure_file call that cxy can describe writes; cxy writes only configured files there"
    )
    for ninja in (None, "build generated/demo/made$ it.h: CUSTOM_COMMAND x.in\n"):
        if ninja is not None:
            write(build, {"build.ninja": ninja})
        findings = Findings()
        importing.propose(tmp_path, RECIPE, cmake, findings, build=build)
        assert findings.problems == [problem]
    # Otherwise nothing can be included from it.
    write(build, {"build.ninja": "build CMakeFiles/x.o generated.txt: CXX_COMPILER x.cpp\n"})
    findings = Findings()
    importing.propose(tmp_path, RECIPE, cmake, findings, build=build)
    assert findings.problems == []
    assert (
        "demo_lib and demo search generated in the build tree for headers, but nothing "
        "configures or builds any there, so cxy leaves it out"
    ) in findings.warnings


def test_configure_file_calls(tmp_path):
    write(
        tmp_path,
        {
            "include/demo/a.hpp": "",
            "lib/a.cpp": "",
            "src/main.cpp": "",
            "cmake/version.h.in": '"@@PROJECT_NAME@_FULL_VERSION@ @UNSET@"\n',
            "cmake/config.h.in": "#cmakedefine01 LOGGING\n${PORT} ${PROJECT_NAME}\n",
            "cmake/unused.txt.in": "@PROJECT_NAME@\n",
        },
    )
    build = tmp_path / "build"
    write(build, {"tmp/version.h": '"@Demo_FULL_VERSION@ "\n', "gen/demo/version.h": ""})
    (build / "gen" / "demo" / "config.h").write_text("")

    def call(source, output, *options, **values):
        return ConfigureCall(str(source), str(output), options, values)

    calls = (
        # CMake's own modules configure files too.
        call("/usr/share/cmake/Modules/CTestConfig.in", build / "Dart.tcl"),
        call(
            tmp_path / "cmake/version.h.in",
            build / "tmp/version.h",
            "@ONLY",
            PROJECT_NAME="Demo",
            UNSET=None,
        ),
        call(
            build / "tmp/version.h",
            build / "gen/demo",
            "@ONLY",
            Demo_FULL_VERSION="1.4.9-r3",
        ),
        call(
            tmp_path / "cmake/config.h.in",
            build / "gen/demo/config.h",
            "ESCAPE_QUOTES",
            "NEWLINE_STYLE",
            "UNIX",
            LOGGING="ON",
            PORT="80",
            PROJECT_NAME="Other",
        ),
        call(tmp_path / "cmake/unused.txt.in", build / "unused.txt", PROJECT_NAME="Demo"),
    )
    targets = (
        Target(
            "demo_lib",
            "STATIC_LIBRARY",
            sources=("lib/a.cpp",),
            includes=("include",),
            generated_includes=("gen",),
        ),
        Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",), generated_includes=("gen",)),
    )
    findings = Findings()
    cmake = CMakeProject("Demo", "1.0", targets, configured=calls)
    text = importing.propose(tmp_path, RECIPE, cmake, findings, build=build)
    assert findings.problems == [
        "PROJECT_NAME is 'Demo' where cmake/version.h.in is configured, but 'Other' where "
        "cmake/config.h.in is; [configure.values] holds one value for each name"
    ]
    assert "UNSET is not set where cmake/version.h.in is configured, so its value is empty" in (
        findings.warnings
    )
    assert any(
        "leaves out the configure_file call for cmake/unused.txt.in" in w for w in findings.warnings
    )
    assert any("NEWLINE_STYLE" in w for w in findings.warnings)
    manifest = manifests.parse(text)
    assert manifest.configure_values == {
        "PROJECT_NAME": "Demo",
        "UNSET": "",
        "Demo_FULL_VERSION": "1.4.9-r3",
        "LOGGING": "ON",
        "PORT": "80",
    }
    step, version, config = manifest.configured_files
    assert (step.name, step.input, step.output, step.into) == (
        "version-step",
        "cmake/version.h.in",
        "version.h",
        None,
    )
    assert (version.name, version.after, version.output, version.into) == (
        "version",
        "version-step",
        "demo/version.h",
        "lib.demo",
    )
    assert (config.output, config.substitute, config.escape_quotes) == (
        "demo/config.h",
        "all",
        True,
    )


def test_configure_file_in_place(tmp_path):
    write(tmp_path, {"include/demo/a.hpp": "", "lib/a.cpp": "", "cmake/version.h.in": ""})
    (tmp_path / "cmake/version.h.in").write_text(
        '"@@PROJECT_NAME@_FULL_VERSION@" @PROJECT_VERSION@\n'
    )
    build = tmp_path / "build"
    # The file on disk is what the second call wrote, not what it read.
    write(build, {"gen/demo/version.h": '"1.4.9-r3"\n'})
    header = build / "gen/demo/version.h"
    calls = (
        ConfigureCall(
            str(tmp_path / "cmake/version.h.in"),
            str(header),
            ("@ONLY",),
            {"PROJECT_NAME": "Demo", "PROJECT_VERSION": "1.0"},
        ),
        ConfigureCall(str(header), str(header), ("@ONLY",), {"Demo_FULL_VERSION": "1.4.9-r3"}),
    )
    targets = (
        Target(
            "demo",
            "STATIC_LIBRARY",
            sources=("lib/a.cpp",),
            includes=("include",),
            generated_includes=("gen",),
        ),
    )
    findings = Findings()
    cmake = CMakeProject("Demo", "1.0", targets, configured=calls)
    text = importing.propose(tmp_path, RECIPE, cmake, findings, build=build)
    assert findings.problems == []
    manifest = manifests.parse(text)
    # PROJECT_VERSION is the built-in value, but cxy names the package demo, not Demo.
    assert manifest.configure_values == {
        "PROJECT_NAME": "Demo",
        "Demo_FULL_VERSION": "1.4.9-r3",
    }
    step, version = manifest.configured_files
    assert (step.name, step.input, step.output, step.into) == (
        "version-step",
        "cmake/version.h.in",
        "version.h",
        None,
    )
    assert (version.name, version.after, version.output, version.into) == (
        "version",
        "version-step",
        "demo/version.h",
        "lib.demo",
    )


def test_configure_file_outside_the_build_tree(tmp_path):
    write(tmp_path, {"lib/a.cpp": "", "a.h.in": ""})
    calls = (ConfigureCall(str(tmp_path / "a.h.in"), str(tmp_path / "lib/a.h"), ("@ONLY",)),)
    cmake = CMakeProject(
        "Demo", "1.0", (Target("a", "STATIC_LIBRARY", sources=("lib/a.cpp",)),), configured=calls
    )
    findings = Findings()
    importing.propose(tmp_path, RECIPE, cmake, findings, build=tmp_path / "build")
    assert any("outside the build tree" in p for p in findings.problems)


def test_libraries_in_one_directory(tmp_path):
    write(tmp_path, {"lib/a.cpp": "", "lib/b.cpp": ""})
    findings = Findings()
    importing.propose(
        tmp_path,
        Recipe(),
        CMakeProject(
            "Demo",
            "1.0",
            (
                Target("a", "STATIC_LIBRARY", sources=("lib/a.cpp",)),
                Target("b", "STATIC_LIBRARY", sources=("lib/b.cpp",)),
            ),
        ),
        findings,
    )
    assert findings.problems == [
        "cxy cannot describe the project this way: lib.a and lib.b have the same sources directory"
    ]


def test_what_conan_does_not_provide(tmp_path):
    package = tmp_path / "conan" / "fmt"
    output = install_output(
        dependency("fmt/10.2.1"),
        package_folder=None,
    )
    nodes = json.loads(output)
    nodes["graph"]["nodes"]["1"] = {
        "package_folder": str(package),
        "cpp_info": {
            "root": {
                "system_libs": ["m"],
                "defines": ["FMT_SHARED", 'LOCATION="/usr/bin/addr2line"'],
            }
        },
    }
    provided = importing.conan_provides(json.dumps(nodes))
    for item in (
        "-lm",
        "m.lib",
        "-DFMT_SHARED",
        '-DLOCATION="/usr/bin/addr2line"',
        'LOCATION="/usr/bin/addr2line"',
        f'"{package}/lib/libfmt.a"',
        f"{package}/lib/libfmt.a",
        f"-L{package}/lib",
        f"-LIBPATH:{package}/lib",
        f"/LIBPATH:{package}/lib",
    ):
        assert provided.provides(item), item
    for item in (
        "-fopenmp",
        "-lgomp",
        "gomp.lib",
        "/usr/lib/libgomp.so",
        f"-L{tmp_path}",
        '-DLOCATION="/usr/bin/other"',
    ):
        assert not provided.provides(item), item

    write(tmp_path, {"lib/a.cpp": "", "src/main.cpp": ""})
    inherited = ("-fopenmp", f"{package}/lib/libfmt.a", "/usr/lib/libgomp.so")
    findings = Findings()
    importing.propose(
        tmp_path,
        Recipe(),
        CMakeProject(
            "Demo",
            "1.0",
            (
                Target("a", "STATIC_LIBRARY", sources=("lib/a.cpp",), inherited=inherited),
                Target("demo", "EXECUTABLE", sources=("src/main.cpp",), inherited=inherited),
            ),
        ),
        findings,
        provided,
    )
    assert findings.problems == [
        "2 targets (a, demo) are built with -fopenmp /usr/lib/libgomp.so, which come from "
        "something other than a Conan package, such as a CMake find module; cxy builds only "
        "with Conan packages"
    ]


def test_framework_in_dependencies_moves(tmp_path):
    write(tmp_path, {"tests/a.cpp": GTEST})
    manifest, findings = propose(
        tmp_path,
        [Target("tests", "EXECUTABLE", sources=("tests/a.cpp",))],
        recipe=Recipe(requirements=(Requirement("gtest", "1.17.0"),)),
    )
    assert findings.problems == []
    assert [d.name for d in manifest.dev_dependencies] == ["gtest"]
    assert manifest.dependencies == ()


def test_standard_from_the_project(tmp_path):
    write(tmp_path, {"lib/a.cpp": ""})
    library = Target("a", "STATIC_LIBRARY", sources=("lib/a.cpp",), standard=23)
    manifest, findings = propose(tmp_path, [library], mentions_standard=True, toolchain_standard=17)
    assert manifest.std == 23
    assert not any("standard" in w for w in findings.warnings)
    manifest, findings = propose(tmp_path, [library], toolchain_standard=23)
    assert any("from your Conan profile" in w for w in findings.warnings)


def cxy(*arguments, cwd):
    return subprocess.run(
        [sys.executable, "-c", "from cxy.cli import main; main()", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,  # Never a terminal, so conflicts are not asked about.
    )


CMAKELISTS = """\
cmake_minimum_required(VERSION 3.17)
project(Mixed VERSION 1.2.3 LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
find_package(fmt REQUIRED)
find_package(Catch2 REQUIRED)
add_library(mixed_core src/greeting.cpp)
target_include_directories(mixed_core PUBLIC src)
target_link_libraries(mixed_core PUBLIC fmt::fmt)
add_executable(mixed src/main.cpp)
target_link_libraries(mixed PRIVATE mixed_core)
target_compile_definitions(mixed PRIVATE GREETING="hi")
include(CTest)
add_executable(mixed_tests tests/greeting_test.cpp)
target_link_libraries(mixed_tests PRIVATE mixed_core Catch2::Catch2WithMain)
target_compile_definitions(mixed_tests PRIVATE EXPECTED="hi!")
add_test(NAME mixed_tests COMMAND mixed_tests)
"""

CONANFILE = """\
[requires]
fmt/10.2.1

[test_requires]
catch2/3.7.1

[options]
fmt/*:shared=False

[generators]
CMakeDeps
CMakeToolchain

[layout]
cmake_layout
"""


def snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.relative_to(root).as_posix().startswith("build/")
    }


@pytest.mark.e2e
def test_import(tmp_path):
    write(
        tmp_path,
        {
            "CMakeLists.txt": CMAKELISTS,
            "conanfile.txt": CONANFILE,
            "src/greeting.hpp": "#include <string>\nstd::string greet();\n",
            "src/greeting.cpp": '#include "greeting.hpp"\n#include <fmt/format.h>\n'
            'std::string greet() { return fmt::format("{}!", "hi"); }\n',
            "src/main.cpp": '#include <cstdio>\n#include "greeting.hpp"\n'
            "int main() { std::puts(GREETING); std::puts(greet().c_str()); }\n",
            "tests/greeting_test.cpp": "#include <catch2/catch_test_macros.hpp>\n"
            '#include "greeting.hpp"\nTEST_CASE("greet") { REQUIRE(greet() == EXPECTED); }\n',
        },
    )
    before = snapshot(tmp_path)

    # The test needs a definition of its own, which cxy cannot set.
    result = cxy("import", cwd=tmp_path)
    assert result.returncode == 1, result.stderr
    assert '-DEXPECTED="hi!"' in result.stderr
    assert not (tmp_path / "cxy.toml").exists()
    assert snapshot(tmp_path) == before

    (tmp_path / "tests" / "greeting_test.cpp").write_text(
        "#include <catch2/catch_test_macros.hpp>\n"
        '#include "greeting.hpp"\nTEST_CASE("greet") { REQUIRE(greet() == "hi!"); }\n'
    )
    before = snapshot(tmp_path)
    result = cxy("import", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {
        k: v for k, v in snapshot(tmp_path).items() if k not in ("cxy.toml", "cxy-import.json")
    } == before
    manifest = manifests.load(tmp_path / "cxy.toml")
    assert (manifest.name, manifest.version, manifest.std) == ("mixed", "1.2.3", 20)
    assert manifest.layout.lib == manifest.layout.include == manifest.layout.src == "src"
    assert manifest.dependencies[0].options == {"shared": False}
    assert [d.name for d in manifest.dev_dependencies] == ["catch2"]
    assert manifest.program.defines == ('GREETING="hi"',)

    result = cxy("run", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-2:] == ["hi", "hi!"]

    result = cxy("test", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "All tests passed" in result.stdout
    assert cxy("import", cwd=tmp_path).returncode == 1  # cxy.toml exists.


def test_settings_are_carried(tmp_path):
    write(
        tmp_path,
        {
            "include/a.hpp": "#ifdef API\n#endif\n",
            "lib/a.cpp": '#include "a.hpp"\n',
            "src/main.cpp": "",
            "src/cli.cpp": "",
            "tests/a_test.cpp": GTEST + "#ifdef ONLY_TESTS\n#endif\n",
        },
    )
    common = ("EVERYWHERE", "-Wall")
    manifest, findings = propose(
        tmp_path,
        [
            Target(
                "a",
                "SHARED_LIBRARY",
                sources=("lib/a.cpp",),
                includes=("include",),
                definitions=(common[0], "API=1", "BUILDING_A"),
                flags=(common[1], "-O2"),
            ),
            Target(
                "demo",
                "EXECUTABLE",
                "demo",
                ("src/main.cpp", "src/cli.cpp"),
                definitions=(common[0], "API=1", "APP", "UNUSED"),
                flags=(common[1],),
            ),
            Target(
                "tests",
                "EXECUTABLE",
                sources=("tests/a_test.cpp",),
                definitions=(common[0], "API=1", "APP", "ONLY_TESTS"),
                flags=(common[1], "-g3"),
                link_flags=("-Wl,--as-needed",),
            ),
        ],
    )
    # Definitions on every target can go in either; cxy passes the library's on to the others.
    assert manifest.build.defines == ("EVERYWHERE", "API=1")
    assert manifest.build.flags == ("-Wall",)
    assert manifest.library.shared
    assert manifest.library.defines == ("BUILDING_A",) and manifest.library.flags == ("-O2",)
    assert manifest.program.defines == ("APP", "UNUSED")
    problems = "\n".join(findings.problems)
    assert "tests is compiled with -DONLY_TESTS, which cxy cannot set" in problems
    assert "tests is compiled with options cxy cannot set for it: -g3" in problems
    assert "tests is linked with options cxy cannot set for it: -Wl,--as-needed" in problems
    assert len(findings.problems) == 3


def test_link_options(tmp_path):
    write(tmp_path, {"include/a.hpp": "", "lib/a.cpp": "", "src/main.cpp": ""})
    manifest, findings = propose(
        tmp_path,
        [
            Target(
                "a",
                "SHARED_LIBRARY",
                sources=("lib/a.cpp",),
                includes=("include",),
                link_flags=("-Wl,--as-needed",),
            ),
            Target(
                "demo",
                "EXECUTABLE",
                "demo",
                ("src/main.cpp",),
                link_flags=("-Wl,--as-needed", "-static-libstdc++"),
            ),
        ],
    )
    # What everything is linked with goes in [build], and a program's own in [bin].
    assert manifest.build.link_flags == ("-Wl,--as-needed",)
    assert manifest.program.link_flags == ("-static-libstdc++",)
    assert findings.problems == []


def test_settings_cxy_would_add(tmp_path):
    write(
        tmp_path,
        {
            "include/a.hpp": "",
            "lib/a.cpp": '#include "a.hpp"\n',
            "src/main.cpp": "#ifdef FAST\n#endif\n",
        },
    )
    _, findings = propose(
        tmp_path,
        [
            Target("a", "STATIC_LIBRARY", sources=("lib/a.cpp",), definitions=("FAST", "F(x)=x")),
            Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",)),
        ],
    )
    assert findings.problems == [
        "cxy cannot set -DF(x)=x, which is not NAME or NAME=value",
        "cxy would also compile demo with -DFAST, which it uses",
    ]


def test_several_libraries_and_programs(tmp_path):
    write(
        tmp_path,
        {
            "core/core.cpp": "",
            "core/core.hpp": "",
            "include/text/text.hpp": "",
            "text/text.cpp": "",
            "apps/shout/main.cpp": "",
            "apps/shout/loud.cpp": "",
            "tools/count.cpp": "int main() {}\n",
            "tests/all.cpp": GTEST,
        },
    )
    manifest, findings = propose(
        tmp_path,
        [
            Target("core", "STATIC_LIBRARY", sources=("core/core.cpp",), includes=("core",)),
            Target(
                "Text",
                "SHARED_LIBRARY",
                sources=("text/text.cpp",),
                includes=("include", "core"),
                links=("core",),
            ),
            Target(
                "shout",
                "EXECUTABLE",
                "shout",
                ("apps/shout/main.cpp", "apps/shout/loud.cpp"),
                links=("core", "Text"),
            ),
            Target("count", "EXECUTABLE", "count", ("tools/count.cpp",), links=("core",)),
            Target("tests", "EXECUTABLE", sources=("tests/all.cpp",), links=("core", "Text")),
        ],
    )
    assert findings.problems == []
    core, text, shout, count = manifest.components
    assert (core.name, core.directory, core.include, core.uses) == ("core", "core", "core", ())
    assert (text.name, text.include, text.uses, text.shared) == ("text", "include", ("core",), True)
    assert (shout.directory, shout.main, shout.uses) == (
        "apps/shout",
        "apps/shout/main",
        ("core", "text"),
    )
    assert (count.directory, count.main, count.uses) == (None, "tools/count.cpp", ("core",))


MULTI_CMAKELISTS = """\
cmake_minimum_required(VERSION 3.17)
project(Multi VERSION 2.0.0 LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
find_package(Catch2 REQUIRED)
add_library(core STATIC core/core.cpp)
target_include_directories(core PUBLIC core)
add_library(text SHARED text/text.cpp)
set_target_properties(text PROPERTIES WINDOWS_EXPORT_ALL_SYMBOLS ON)
target_include_directories(text PUBLIC text)
target_link_libraries(text PUBLIC core)
target_compile_definitions(text PUBLIC TEXT_API=1)
add_executable(shout apps/shout/main.cpp apps/shout/loud.cpp)
target_include_directories(shout PRIVATE apps/shout)
target_link_libraries(shout PRIVATE text)
add_executable(count tools/count.cpp)
target_link_libraries(count PRIVATE core)
include(CTest)
add_executable(core_test core/core_test.cpp)
target_link_libraries(core_test PRIVATE core Catch2::Catch2WithMain)
add_executable(all_tests tests/all.cpp apps/shout/loud.cpp)
target_include_directories(all_tests PRIVATE apps/shout)
target_link_libraries(all_tests PRIVATE text Catch2::Catch2WithMain)
"""


CONFIGURED_CMAKELISTS = """\
cmake_minimum_required(VERSION 3.17)
project(Demo VERSION 1.4.9 LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
include(CTest)
set(Demo_FULL_VERSION "1.4.9-r3")
set(output "hidden by nothing")
configure_file(cmake/version.h.in ${CMAKE_BINARY_DIR}/tmp/version.h @ONLY)
configure_file(${CMAKE_BINARY_DIR}/tmp/version.h ${CMAKE_BINARY_DIR}/generated/demo/version.h @ONLY)
add_library(demo_lib lib/greet.cpp)
target_include_directories(demo_lib PUBLIC include ${CMAKE_BINARY_DIR}/generated)
add_executable(demo src/main.cpp)
target_link_libraries(demo PRIVATE demo_lib)
"""


@pytest.mark.e2e
def test_import_configure_file(tmp_path):
    write(
        tmp_path,
        {
            "CMakeLists.txt": CONFIGURED_CMAKELISTS,
            "conanfile.txt": "[generators]\nCMakeDeps\nCMakeToolchain\n",
            "cmake/version.h.in": "#pragma once\n"
            '#define DEMO_VERSION "@@PROJECT_NAME@_FULL_VERSION@ @output@"\n',
            "include/demo/greet.hpp": "#pragma once\nconst char* greeting();\n",
            "lib/greet.cpp": '#include "demo/greet.hpp"\n#include "demo/version.h"\n'
            "const char* greeting() { return DEMO_VERSION; }\n",
            "src/main.cpp": '#include <cstdio>\n#include "demo/greet.hpp"\n'
            "int main() { std::puts(greeting()); }\n",
        },
    )
    result = cxy("import", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    manifest = manifests.load(tmp_path / "cxy.toml")
    # The hook's own variables don't hide the project's, such as output.
    assert manifest.configure_values == {
        "PROJECT_NAME": "Demo",
        "output": "hidden by nothing",
        "Demo_FULL_VERSION": "1.4.9-r3",
    }
    assert [(f.name, f.into) for f in manifest.configured_files] == [
        ("version-step", None),
        ("version", "lib.demo"),
    ]
    run = cxy("run", cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == "1.4.9-r3 hidden by nothing"
    update = cxy("import", "--update", cwd=tmp_path)
    assert update.returncode == 0, update.stdout + update.stderr
    assert "Problem" not in update.stderr


@pytest.mark.e2e
def test_import_several_libraries_and_programs(tmp_path):
    from test_cli import COMPONENTS

    files = {name: text for name, text in COMPONENTS.items() if name != "cxy.toml"}
    files["CMakeLists.txt"] = MULTI_CMAKELISTS
    files["conanfile.txt"] = "[test_requires]\ncatch2/3.7.1\n"
    write(tmp_path, files)

    result = cxy("import", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    manifest = manifests.load(tmp_path / "cxy.toml")
    assert {(c.kind.value, c.name) for c in manifest.components} == {
        ("library", "core"),
        ("library", "text"),
        ("program", "shout"),
        ("program", "count"),
    }
    run = cxy("run", "--bin", "shout", cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == "ANSWER=42"
    test = cxy("test", cwd=tmp_path)
    assert test.returncode == 0, test.stdout + test.stderr


def test_header_only_libraries(tmp_path):
    write(
        tmp_path,
        {
            "headers/hdr/answer.hpp": "inline int answer() { return HDR_ANSWER; }\n",
            "core/core.cpp": "#include <hdr/answer.hpp>\n",
            "core/core.hpp": "",
            "app/main.cpp": "",
            "tests/all.cpp": GTEST,
        },
    )
    # What an interface library passes on reaches what links it from target_link_libraries.
    received = ("-DHDR_ANSWER=21",)
    manifest, findings = propose(
        tmp_path,
        [
            Target(
                "hdr", "INTERFACE_LIBRARY", includes=("headers",), definitions=("HDR_ANSWER=21",)
            ),
            Target(
                "core",
                "STATIC_LIBRARY",
                sources=("core/core.cpp",),
                includes=("core", "headers"),
                links=("hdr",),
                inherited=received,
            ),
            Target(
                "app",
                "EXECUTABLE",
                "app",
                ("app/main.cpp",),
                includes=("core", "headers"),
                links=("core",),
                inherited=received,
            ),
            Target(
                "tests",
                "EXECUTABLE",
                sources=("tests/all.cpp",),
                links=("core",),
                inherited=received,
            ),
        ],
    )
    assert findings.problems == []
    hdr, core, app = manifest.components
    assert (hdr.name, hdr.directory, hdr.include, hdr.uses) == ("hdr", "headers", "headers", ())
    assert hdr.settings.defines == ("HDR_ANSWER=21",)
    assert (core.directory, core.include, core.uses) == ("core", "core", ("hdr",))
    assert app.uses == ("core",)
    assert manifest.build.defines == ()


def test_header_only_library_alone(tmp_path):
    write(tmp_path, {"headers/demo/a.hpp": "#ifdef DEMO_X\n#endif\n", "tests/one.cpp": GTEST})
    manifest, findings = propose(
        tmp_path,
        [
            Target("demo", "INTERFACE_LIBRARY", includes=("headers",), definitions=("DEMO_X",)),
            Target(
                "one",
                "EXECUTABLE",
                sources=("tests/one.cpp",),
                includes=("headers",),
                links=("demo",),
                inherited=("-DDEMO_X",),
            ),
        ],
    )
    assert findings.problems == []
    assert manifest.layout.include == "headers"
    assert manifest.library.defines == ("DEMO_X",)


def test_what_interface_libraries_cannot_pass_on(tmp_path):
    write(tmp_path, {"headers/a.hpp": "", "lib/a.cpp": "", "src/main.cpp": ""})
    _, findings = propose(
        tmp_path,
        [
            Target("deps", "INTERFACE_LIBRARY", definitions=("USE_X",)),
            Target(
                "hdr",
                "INTERFACE_LIBRARY",
                includes=("headers",),
                flags=("-Wall",),
                unreadable=("$<$<CONFIG:Debug>:DBG>",),
            ),
            Target(
                "a",
                "STATIC_LIBRARY",
                sources=("lib/a.cpp",),
                includes=("headers",),
                links=("hdr", "deps"),
                inherited=("-DUSE_X", "-Wall"),
            ),
            Target("demo", "EXECUTABLE", "demo", ("src/main.cpp",), links=("a",)),
        ],
    )
    assert findings.problems == [
        "hdr passes on what cxy cannot read: $<$<CONFIG:Debug>:DBG>",
        "a is compiled with -Wall from hdr, but cxy passes a library's options on to nothing else",
        "deps passes on -DUSE_X, but has no headers in the project, so cxy has no library for "
        "them to come from",
    ]


def test_interface_libraries_from_the_listing(tmp_path):
    def project_path(text, base=tmp_path):
        path = (base / text).resolve()
        if not path.is_relative_to(tmp_path) or path.is_relative_to(build):
            return None
        return path.relative_to(tmp_path).as_posix()

    build = tmp_path / "build"

    def below(text):
        path = Path(text).resolve()
        return path.relative_to(build).as_posix() if path.is_relative_to(build) else None

    listing = [
        {
            "name": "hdr",
            "type": "INTERFACE_LIBRARY",
            "directory": str(tmp_path / "sub"),
            "links": ["fmt::fmt", "other"],
            "includes": [
                f"$<BUILD_INTERFACE:{tmp_path}/sub/include>",
                f"$<BUILD_INTERFACE:{build}/sub/include>",
                "$<INSTALL_INTERFACE:x>",
            ],
            "definitions": ["-DA=1", "$<$<CONFIG:Debug>:B>"],
            "options": [],
            "link_options": ["-pthread"],
        },
        {
            "name": "outside",
            "type": "INTERFACE_LIBRARY",
            "directory": "/elsewhere",
            "links": [],
            "includes": [],
            "definitions": [],
            "options": [],
            "link_options": [],
        },
        {"name": "core", "type": "STATIC_LIBRARY", "directory": str(tmp_path), "links": ["hdr"]},
    ]
    listing[0]["links"].append("OpenMP::OpenMP_CXX")
    listing[2]["links"].append("OpenMP::OpenMP_CXX")
    core, other, hdr = importing._with_interface_libraries(
        [Target("core", "STATIC_LIBRARY", links=("other",)), Target("other", "STATIC_LIBRARY")],
        listing,
        project_path,
        below,
    )
    assert core.links == ("other", "hdr") and other.links == ()
    assert (hdr.name, hdr.kind, hdr.includes) == ("hdr", "INTERFACE_LIBRARY", ("sub/include",))
    # Its include directory in the build tree, for configured headers.
    assert hdr.generated_includes == ("sub/include",)
    assert hdr.openmp and core.openmp and not other.openmp
    assert (hdr.definitions, hdr.link_flags, hdr.links) == (("A=1",), ("-pthread",), ("other",))
    assert hdr.unreadable == ()
    assert hdr.conditional == (('build_type = "Debug"', "defines", "B"),)


HEADER_ONLY_CMAKELISTS = """\
cmake_minimum_required(VERSION 3.17)
project(Answers VERSION 1.0.0 LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
find_package(Catch2 REQUIRED)
add_subdirectory(headers)
add_library(core STATIC core/core.cpp)
target_include_directories(core PUBLIC core)
target_link_libraries(core PUBLIC answers::hdr)
add_executable(app app/main.cpp)
target_link_libraries(app PRIVATE core)
include(CTest)
add_executable(all_tests tests/all.cpp)
target_link_libraries(all_tests PRIVATE core Catch2::Catch2WithMain)
"""

HEADER_ONLY_FILES = {
    "CMakeLists.txt": HEADER_ONLY_CMAKELISTS,
    "headers/CMakeLists.txt": "add_library(hdr INTERFACE)\n"
    "add_library(answers::hdr ALIAS hdr)\n"
    "target_include_directories(hdr INTERFACE\n"
    "  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}> $<INSTALL_INTERFACE:include>)\n"
    "target_compile_definitions(hdr INTERFACE HDR_ANSWER=21)\n",
    "headers/hdr/answer.hpp": "#pragma once\ninline int answer() { return HDR_ANSWER; }\n",
    "core/core.hpp": "#pragma once\nint doubled();\n",
    "core/core.cpp": '#include "core.hpp"\n#include <hdr/answer.hpp>\n'
    "int doubled() { return 2 * answer(); }\n",
    "app/main.cpp": '#include <cstdio>\n#include "core.hpp"\n'
    'int main() { std::printf("%d\\n", doubled()); }\n',
    "tests/all.cpp": "#include <catch2/catch_test_macros.hpp>\n"
    '#include <hdr/answer.hpp>\n#include "core.hpp"\n'
    'TEST_CASE("answers") { REQUIRE(answer() == 21); REQUIRE(doubled() == 42); }\n',
    "conanfile.txt": "[test_requires]\ncatch2/3.7.1\n",
}


@pytest.mark.e2e
def test_import_header_only_library(tmp_path):
    write(tmp_path, HEADER_ONLY_FILES)
    result = cxy("import", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    manifest = manifests.load(tmp_path / "cxy.toml")
    components = {c.where: c for c in manifest.components}
    assert set(components) == {"lib.hdr", "lib.core", "bin.app"}
    hdr, core = components["lib.hdr"], components["lib.core"]
    assert (hdr.directory, hdr.settings.defines) == ("headers", ("HDR_ANSWER=21",))
    assert (core.uses, components["bin.app"].uses) == (("hdr",), ("core",))
    run = cxy("run", cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == "42"
    test = cxy("test", cwd=tmp_path)
    assert test.returncode == 0, test.stdout + test.stderr


@pytest.mark.e2e
def test_import_update(tmp_path):
    write(tmp_path, HEADER_ONLY_FILES)
    assert cxy("import", cwd=tmp_path).returncode == 0
    assert (tmp_path / "cxy-import.json").is_file()
    manifest_path = tmp_path / "cxy.toml"

    # You change one setting, and the team another.
    with manifest_path.open("a") as file:
        file.write("\n[test]\nseparate = true  # mine\n")
    cmakelists = tmp_path / "CMakeLists.txt"
    cmakelists.write_text(
        HEADER_ONLY_CMAKELISTS + "target_compile_definitions(core PUBLIC CORE_FAST)\n"
    )
    built = cxy("build", cwd=tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    assert "CMakeLists.txt has changed since cxy.toml was imported" in built.stderr
    refused = cxy("import", cwd=tmp_path)
    assert refused.returncode == 1 and "--update" in refused.stderr

    before = manifest_path.read_text()
    dry = cxy("import", "--update", "--dry-run", cwd=tmp_path)
    assert dry.returncode == 0, dry.stderr
    assert 'lib.core.defines: (none) -> ["CORE_FAST"]' in dry.stderr
    assert manifest_path.read_text() == before

    updated = cxy("import", "--update", cwd=tmp_path)
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert "Updated lib.core.defines" in updated.stderr
    text = manifest_path.read_text()
    assert "separate = true  # mine" in text
    manifest = manifests.load(manifest_path)
    core = next(c for c in manifest.components if c.name == "core")
    assert core.settings.defines == ("CORE_FAST",) and manifest.test_separate
    built = cxy("build", cwd=tmp_path)
    assert built.returncode == 0 and "has changed" not in built.stderr

    # Both change the same setting.
    manifest_path.write_text(
        text.replace('defines = ["CORE_FAST"]', 'defines = ["CORE_FAST", "MINE"]')
    )
    cmakelists.write_text(
        HEADER_ONLY_CMAKELISTS + "target_compile_definitions(core PUBLIC CORE_FASTER)\n"
    )
    conflicted = cxy("import", "--update", cwd=tmp_path)
    assert conflicted.returncode == 1
    assert "lib.core.defines" in conflicted.stderr and "--resolve" in conflicted.stderr
    assert '["CORE_FAST", "MINE"]' in manifest_path.read_text()
    resolved = cxy("import", "--update", "--resolve", "upstream", cwd=tmp_path)
    assert resolved.returncode == 0, resolved.stdout + resolved.stderr
    core = next(c for c in manifests.load(manifest_path).components if c.name == "core")
    assert core.settings.defines == ("CORE_FASTER",)
    assert cxy("import", "--update", cwd=tmp_path).stderr.count("Up to date") == 1


def test_settings_under_conditions():
    listing = [
        {
            "name": "core",
            "type": "STATIC_LIBRARY",
            "directory": "/p",
            "links": [],
            "COMPILE_OPTIONS": [
                "-O1",
                "-g",
                "$<$<CXX_COMPILER_ID:GNU>:-Wall>",
                "$<$<CONFIG:Debug>:-g>",
                "$<$<CXX_COMPILER_ID:MSVC>:/W4",
                "/WX>",
            ],
            "COMPILE_DEFINITIONS": ["$<$<CONFIG:Debug>:TRACE>", "$<$<TARGET_EXISTS:x>:Y>"],
            "LINK_OPTIONS": [],
        }
    ]
    target = Target(
        "core", "STATIC_LIBRARY", flags=("-O1", "-g", "-Wall", "-g"), definitions=("TRACE",)
    )
    [core] = importing._with_conditions([target], listing)
    # The File API gave the values that hold here as if they always did. One that is also set
    # without a condition stays.
    assert (core.flags, core.definitions) == (("-O1", "-g", "-g"), ())
    assert core.conditional == (
        ('build_type = "Debug"', "defines", "TRACE"),
        ("gcc", "flags", "-Wall"),
        ('build_type = "Debug"', "flags", "-g"),
        ("msvc", "flags", "/W4"),
        ("msvc", "flags", "/WX"),
    )
    # Not one that the hook said whether it exists.
    assert core.unreadable == ("$<$<TARGET_EXISTS:x>:Y>",)


def test_settled_conditions():
    # CMake replaced ${MSVC} and ${USE_X} with their values before the hook saw them, and
    # settled whether gsl existed.
    platforms = importing._platforms(
        [
            "target_compile_definitions(core PRIVATE $<$<BOOL:${MSVC}>:_USE_MATH_DEFINES>)\n"
            "target_compile_options(core PRIVATE $<$<NOT:$<BOOL:${WIN32}>>:-fPIC>)\n"
            'set(X "$<$<BOOL:${USE_X}>:WITH_X>")\n'
        ]
    )
    listing = [
        {
            "name": "core",
            "type": "STATIC_LIBRARY",
            "directory": "/p",
            "links": [],
            "COMPILE_OPTIONS": ["$<$<NOT:$<BOOL:>>:-fPIC>"],
            "COMPILE_DEFINITIONS": [
                "$<$<BOOL:>:_USE_MATH_DEFINES>",
                "$<$<BOOL:ON>:WITH_X>",
                "$<$<TARGET_EXISTS:GSL::gsl>:HAVE_GSL>",
                "$<$<TARGET_EXISTS:none>:HAVE_NONE>",
            ],
            "LINK_OPTIONS": [],
            "exists": {"GSL::gsl": True, "none": False},
        }
    ]
    target = Target("core", "STATIC_LIBRARY", flags=("-fPIC",), definitions=("WITH_X", "HAVE_GSL"))
    [core] = importing._with_conditions([target], listing, platforms)
    assert core.unreadable == ()
    # The platform variables are tests of the platform again, and what CMake settled stays as
    # the File API gave it.
    assert core.conditional == (
        ("msvc", "defines", "_USE_MATH_DEFINES"),
        ("unix", "flags", "-fPIC"),
    )
    assert (core.flags, core.definitions) == ((), ("WITH_X", "HAVE_GSL"))
    assert core.settled == (
        ("$<$<BOOL:ON>:WITH_X>", True),
        ("$<$<TARGET_EXISTS:GSL::gsl>:HAVE_GSL>", True),
        ("$<$<TARGET_EXISTS:none>:HAVE_NONE>", False),
    )


def test_conditions_are_carried(tmp_path):
    write(
        tmp_path, {"include/a.hpp": "", "lib/a.cpp": "", "src/main.cpp": "", "tests/t.cpp": GTEST}
    )
    msvc = ("msvc", "flags", "/W4")
    manifest, findings = propose(
        tmp_path,
        [
            Target(
                "a",
                "STATIC_LIBRARY",
                sources=("lib/a.cpp",),
                includes=("include",),
                conditional=(msvc, ("linux", "link-flags", "-pthread")),
            ),
            Target(
                "demo",
                "EXECUTABLE",
                "demo",
                ("src/main.cpp",),
                conditional=(msvc, ("windows", "defines", "WINAPP")),
            ),
            Target(
                "tests",
                "EXECUTABLE",
                sources=("tests/t.cpp",),
                conditional=(msvc, ("gcc", "flags", "-g3")),
            ),
        ],
    )
    windows = manifest.resolve({"os": "Windows", "compiler": "msvc", "build_type": "Debug"})
    assert windows.build.flags == ("/W4",)
    assert windows.program.defines == ("WINAPP",)
    assert [c.text for c in manifest.when] == ["msvc", "windows"]
    problems = "\n".join(findings.problems)
    assert "a is linked with -pthread when linux, which cxy cannot set for it" in problems
    assert "tests is compiled with -g3 when gcc" in problems


GENEX_CMAKELISTS = """\
cmake_minimum_required(VERSION 3.17)
project(Demo VERSION 1.0 LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
add_compile_options($<$<CXX_COMPILER_ID:MSVC>:/W4> $<$<NOT:$<CXX_COMPILER_ID:MSVC>>:-Wall>)
add_executable(demo src/main.cpp)
target_compile_definitions(demo PRIVATE
  $<$<PLATFORM_ID:Windows>:ON_WINDOWS> $<$<NOT:$<PLATFORM_ID:Windows>>:ON_OTHER>)
"""

GENEX_FILES = {
    "CMakeLists.txt": GENEX_CMAKELISTS,
    "src/main.cpp": "#include <cstdio>\nint main() {\n"
    '#ifdef ON_WINDOWS\n    std::puts("windows");\n#endif\n'
    '#ifdef ON_OTHER\n    std::puts("other");\n#endif\n}\n',
    "conanfile.txt": "[requires]\n",
}


@pytest.mark.e2e
def test_import_generator_expressions(tmp_path):
    write(tmp_path, GENEX_FILES)
    result = cxy("import", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    manifest = manifests.load(tmp_path / "cxy.toml")
    windows = sys.platform == "win32"
    # Both branches are kept, not only the one that holds here.
    assert {c.text for c in manifest.when} == {"msvc", "not(msvc)", "windows", "unix"}
    assert manifest.build == manifests.Settings()
    on_windows = manifest.resolve({"os": "Windows", "compiler": "msvc", "build_type": "Debug"})
    assert on_windows.build.flags == ("/W4",) and on_windows.build.defines == ("ON_WINDOWS",)
    on_linux = manifest.resolve({"os": "Linux", "compiler": "gcc", "build_type": "Debug"})
    assert on_linux.build.flags == ("-Wall",) and on_linux.build.defines == ("ON_OTHER",)
    record = json.loads((tmp_path / "cxy-import.json").read_text())
    assert set(record["configuration"]) == {"os", "compiler"}
    assert (record["configuration"]["os"] == "Windows") == windows
    run = cxy("run", cwd=tmp_path)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == ("windows" if windows else "other")

    # A setting the team adds under a condition arrives with an update.
    (tmp_path / "CMakeLists.txt").write_text(
        GENEX_CMAKELISTS + "target_compile_definitions(demo PRIVATE $<$<CONFIG:Debug>:TRACE>)\n"
    )
    update = cxy("import", "--update", cwd=tmp_path)
    assert update.returncode == 0, update.stdout + update.stderr
    debug = manifests.load(tmp_path / "cxy.toml").resolve({"build_type": "Debug"})
    assert "TRACE" in debug.build.defines

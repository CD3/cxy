import ast
import json

import pytest

from cxy.core import cmake, conan, index, test_package
from cxy.core.conan import CMakeInfo
from cxy.core.errors import CxyError
from cxy.core.manifest import Kind, parse
from cxy.core.project import ComponentSources, Sources
from cxy.core.stamp import Stamp, write_if_changed
from cxy.core.testing import plan_programs

MANIFEST = parse("""
[package]
name = "app"
version = "1.0"
[dependencies]
fmt = { version = "11.0.2", force = true, options = { header_only = true } }
[dev-dependencies]
catch2 = "3.7.1"
[dependency-overrides]
zlib = "1.3.1"
""")


def programs_for(sources):
    return plan_programs(MANIFEST, sources, lambda _: set())


def test_conanfile_traits():
    text = conan.conanfile(MANIFEST)
    ast.parse(text)
    assert "self.requires('fmt/11.0.2', force=True)" in text
    assert "self.requires('zlib/1.3.1', override=True)" in text
    assert "self.test_requires('catch2/3.7.1')" in text
    assert "'fmt/*:header_only': True" in text


def test_graph_names():
    node = {
        "name": "libx",
        "context": "host",
        "cpp_info": {
            "root": {"properties": {"cmake_file_name": "LibX"}},
        },
    }
    graph = conan.read_graph(json.dumps({"graph": {"nodes": {"1": node}}}))
    assert graph["libx"] == CMakeInfo("LibX", "libx::libx")


def test_runtime_dirs(tmp_path):
    bin_dir = str(tmp_path / "p" / "bin")
    nodes = {
        "0": {"name": "use", "context": "host", "cpp_info": {"root": {"bindirs": ["bin"]}}},
        "1": {
            "name": "demo",
            "context": "host",
            "package_folder": str(tmp_path / "p"),
            "cpp_info": {"root": {"bindirs": [bin_dir]}, "core": {"bindirs": [bin_dir]}},
        },
        "2": {
            "name": "cmake",
            "context": "build",
            "package_folder": str(tmp_path / "c"),
            "cpp_info": {"root": {"bindirs": [str(tmp_path / "c" / "bin")]}},
        },
    }
    assert conan.runtime_dirs(json.dumps({"graph": {"nodes": nodes}})) == [bin_dir]


def test_cmake_app_objects_are_shared_with_tests():
    sources = Sources.default(
        MANIFEST,
        lib=("lib/a.cpp",),
        app=("src/b.cpp",),
        main="src/main.cpp",
        tests=("tests/t.cpp",),
    )
    text = cmake.cmakelists(
        MANIFEST,
        sources,
        {"fmt": CMakeInfo("fmt", "fmt::fmt")},
        programs=programs_for(sources),
        root="../..",
    )
    assert "add_library(app_app OBJECT" in text
    assert "target_link_libraries(app_lib PUBLIC fmt::fmt)" in text
    assert "target_link_libraries(app PRIVATE app_app app_lib)" in text
    assert "target_link_libraries(app_tests PRIVATE Catch2::Catch2WithMain app_app app_lib)" in text


def test_unit_tests_get_their_own_programs():
    sources = Sources.default(
        MANIFEST,
        lib=("lib/a.cpp",),
        unit_tests=("lib/a_b_test.cpp", "lib/a/b_test.cpp"),
        tests=("tests/x.cpp", "tests/y.cpp"),
    )
    programs = programs_for(sources)
    assert [p.target for p in programs] == [
        "app_lib_a_b_test",
        "app_lib_a_b_test_2",
        "app_tests",
    ]
    assert programs[-1].sources == ("tests/x.cpp", "tests/y.cpp")


def test_isolated_program_skips_the_library():
    sources = Sources.default(
        MANIFEST, lib=("lib/a.cpp", "lib/b.cpp"), unit_tests=("lib/a_test.cpp",)
    )
    isolated = {"lib/a_test.cpp": ["lib/a.cpp"]}
    text = cmake.cmakelists(
        MANIFEST, sources, {}, programs=programs_for(sources), isolated=isolated
    )
    program = text[text.index("add_executable(app_lib_a_test_isolated") :]
    assert "lib/a.cpp" in program
    assert "lib/b.cpp" not in program and "app_lib " not in program


def test_settings_reach_what_needs_them():
    manifest = parse(
        """
[package]
name = "app"
version = "1.0"
[dev-dependencies]
catch2 = "3.7.1"
[build]
flags = ["-Wall"]
[lib]
shared = true
defines = ['A="x"']
flags = ["-O2"]
[bin]
defines = ["B"]
flags = ["-O1"]
"""
    )
    sources = Sources.default(
        manifest,
        lib=("lib/a.cpp",),
        app=("src/b.cpp",),
        main="src/main.cpp",
        unit_tests=("lib/a_test.cpp",),
    )
    programs = plan_programs(manifest, sources, lambda _: set())
    isolated = {"lib/a_test.cpp": ["lib/a.cpp"]}
    text = cmake.cmakelists(manifest, sources, {}, programs=programs, root="..", isolated=isolated)
    assert 'add_compile_options(\n  "-Wall"\n)' in text
    assert "add_library(app_lib SHARED" in text
    assert "WINDOWS_EXPORT_ALL_SYMBOLS ON" in text
    assert 'target_compile_definitions(app_lib PUBLIC\n  "A=\\"x\\""\n)' in text
    assert 'target_compile_options(app_lib PRIVATE\n  "-O2"\n)' in text
    # The tests link the objects, so the program's definitions are public there.
    assert 'target_compile_definitions(app_app PUBLIC\n  "B"\n)' in text
    assert 'target_compile_options(app PRIVATE\n  "-O1"\n)' in text
    program = text[text.index("add_executable(app_lib_a_test_isolated") :]
    assert '"A=\\"x\\""\n    "B"\n' in program and '"-O2"\n    "-O1"\n' in program


@pytest.mark.parametrize("shared", [True, False])
def test_others_choose_whether_the_library_is_shared(shared):
    manifest = parse(
        f'[package]\nname = "app"\nversion = "1.0"\n[lib]\nshared = {str(shared).lower()}\n'
    )
    sources = Sources.default(manifest, lib=("lib/a.cpp",))
    managed = cmake.cmakelists(manifest, sources, {}, root="..")
    assert f"add_library(app_lib {'SHARED' if shared else 'STATIC'}" in managed
    assert "BUILD_SHARED_LIBS" not in managed

    exported = cmake.cmakelists(manifest, sources, {})
    default = "ON" if shared else "OFF"
    assert f'option(BUILD_SHARED_LIBS "Build shared libraries" {default})' in exported
    assert "add_library(app_lib\n" in exported
    recipe = conan.conanfile(manifest, standalone=True, shared=cmake.shared_default(sources))
    assert 'options = {"shared": [True, False]}' in recipe
    assert f"'shared': {shared}," in recipe
    assert "shared" not in conan.conanfile(manifest, standalone=True)
    assert "shared" not in conan.conanfile(manifest, shared=True)


@pytest.mark.parametrize(
    ("extra", "message"),
    [("[lib]\nshared = true\n", "lib.shared"), ('[lib]\nflags = ["-O2"]\n', "build.flags")],
)
def test_settings_need_library_sources(extra, message):
    manifest = parse(f'[package]\nname = "app"\nversion = "1.0"\n{extra}')
    with pytest.raises(CxyError, match=message):
        cmake.cmakelists(manifest, Sources.default(manifest, has_headers=True), {})


def test_standalone_files_do_not_depend_on_cxy():
    conanfile = conan.conanfile(MANIFEST, standalone=True)
    ast.parse(conanfile)
    assert 'check_min_cppstd(self, "20")' in conanfile
    cmakelists = cmake.cmakelists(MANIFEST, Sources.default(MANIFEST, lib=("lib/a.cpp",)), {})
    assert "cxy" not in conanfile + cmakelists
    assert "ROOT_DIR" not in cmakelists and "WIN32" not in cmakelists


def test_cmake_errors():
    with pytest.raises(CxyError, match="nothing to build"):
        cmake.cmakelists(
            MANIFEST,
            Sources.default(
                MANIFEST,
            ),
            {},
        )
    plain = parse('[package]\nname = "app"\nversion = "1"\n')
    with pytest.raises(CxyError, match="catch2"):
        plan_programs(
            plain, Sources.default(MANIFEST, lib=("lib/a.cpp",), tests=("t.cpp",)), lambda _: set()
        )


def test_quote():
    assert cmake.quote('a"${b}') == '"a\\"\\${b}"'


def test_stamp_and_write_if_changed(tmp_path):
    path = tmp_path / "out"
    assert write_if_changed(path, "x")
    assert not write_if_changed(path, "x")
    stamp = Stamp(tmp_path / "stamp", "input")
    assert not stamp.is_current()
    stamp.save()
    assert stamp.is_current(path)
    assert not stamp.is_current(tmp_path / "missing")
    assert not Stamp(tmp_path / "stamp", "changed").is_current()


def test_writes_line_endings_unchanged(tmp_path):
    path = tmp_path / "out"
    for text in ("a\nb\n", "a\r\nb\r\n"):
        assert write_if_changed(path, text)
        assert path.read_bytes() == text.encode()
        assert not write_if_changed(path, text)


def test_libraries_of_different_kinds():
    manifest = parse(
        """
[package]
name = "app"
version = "1.0"
[lib.core]
sources = "core"
[lib.text]
sources = "text"
uses = ["core"]
shared = true
[bin.tool]
main = "tool.cpp"
uses = ["core"]
"""
    )
    core, text, tool = manifest.components
    sources = Sources(
        (
            ComponentSources(core, ("core/a.cpp",)),
            ComponentSources(text, ("text/b.cpp",)),
            ComponentSources(tool, main="tool.cpp"),
        )
    )
    # Both forms name the kinds, since BUILD_SHARED_LIBS would make them alike.
    assert cmake.shared_default(sources) is None
    for root in (None, ".."):
        generated = cmake.cmakelists(manifest, sources, {}, root=root)
        assert "BUILD_SHARED_LIBS" not in generated
        assert "add_library(core_lib STATIC" in generated
        assert "OUTPUT_NAME core POSITION_INDEPENDENT_CODE ON" in generated
        assert "add_library(text_lib SHARED" in generated
        assert "target_link_libraries(text_lib PUBLIC core_lib)" in generated
        assert "target_link_libraries(tool PRIVATE core_lib)" in generated
    assert "shared" not in conan.conanfile(manifest, standalone=True, shared=None)


def test_missing_component_files():
    manifest = parse('[package]\nname = "app"\nversion = "1.0"\n[bin.tool]\nmain = "tool.cpp"\n')
    library, tool = manifest.components
    sources = Sources((ComponentSources(library, ("lib/a.cpp",)), ComponentSources(tool)))
    with pytest.raises(CxyError, match=r"bin\.tool: no tool\.cpp"):
        cmake.cmakelists(manifest, sources, {})


CONDITIONAL = """
[package]
name = "app"
version = "1.0"
[build]
defines = ["COMMON"]
[when.windows.build]
defines = ["NOMINMAX"]
[when.'any(gcc, clang, apple-clang)'.build]
flags = ["-Wall"]
[when.'build_type = "Debug"'.build]
defines = ["TRACE", "LIST=a,b;c", 'NAME="x>y"']
[when.msvc.lib]
defines = ["LIB_MSVC"]
flags = ["/W4"]
[when.windows.bin]
defines = ["WINDOWS_APP"]
[when.'all(unix, build_type = "Release")'.bin]
defines = ["FAST"]
flags = ["-O3"]
"""


def test_exported_conditions():
    manifest = parse(CONDITIONAL)
    sources = Sources.default(manifest, lib=("lib/a.cpp",), app=("src/b.cpp",), main="src/main.cpp")
    text = cmake.cmakelists(manifest, sources, {})
    assert (
        'add_compile_definitions(\n  "COMMON"\n)\n\n'
        'if(WIN32)\n  add_compile_definitions(\n    "NOMINMAX"\n  )\nendif()\n\n'
        'if(CMAKE_CXX_COMPILER_ID MATCHES "^(GNU|Clang|AppleClang)$")\n'
        '  add_compile_options(\n    "-Wall"\n  )\nendif()\n\n'
        "add_compile_definitions(\n"
        '  "$<$<CONFIG:Debug>:TRACE>"\n'
        '  "$<$<CONFIG:Debug>:LIST=a$<COMMA>b$<SEMICOLON>c>"\n'
        '  "$<$<CONFIG:Debug>:NAME=\\"x$<ANGLE-R>y\\">"\n'
        ")\n"
    ) in text
    assert (
        'if(CMAKE_CXX_COMPILER_ID STREQUAL "MSVC")\n'
        '  target_compile_definitions(app_lib PUBLIC\n    "LIB_MSVC"\n  )\n'
        '  target_compile_options(app_lib PRIVATE\n    "/W4"\n  )\n'
        "endif()\n"
    ) in text
    release = "$<AND:$<NOT:$<PLATFORM_ID:Windows>>,$<CONFIG:Release>>"
    # The program's definitions come with its objects, and its flags apply to both.
    assert (
        f'target_compile_definitions(app_app PUBLIC\n  "$<{release}:FAST>"\n)\n'
        f'target_compile_options(app_app PRIVATE\n  "$<{release}:-O3>"\n)\n'
    ) in text
    assert f'target_compile_options(app PRIVATE\n  "$<{release}:-O3>"\n)\n' in text
    assert "target_compile_definitions(app PRIVATE" not in text
    assert (
        'if(WIN32)\n  target_compile_definitions(app_app PUBLIC\n    "WINDOWS_APP"\n  )\nendif()\n'
    ) in text
    # The program itself gets no empty block for the definitions that its objects have.
    assert text.count("if(WIN32)") == 2


def test_managed_builds_resolve_conditions():
    manifest = parse(CONDITIONAL).resolve(
        {"os": "Windows", "compiler": "msvc", "build_type": "Debug"}
    )
    sources = Sources.default(manifest, lib=("lib/a.cpp",), main="src/main.cpp")
    text = cmake.cmakelists(manifest, sources, {}, root="..")
    assert "if(WIN32)" not in text and "COMPILER_ID" not in text and "$<" not in text
    assert '"COMMON"\n  "NOMINMAX"\n  "TRACE"\n' in text
    assert 'target_compile_options(app_lib PRIVATE\n  "/W4"\n)' in text


def test_conditional_flags_need_library_sources():
    manifest = parse('[package]\nname = "app"\nversion = "1.0"\n[when.msvc.lib]\nflags = ["/W4"]\n')
    with pytest.raises(CxyError, match=r"when\.msvc\.lib\.flags apply to library sources"):
        cmake.cmakelists(manifest, Sources.default(manifest, has_headers=True), {})


def test_link_settings():
    manifest = parse("""
[package]
name = "app"
version = "1.0"
[dev-dependencies]
catch2 = "3.7.1"
[build]
link-flags = ["-Wl,--as-needed"]
system-libs = ["m"]
[lib]
system-libs = ["dl"]
[bin]
link-flags = ["-static"]
system-libs = ["rt"]
[when.windows.lib]
system-libs = ["ws2_32"]
[when.msvc.bin]
link-flags = ["/SUBSYSTEM:CONSOLE"]
""")
    sources = Sources.default(
        manifest,
        lib=("lib/a.cpp",),
        app=("src/b.cpp",),
        main="src/main.cpp",
        unit_tests=("lib/a_test.cpp",),
    )
    text = cmake.cmakelists(manifest, sources, {})
    assert 'add_link_options(\n  "-Wl,--as-needed"\n)\nlink_libraries(\n  "m"\n)\n' in text
    assert 'target_link_libraries(app_lib PUBLIC\n  "dl"\n)\n' in text
    assert 'if(WIN32)\n  target_link_libraries(app_lib PUBLIC\n    "ws2_32"\n  )\nendif()' in text
    # The objects that tests link need the libraries, but not the program's link options.
    assert 'target_link_libraries(app_app PUBLIC\n  "rt"\n)\n' in text
    assert 'target_link_options(app PRIVATE\n  "-static"\n)\n' in text
    assert (
        'if(CMAKE_CXX_COMPILER_ID STREQUAL "MSVC")\n'
        '  target_link_options(app PRIVATE\n    "/SUBSYSTEM:CONSOLE"\n  )\nendif()'
    ) in text
    assert "target_link_options(app_app" not in text

    programs = plan_programs(manifest, sources, lambda _: set())
    isolated = {"lib/a_test.cpp": ["lib/a.cpp"]}
    managed = cmake.cmakelists(
        manifest.resolve({"os": "Linux"}),
        sources,
        {},
        programs=programs,
        root="..",
        isolated=isolated,
    )
    program = managed[managed.index("add_executable(app_lib_a_test_isolated") :]
    assert (
        'target_link_libraries(app_lib_a_test_isolated PRIVATE\n    "dl"\n    "rt"\n  )' in program
    )


CONDITIONAL_DEPENDENCIES = parse("""
[package]
name = "app"
version = "1.0"
[dependencies]
fmt = "11.0.2"
[dev-dependencies]
catch2 = "3.7.1"
[when.windows.dependencies]
wil = { version = "1.0.240803.1", options = { header_only = true } }
[when.unix.dependencies]
cli11 = { version = "2.5.0", force = true }
[when.linux.dev-dependencies]
rapidcheck = "1.0"
""")


def test_conditional_dependencies_in_the_conanfile():
    text = conan.conanfile(CONDITIONAL_DEPENDENCIES, standalone=True)
    assert "        'wil/*:header_only': True,\n" in text
    assert (
        "    def requirements(self):\n"
        "        self.requires('fmt/11.0.2')\n"
        "        if self.settings.os == 'Windows':\n"
        "            self.requires('wil/1.0.240803.1')\n"
        "        if not self.settings.os == 'Windows':\n"
        "            self.requires('cli11/2.5.0', force=True)\n"
    ) in text
    assert (
        "    def build_requirements(self):\n"
        "        self.test_requires('catch2/3.7.1')\n"
        "        if self.settings.os == 'Linux':\n"
        "            self.test_requires('rapidcheck/1.0')\n"
    ) in text
    ast.parse(text)
    managed = conan.conanfile(CONDITIONAL_DEPENDENCIES.resolve({"os": "Linux"}))
    assert "if " not in managed and "wil" not in managed
    assert "self.requires('cli11/2.5.0', force=True)" in managed


def test_conditional_dependencies_in_cmake():
    manifest = CONDITIONAL_DEPENDENCIES
    sources = Sources.default(manifest, lib=("lib/a.cpp",), tests=("tests/a.cpp",))
    graph = {
        "cli11": CMakeInfo("CLI11", "CLI11::CLI11"),
        "wil": CMakeInfo("wil", "WIL::WIL"),
        "catch2": CMakeInfo("Catch2", "Catch2::Catch2", frozenset({"Catch2::Catch2WithMain"})),
    }
    programs = plan_programs(manifest, sources, lambda _: {"catch2"})
    text = cmake.cmakelists(manifest, sources, graph, programs=programs)
    assert (
        "find_package(fmt REQUIRED CONFIG)\n"
        "if(WIN32)\n  find_package(wil REQUIRED CONFIG)\nendif()\n"
        "if(NOT WIN32)\n  find_package(CLI11 REQUIRED CONFIG)\nendif()\n"
    ) in text
    assert (
        "target_link_libraries(app_lib PUBLIC fmt::fmt $<$<PLATFORM_ID:Windows>:WIL::WIL> "
        "$<$<NOT:$<PLATFORM_ID:Windows>>:CLI11::CLI11>)"
    ) in text
    assert (
        '  if(CMAKE_SYSTEM_NAME STREQUAL "Linux")\n'
        "    find_package(rapidcheck REQUIRED CONFIG)\n  endif()\n"
    ) in text
    assert "$<$<PLATFORM_ID:Linux>:rapidcheck::rapidcheck>" in text


def test_conditional_kind_and_sources():
    manifest = parse("""
[package]
name = "app"
version = "1.0"
[lib.core]
sources = "core"
[lib.io]
sources = "io"
uses = ["core"]
[bin.tool]
sources = "tool"
uses = ["io"]
[when.unix.lib.io]
shared = true
extra-sources = ["io/posix"]
[when.'build_type = "Debug"'.bin.tool]
extra-sources = ["tool/debug"]
""")
    core, io, tool = manifest.components
    when_unix, when_debug = manifest.when
    sources = Sources(
        (
            ComponentSources(core, ("core/a.cpp",)),
            ComponentSources(io, ("io/b.cpp",), conditional=((when_unix, ("io/posix/c.cpp",)),)),
            ComponentSources(
                tool,
                ("tool/t.cpp",),
                "tool/main.cpp",
                conditional=((when_debug, ("tool/debug/d.cpp",)),),
            ),
        )
    )
    text = cmake.cmakelists(manifest, sources, {})
    assert "BUILD_SHARED_LIBS" not in text
    assert cmake.shared_default(sources, manifest) is None
    assert (
        "set(io_lib_kind STATIC)\n"
        "if(NOT WIN32)\n  set(io_lib_kind SHARED)\nendif()\n"
        'add_library(io_lib ${io_lib_kind}\n  "io/b.cpp"\n)\n'
        'if(NOT WIN32)\n  target_sources(io_lib PRIVATE\n    "io/posix/c.cpp"\n  )\nendif()\n'
        "set_target_properties(io_lib PROPERTIES OUTPUT_NAME io WINDOWS_EXPORT_ALL_SYMBOLS ON)\n"
    ) in text
    # What a library that may be shared links must be position-independent.
    assert "OUTPUT_NAME core POSITION_INDEPENDENT_CODE ON" in text
    assert 'target_sources(tool_app PRIVATE\n  "$<$<CONFIG:Debug>:tool/debug/d.cpp>"\n)' in text

    resolved = manifest.resolve({"os": "Linux", "build_type": "Release"})
    managed = cmake.cmakelists(resolved, sources.for_host({"os": "Linux"}), {}, root="..")
    assert (
        'add_library(io_lib SHARED\n  "${ROOT_DIR}/io/b.cpp"\n  "${ROOT_DIR}/io/posix/c.cpp"\n)'
        in managed
    )


def test_conditional_sources_need_others():
    manifest = parse(
        '[package]\nname = "app"\nversion = "1.0"\n[when.windows.lib]\nextra-sources = ["w"]\n'
    )
    library, program = manifest.components
    sources = Sources(
        (
            ComponentSources(
                library, (), has_headers=True, conditional=((manifest.when[0], ("w/a.cpp",)),)
            ),
            ComponentSources(program, (), "src/main.cpp"),
        )
    )
    with pytest.raises(CxyError, match=r"lib\.app needs sources of its own"):
        cmake.cmakelists(manifest, sources, {})
    shared = parse('[package]\nname = "app"\nversion = "1.0"\n[when.windows.lib]\nshared = true\n')
    with pytest.raises(CxyError, match=r"when\.windows\.lib\.shared needs library sources"):
        cmake.cmakelists(shared, Sources.default(shared, has_headers=True), {})


def test_install_rules():
    static = parse('[package]\nname = "app"\nversion = "1.0"\n')
    sources = Sources.default(static, lib=("lib/a.cpp",), main="src/main.cpp")
    text = cmake.cmakelists(static, sources, {}, root="..")
    assert "include(GNUInstallDirs)\n" in text
    assert (
        "install(TARGETS app\n  RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR} COMPONENT runtime\n)\n"
    ) in text
    assert "install(TARGETS app_lib\n" in text
    assert "ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR} COMPONENT development\n" in text
    # Only shared libraries need finding when installed.
    assert "CMAKE_INSTALL_RPATH" not in text
    shared = parse('[package]\nname = "app"\nversion = "1.0"\n[lib]\nshared = true\n')
    managed = cmake.cmakelists(shared, Sources.default(shared, lib=("lib/a.cpp",)), {}, root="..")
    assert 'set(CMAKE_INSTALL_RPATH "$ORIGIN/../${CMAKE_INSTALL_LIBDIR}")' in managed
    assert managed.index("CMAKE_INSTALL_RPATH") < managed.index("add_library(app_lib")
    # Others may choose shared libraries in an exported project.
    exported = cmake.cmakelists(static, sources, {})
    assert "BUILD_SHARED_LIBS" in exported and "CMAKE_INSTALL_RPATH" in exported
    # A library's headers are installed for development, a header-only one's too.
    header_only = cmake.cmakelists(static, Sources.default(static, has_headers=True), {})
    assert "install(TARGETS" not in header_only
    assert (
        'install(DIRECTORY "include/"\n'
        "  DESTINATION ${CMAKE_INSTALL_INCLUDEDIR} COMPONENT development\n"
        "  FILES_MATCHING\n"
        '  PATTERN "*.h"\n'
    ) in header_only
    # Not a directory without headers, which may not exist.
    assert "install(DIRECTORY" not in text


def test_configured_headers_are_installed():
    sources = Sources.default(CONFIGURED, lib=("lib/a.cpp",))
    text = cmake.cmakelists(CONFIGURED, sources, {})
    assert 'install(DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/configured/app_lib/"' in text


CONFIGURED = parse("""
[package]
name = "app"
version = "1.0"
[dev-dependencies]
catch2 = "3.7.1"
[configure.values]
PROJECT_NAME = "Demo"
PATTERN = "${HOME}"
[when.windows.configure.values]
DIR = "C:/"
[configure.files.template]
input = "cmake/version.h.in"
output = "version.h"
[configure.files.version]
from = "template"
output = "app/version.h"
into = "lib"
substitute = "all"
escape-quotes = true
[configure.files.main]
input = "src/info.h.in"
output = "info.h"
into = "bin"
substitute = "none"
""")


def test_configured_files():
    sources = Sources.default(
        CONFIGURED,
        lib=("lib/a.cpp",),
        app=("src/b.cpp",),
        main="src/main.cpp",
        unit_tests=("lib/a_test.cpp",),
    )
    programs = plan_programs(CONFIGURED, sources, lambda _: {"catch2"})
    managed = cmake.cmakelists(
        CONFIGURED.resolve({"os": "Linux"}),
        sources,
        {},
        programs=programs,
        root="..",
        isolated={"lib/a_test.cpp": ["lib/a.cpp"]},
    )
    binary = "${CMAKE_CURRENT_BINARY_DIR}/configured"
    # The values are local to a function, so PROJECT_NAME changes nothing else.
    assert (
        "function(cxy_configure_files)\n"
        "  # cmake-lint: disable=C0103\n"
        '  set(CXY_VERSION "1.0")\n'
        '  set(PROJECT_NAME "Demo")\n'
        '  set(PATTERN "\\${HOME}")\n'
        "  configure_file(\n"
        '    "${ROOT_DIR}/cmake/version.h.in"\n'
        f'    "{binary}/_steps/template/version.h"\n'
        "    @ONLY\n"
        "  )\n"
        "  configure_file(\n"
        f'    "{binary}/_steps/template/version.h"\n'
        f'    "{binary}/app_lib/app/version.h"\n'
        "    ESCAPE_QUOTES\n"
        "  )\n"
        "  configure_file(\n"
        '    "${ROOT_DIR}/src/info.h.in"\n'
        f'    "{binary}/app/info.h"\n'
        "    COPYONLY\n"
        "  )\n"
        "endfunction()\n"
        "cxy_configure_files()\n"
    ) in managed
    assert "set(DIR" not in managed
    assert "project(app VERSION 1.0 LANGUAGES CXX)" in managed
    assert managed.index("cxy_configure_files()") < managed.index("add_library(app_lib")
    assert f'target_include_directories(app_lib PUBLIC "{binary}/app_lib")' in managed
    # Tests that link the program's objects see its configured headers too.
    assert f'target_include_directories(app_app PUBLIC "{binary}/app")' in managed
    assert f'target_include_directories(app PRIVATE "{binary}/app")' in managed
    isolated = managed[managed.index("add_executable(app_lib_a_test_isolated") :]
    assert f'"{binary}/app_lib"' in isolated and f'"{binary}/app"' in isolated

    exported = cmake.cmakelists(CONFIGURED, sources, {}, programs=programs)
    assert '    "cmake/version.h.in"\n' in exported
    assert '  if(WIN32)\n    set(DIR "C:/")\n  endif()\n' in exported


def test_configured_header_only_library():
    manifest = parse(
        '[package]\nname = "app"\nversion = "1.0"\n'
        '[configure.files.c]\ninput = "c.h.in"\noutput = "c.h"\ninto = "lib"\n'
    )
    text = cmake.cmakelists(manifest, Sources.default(manifest, has_headers=True), {})
    directory = '"${CMAKE_CURRENT_BINARY_DIR}/configured/app_lib"'
    assert f"target_include_directories(app_lib INTERFACE {directory})" in text


def test_program_include():
    manifest = parse(
        '[package]\nname = "app"\nversion = "1.0"\n'
        '[bin.app]\nsources = "src"\ninclude = "src/include"\n'
    )
    sources = Sources.default(manifest, lib=("lib/a.cpp",), app=("src/b.cpp",), main="src/main.cpp")
    text = cmake.cmakelists(manifest, sources, {})
    # Tests that link the program's objects find its headers too.
    assert 'target_include_directories(app_app PUBLIC "src/include")' in text
    assert 'target_include_directories(app PRIVATE "src/include")' in text


def test_gnu_dialect():
    for std, extensions in (("20", "OFF"), ('"gnu20"', "ON")):
        manifest = parse(f'[package]\nname = "app"\nversion = "1.0"\nstd = {std}\n')
        text = cmake.cmakelists(manifest, Sources.default(manifest, main="src/main.cpp"), {})
        assert "set(CMAKE_CXX_STANDARD 20)" in text
        assert f"set(CMAKE_CXX_EXTENSIONS {extensions})" in text


def test_openmp():
    library = parse('[package]\nname = "app"\nversion = "1.0"\n[lib]\nopenmp = true\n')
    sources = Sources.default(library, lib=("lib/a.cpp",), main="src/main.cpp")
    text = cmake.cmakelists(library, sources, {})
    assert "find_package(OpenMP REQUIRED COMPONENTS CXX)" in text
    # A library passes it on, as OpenMP::OpenMP_CXX does in CMake.
    assert 'target_link_libraries(app_lib PUBLIC\n  "OpenMP::OpenMP_CXX"\n)' in text
    assert text.index("find_package(OpenMP") < text.index("add_library(app_lib")

    everything = parse(
        '[package]\nname = "app"\nversion = "1.0"\n'
        "[when.'any(gcc, clang)'.build]\nopenmp = true\n"
    )
    text = cmake.cmakelists(everything, Sources.default(everything, main="src/main.cpp"), {})
    # Found only where it is used, since Apple's Clang has no OpenMP of its own.
    found = text.index("  find_package(OpenMP REQUIRED COMPONENTS CXX)")
    assert text.rfind("if(", 0, found) > text.rfind("endif()", 0, found)
    assert '  link_libraries(\n    "OpenMP::OpenMP_CXX"\n  )' in text

    none = parse('[package]\nname = "app"\nversion = "1.0"\n')
    assert "OpenMP" not in cmake.cmakelists(none, Sources.default(none, main="src/main.cpp"), {})


PACKAGED = parse("""
[package]
name = "demo"
version = "1.4.0"
[dependencies]
fmt = "11.0.2"
[dev-dependencies]
catch2 = "3.7.1"
[configure.files.version]
input = "cmake/version.h.in"
output = "demo/version.h"
into = "lib.core"
[lib.core]
sources = "src/core"
include = "include"
shared = true
defines = ["CORE"]
[lib.io]
sources = "src/io"
uses = ["core"]
openmp = true
[lib.util]
sources = "src/util"
[bin.tool]
sources = "apps/tool"
[when.windows.lib.core]
system-libs = ["ws2_32"]
[when.linux.dependencies]
zlib = "1.3.1"
""")


def packaged_sources(manifest, compiled=("core", "io")):
    found = []
    for component in manifest.components:
        if component.kind is Kind.LIBRARY:
            files = (f"{component.directory}/a.cpp",) if component.name in compiled else ()
            found.append(ComponentSources(component, files, has_headers=True))
        else:
            found.append(ComponentSources(component, main=f"{component.directory}/main.cpp"))
    return Sources(tuple(found), tests=("tests/a_test.cpp",))


def test_package_recipe():
    sources = packaged_sources(PACKAGED)
    recipe = conan.conanfile(PACKAGED, standalone=True, sources=sources)
    ast.parse(recipe)
    # A shared library and a static one: no shared option to choose both.
    assert "package_type = 'unknown'" in recipe and "fPIC" not in recipe
    assert (
        "exports_sources = 'CMakeLists.txt', 'src/core/*', 'include/*', 'src/io/*', "
        "'src/util/*', 'apps/tool/*', 'tests/*', 'cmake/version.h.in'"
    ) in recipe
    # Those who use a library see its dependencies' headers, as cxy links them publicly.
    assert "self.requires('fmt/11.0.2', transitive_headers=True)" in recipe
    assert "self.test_requires('catch2/3.7.1')" in recipe
    assert "        cmake.install()\n" in recipe
    # A component for each library, which links what it uses, or the dependencies.
    assert (
        "        component = self.cpp_info.components['core']\n"
        "        component.set_property(\"cmake_target_name\", 'demo::core')\n"
        "        component.libs = ['core']\n"
        "        component.requires = ['fmt::fmt']\n"
        "        if self.settings.os == 'Linux':\n"
        "            component.requires += ['zlib::zlib']\n"
        "        component.defines += ['CORE']\n"
        "        if self.settings.os == 'Windows':\n"
        "            component.system_libs += ['ws2_32']\n"
    ) in recipe
    assert "        component.requires = ['core']\n" in recipe
    assert "component.cxxflags.append(flag)" in recipe
    # A header-only library has no library files.
    assert (
        "        component = self.cpp_info.components['util']\n"
        "        component.set_property(\"cmake_target_name\", 'demo::util')\n"
        "        component.libdirs = []\n"
        "        component.bindirs = []\n"
    ) in recipe
    # Only a standalone recipe with the sources packages the project.
    assert "package_info" not in conan.conanfile(PACKAGED, standalone=True)
    assert "package_info" not in conan.conanfile(PACKAGED, sources=sources)


def test_package_kinds():
    static = parse('[package]\nname = "app"\nversion = "1.0"\n')
    sources = Sources.default(static, lib=("lib/a.cpp",), main="src/main.cpp")
    recipe = conan.conanfile(
        static, standalone=True, shared=cmake.shared_default(sources), sources=sources
    )
    ast.parse(recipe)
    assert "package_type = 'library'" in recipe
    assert 'options = {"shared": [True, False], "fPIC": [True, False]}' in recipe
    assert "'fPIC': True," in recipe and "def config_options(self):" in recipe
    # One library needs no components.
    assert "        self.cpp_info.libs = ['app']\n" in recipe and "components" not in recipe

    header_only = Sources.default(static, has_headers=True)
    recipe = conan.conanfile(static, standalone=True, sources=header_only)
    assert "package_type = 'header-library'" in recipe
    assert "    def package_id(self):\n        self.info.clear()\n" in recipe

    program = Sources.default(static, main="src/main.cpp")
    recipe = conan.conanfile(static, standalone=True, sources=program)
    assert "package_type = 'application'" in recipe
    assert "self.cpp_info.includedirs = []" in recipe


DESCRIBED = parse("""
[package]
name = "my-lib"
version = "2.0.0"
description = "A library"
license = "MIT"
homepage = "https://example.com"
repository = "https://github.com/me/my-lib"
topics = ["maths", "fast"]
[dependencies]
fmt = "11.0.2"
[dev-dependencies]
catch2 = "3.7.1"
""")


def test_recipe_metadata_and_licenses():
    sources = Sources.default(DESCRIBED, lib=("lib/a.cpp",), tests=("tests/a.cpp",))
    recipe = conan.conanfile(DESCRIBED, standalone=True, sources=sources, licenses=["LICENSE"])
    ast.parse(recipe)
    assert "    description = 'A library'\n    license = 'MIT'\n" in recipe
    # Without an index, the recipe's own URL is the repository's.
    assert "    url = 'https://github.com/me/my-lib'\n" in recipe
    assert "    homepage = 'https://example.com'\n" in recipe
    assert "    topics = ('maths', 'fast')\n" in recipe
    assert "'LICENSE'" in recipe.split("exports_sources = ")[1].splitlines()[0]
    assert "        copy(self, 'LICENSE', self.source_folder, licenses)\n" in recipe
    assert recipe.startswith("import os\n")


def test_index_recipe():
    sources = Sources.default(DESCRIBED, lib=("lib/a.cpp",), tests=("tests/a.cpp",))
    recipe = conan.conanfile(
        DESCRIBED,
        standalone=True,
        shared=cmake.shared_default(sources),
        sources=sources,
        licenses=["LICENSE"],
        index=conan.Index(),
    )
    ast.parse(recipe)
    assert "class MyLibConan(ConanFile):" in recipe
    assert 'required_conan_version = ">=2.0"' in recipe
    # The index gives the version, and conandata.yml the sources.
    assert "    version =" not in recipe and "exports_sources" not in recipe
    assert f"    url = {conan.CONAN_CENTER_INDEX!r}\n" in recipe
    assert (
        '        get(self, **self.conan_data["sources"][self.version], strip_root=True)\n' in recipe
    )
    assert '            os.path.join(self.recipe_folder, "cmake", str(self.version)),\n' in recipe
    assert "apply_conandata_patches(self)" in recipe and "export_conandata_patches(self)" in recipe
    assert 'cmake_layout(self, src_folder="src")' in recipe
    # No tests are built.
    assert "catch2" not in recipe and "test_requires" not in recipe
    assert "self.requires('fmt/11.0.2', transitive_headers=True)" in recipe

    upstream = conan.conanfile(
        DESCRIBED, standalone=True, sources=sources, index=conan.Index(upstream_cmake=True)
    )
    ast.parse(upstream)
    assert "CMakeLists.txt" not in upstream
    assert "export_conandata_patches(self)" in upstream


def test_test_package(tmp_path):
    for name in ("include/a/a.hpp", "include/core/core.hpp", "include/core/detail/x.hpp"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    (tmp_path / "src/io").mkdir(parents=True)
    (tmp_path / "src/io/io.hpp").write_text("")
    sources = packaged_sources(PACKAGED)
    headers = test_package.headers(tmp_path, PACKAGED, sources)
    # The header named after the library, and none for one whose headers are missing.
    assert headers == {"core": "core/core.hpp", "io": "io.hpp"}
    files = test_package.files(PACKAGED, sources, headers)
    assert set(files) == {
        "test_package/conanfile.py",
        "test_package/CMakeLists.txt",
        "test_package/test_package.cpp",
    }
    ast.parse(files["test_package/conanfile.py"])
    assert "find_package(demo REQUIRED CONFIG)" in files["test_package/CMakeLists.txt"]
    assert (
        "target_link_libraries(test_package PRIVATE demo::core demo::io demo::util)"
        in files["test_package/CMakeLists.txt"]
    )
    assert files["test_package/test_package.cpp"].startswith(
        "#include <core/core.hpp>\n#include <io.hpp>\n\nint main"
    )

    single = parse('[package]\nname = "app"\nversion = "1.0"\nstd = 17\n')
    library = Sources.default(single, lib=("lib/a.cpp",))
    text = test_package.files(single, library, {})["test_package/CMakeLists.txt"]
    assert "PRIVATE app::app)" in text and "cxx_std_17" in text
    # A package of programs alone has no test.
    assert test_package.files(single, Sources.default(single, main="src/main.cpp"), {}) == {}


def test_index_files():
    config = index.config(None, "1.10", "all")
    assert config == 'versions:\n  "1.10":\n    folder: all\n'
    config = index.config(config, "2.0.0", "2.x")
    # The newest first, and versions that YAML would read as numbers stay strings.
    assert config.index('"2.0.0"') < config.index('"1.10"') and 'folder: "2.x"' in config
    assert index.folder_versions(config, "all") == ["1.10"]
    data = index.conandata(
        'sources:\n  "1.0":\n    url: "a"\n    sha256: "b"\npatches:\n  "1.0":\n'
        '    - patch_file: "patches/fix.patch"\n',
        "1.1",
        "https://example.com/1.1.tar.gz",
        "c",
    )
    assert '  "1.1":\n    url: "https://example.com/1.1.tar.gz"\n    sha256: c\n' in data
    assert 'patch_file: "patches/fix.patch"' in data
    with pytest.raises(CxyError, match="mapping"):
        index.config("- a\n", "1.0", "all")

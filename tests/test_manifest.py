import pytest

from cxy.core import pipeline
from cxy.core.errors import CxyError
from cxy.core.manifest import parse

PACKAGE = '[package]\nname = "app"\nversion = "1.0"\n'


def test_dependencies_and_overrides():
    manifest = parse(
        PACKAGE
        + """
[dependencies]
fmt = "11.0.2"
boost = { version = "1.86.0", options = { shared = false }, force = true }
[dependency-overrides]
zlib = "1.3.1"
"""
    )
    fmt, boost = manifest.dependencies
    assert fmt.ref == "fmt/11.0.2"
    assert boost.force and boost.options == {"shared": False}
    assert manifest.overrides == {"zlib": "1.3.1"}


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("[depndencies]\n", "unknown key"),
        ('[dependencies]\nfmt = "1"\n[dependency-overrides]\nfmt = "2"\n', "force = true"),
        ('[dependencies]\nfmt = "1"\n[dev-dependencies]\nfmt = "1"\n', "both"),
        ('[layout]\nlib = "../lib"\n', "inside the project"),
        ('[layout]\nbuild = "."\n', "cannot be the project"),
        ('[layout]\nbuild = "src"\n', "cannot be inside"),
        ("[dependencies]\nfmt = 1\n", "version string"),
        ('[build]\ndefines = ["1X"]\n', "NAME or NAME=value"),
        ('[build]\ndefines = "X"\n', "list of strings"),
        ('[lib]\nflags = ["-DX"]\n', "lib.defines"),
        ('[bin]\nflags = ["/DX"]\n', "bin.defines"),
        ("[bin]\nshared = true\n", "unknown key 'shared'"),
        ('[lib]\nshared = "yes"\n', "true or false"),
        ("[lib.core]\n", "lib.core.sources is required"),
        ('[lib]\nshared = true\n[lib.core]\nsources = "core"\n', "not both"),
        ('[lib.Core]\nsources = "core"\n', "invalid name lib.Core"),
        ('[lib.core]\nsources = "core"\nuses = ["io"]\n', "no library called 'io'"),
        ('[lib.core]\nsources = "core"\nuses = ["core"]\n', "cannot use itself"),
        (
            '[lib.a]\nsources = "a"\nuses = ["b"]\n[lib.b]\nsources = "b"\nuses = ["a"]\n',
            "cycle: a -> b -> a",
        ),
        ('[lib.a]\nsources = "src"\n[lib.b]\nsources = "src"\n', "same sources directory"),
        ('[lib.x]\nsources = "x"\n[bin.x_lib]\nmain = "x.cpp"\n', "target x_lib"),
        ("[bin.tool]\n", "needs main"),
        ('[bin.tool]\nmain = "tool.hpp"\n', "must be a C"),
        ('[bin.tool]\nmain = "tool.cpp"\nuses = ["nope"]\n', "no library called 'nope'"),
        ('[lib.core]\nsources = "build/core"\n', "inside layout.build"),
    ],
)
def test_errors(extra, message):
    with pytest.raises(CxyError, match=message):
        parse(PACKAGE + extra)


def test_components():
    manifest = parse(
        PACKAGE
        + """
[lib.core]
sources = "src/core"
[lib.io]
sources = "src/io"
include = "include"
uses = ["core"]
shared = true
[bin.scatter]
sources = "apps/scatter"
defines = ["X"]
[bin.convert]
main = "apps/convert.cpp"
uses = ["io"]
"""
    )
    core, io, scatter, convert = manifest.components
    assert (core.directory, core.include, core.uses) == ("src/core", "src/core", ())
    assert (io.include, io.uses, io.shared) == ("include", ("core",), True)
    assert (scatter.main, scatter.uses) == ("apps/scatter/main", ("core", "io"))
    assert scatter.settings.defines == ("X",)
    assert (convert.directory, convert.main, convert.uses) == (None, "apps/convert.cpp", ("io",))
    assert manifest.include_directories == (
        "src/core",
        "include",
        "src/core",
        "src/io",
        "apps/scatter",
    )


def test_named_programs_keep_the_default_library():
    manifest = parse(PACKAGE + '[bin.tool]\nmain = "tools/tool.cpp"\n')
    library, tool = manifest.components
    assert (library.name, library.directory, library.include) == ("app", "lib", "include")
    assert tool.uses == ("app",)


def test_settings():
    manifest = parse(
        PACKAGE
        + """
[build]
defines = ["X", 'Y="a b"']
[lib]
shared = true
flags = ["-O2"]
[bin]
defines = ["Z=1"]
"""
    )
    library, program = manifest.components
    assert manifest.build.defines == ("X", 'Y="a b"')
    assert library.shared and library.settings.flags == ("-O2",)
    assert program.settings.defines == ("Z=1",) and not program.shared


@pytest.mark.parametrize("name", ["test", "My App", "1app", "a;b"])
def test_invalid_names(name):
    with pytest.raises(CxyError, match="invalid package name"):
        parse(f'[package]\nname = "{name}"\nversion = "1"\n')


WHEN = """
[build]
defines = ["COMMON"]
flags = ["-g"]
[lib.core]
sources = "core"
defines = ["CORE"]
[bin.app]
main = "app.cpp"
[when.windows.build]
defines = ["NOMINMAX", "COMMON"]
[when.msvc.build]
flags = ["/W4"]
[when.'any(gcc, clang)'.build]
flags = ["-Wall", "-g"]
[when.'all(windows, msvc)'.lib.core]
defines = ["CORE_WINAPI"]
[when.linux.bin.app]
flags = ["-pthread"]
"""


def test_conditional_settings():
    manifest = parse(PACKAGE + WHEN)
    assert [c.where for c in manifest.when] == [
        "when.windows",
        "when.msvc",
        "when.'any(gcc, clang)'",
        "when.'all(windows, msvc)'",
        "when.linux",
    ]
    windows = manifest.resolve({"os": "Windows", "compiler": "msvc", "build_type": "Debug"})
    assert windows.when == ()
    assert windows.build.defines == ("COMMON", "NOMINMAX")
    assert windows.build.flags == ("-g", "/W4")
    assert windows.libraries[0].settings.defines == ("CORE", "CORE_WINAPI")
    assert windows.programs[0].settings.flags == ()
    linux = manifest.resolve({"os": "Linux", "compiler": "gcc", "build_type": "Debug"})
    # Repeated flags are kept, since some must be.
    assert linux.build.flags == ("-g", "-Wall", "-g")
    assert linux.libraries[0].settings.defines == ("CORE",)
    assert linux.programs[0].settings.flags == ("-pthread",)

    [core, app] = manifest.components
    assert [(c.where, s.defines) for c, s in manifest.conditional(core)] == [
        ("when.'all(windows, msvc)'", ("CORE_WINAPI",))
    ]
    assert [c.where for c, _ in manifest.conditional(app)] == ["when.linux"]


def test_conditional_settings_of_the_layout():
    text = PACKAGE + '[when.windows.lib]\ndefines = ["A"]\n[when.windows.bin]\nflags = ["/W4"]\n'
    manifest = parse(text)
    resolved = manifest.resolve({"os": "Windows"})
    [library, program] = resolved.components
    assert library.settings.defines == ("A",) and program.settings.flags == ("/W4",)
    [library, program] = manifest.components
    assert [s.defines for _, s in manifest.conditional(library)] == [("A",)]
    assert [s.flags for _, s in manifest.conditional(program)] == [("/W4",)]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("[when]\nwindows = 1\n", "when.windows must be a table"),
        ("[when.windows]\nflags = []\n", "unknown key 'flags' in \\[when.windows\\]"),
        ("[when.windos.build]\n", "did you mean 'windows'"),
        ("[when.windows.build]\nshared = true\n", "unknown key 'shared'"),
        ('[when.windows.build]\ndefines = ["-DX"]\n', "not NAME or NAME=value"),
        ('[when.windows.lib.core]\ndefines = ["X"]\n', "there is no \\[lib.core\\]"),
        (
            '[lib.core]\nsources = "core"\n[when.windows.lib]\ndefines = ["X"]\n',
            "use \\[when.windows.lib.NAME\\]",
        ),
        (
            '[lib.core]\nsources = "core"\n[when.windows.lib.core]\nuses = ["core"]\n',
            "unknown key 'uses' in \\[when.windows.lib.core\\]",
        ),
        ("[when.'all(windows, linux)'.build]\n", "when.'all\\(windows, linux\\)'.*never be true"),
    ],
)
def test_conditional_errors(extra, message):
    with pytest.raises(CxyError, match=message):
        parse(PACKAGE + extra)


def test_link_settings():
    manifest = parse(
        PACKAGE
        + '[build]\nlink-flags = ["-Wl,--as-needed"]\nsystem-libs = ["m", "m"]\n'
        + '[lib]\nsystem-libs = ["dl"]\n[bin]\nlink-flags = ["-static"]\n'
        + '[when.windows.lib]\nsystem-libs = ["ws2_32"]\n'
    )
    assert manifest.build.link_flags == ("-Wl,--as-needed",)
    assert manifest.build.system_libs == ("m",)
    library, program = manifest.resolve({"os": "Windows"}).components
    assert library.settings.system_libs == ("dl", "ws2_32")
    assert program.settings.link_flags == ("-static",)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('[lib]\nlink-flags = ["-s"]\n', "only programs have their own link options"),
        ('[lib.a]\nsources = "a"\nlink-flags = ["-s"]\n', "lib.a.link-flags: only programs"),
        ('[when.linux.lib]\nlink-flags = ["-s"]\n', "when.linux.lib.link-flags: only programs"),
        (
            '[build]\nlink-flags = ["-lws2_32"]\n',
            "put '-lws2_32' in build.system-libs, as 'ws2_32'",
        ),
        ('[bin]\nlink-flags = ["ws2_32.lib"]\n', "in bin.system-libs, as 'ws2_32'"),
        ('[build]\nsystem-libs = ["-ldl"]\n', "write '-ldl' as 'dl'"),
        ('[build]\nsystem-libs = ["bcrypt.lib"]\n', "write 'bcrypt.lib' as 'bcrypt'"),
        ('[build]\nsystem-libs = ["-framework Cocoa"]\n', "not the name of a library"),
    ],
)
def test_link_setting_errors(extra, message):
    with pytest.raises(CxyError, match=message):
        parse(PACKAGE + extra)


def test_conditional_dependencies():
    manifest = parse(
        PACKAGE
        + '[dependencies]\nfmt = "11.0.2"\n'
        + '[when.windows.dependencies]\nwil = { version = "1.0", options = { x = true } }\n'
        + '[when.unix.dependencies]\nwil = "2.0"\n'
        + '[when.linux.dev-dependencies]\nrapidcheck = "1.0"\n'
    )
    windows = manifest.resolve({"os": "Windows", "compiler": "msvc"})
    assert [d.ref for d in windows.dependencies] == ["fmt/11.0.2", "wil/1.0"]
    assert windows.dev_dependencies == ()
    assert windows.declared is manifest
    assert windows.resolve({}).declared is manifest
    linux = manifest.resolve({"os": "Linux", "compiler": "gcc"})
    assert [d.ref for d in linux.dependencies] == ["fmt/11.0.2", "wil/2.0"]
    assert [d.ref for d in linux.dev_dependencies] == ["rapidcheck/1.0"]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (
            '[dependencies]\nwil = "1"\n[when.windows.dependencies]\nwil = "1"\n',
            "when.windows.dependencies.wil: wil is also in \\[dependencies\\]",
        ),
        (
            '[dependency-overrides]\nwil = "1"\n[when.windows.dependencies]\nwil = "1"\n',
            "also in \\[dependency-overrides\\]",
        ),
        (
            '[when.windows.dependencies]\nwil = "1"\n[when.msvc.dev-dependencies]\nwil = "1"\n',
            "also in \\[when.windows\\], and both can apply",
        ),
        (
            '[when.\'build_type = "Debug"\'.dependencies]\nwil = "1"\n',
            "cannot depend on the build type",
        ),
        ('[when.windows.dev-dependencies]\ncatch2 = "3.7.1"\n', "a test framework must be"),
        ("[when.windows.dependencies]\nwil = 1\n", "when.windows.dependencies.wil must be"),
    ],
)
def test_conditional_dependency_errors(extra, message):
    with pytest.raises(CxyError, match=message):
        parse(PACKAGE + extra)


def test_conditional_kind_and_sources():
    manifest = parse(
        PACKAGE
        + '[lib.core]\nsources = "core"\n[lib.io]\nsources = "io"\nshared = true\n'
        + '[when.windows.lib.core]\nshared = true\nextra-sources = ["core/win32"]\n'
        + "[when.msvc.lib.io]\nshared = false\n"
    )
    assert manifest.when[0].shared == {"lib.core": True}
    assert manifest.when[0].sources == {"lib.core": ("core/win32",)}
    core, io = manifest.resolve({"os": "Windows", "compiler": "msvc"}).libraries
    assert core.shared and not io.shared
    core, io = manifest.resolve({"os": "Linux", "compiler": "gcc"}).libraries
    assert not core.shared and io.shared
    layout = parse(PACKAGE + "[lib]\nshared = true\n[when.windows.lib]\nshared = false\n")
    assert not layout.resolve({"os": "Windows"}).library.shared
    assert layout.resolve({"os": "Linux"}).library.shared


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (
            "[when.'build_type = \"Debug\"'.lib]\nshared = true\n",
            "shared cannot depend on the build type",
        ),
        (
            "[when.windows.lib]\nshared = true\n[when.msvc.lib]\nshared = false\n",
            "when.msvc.lib.app.shared and when.windows.lib.app.shared differ",
        ),
        ("[when.windows.bin]\nshared = true\n", "unknown key 'shared' in \\[when.windows.bin\\]"),
        ('[when.windows.build]\nextra-sources = ["x"]\n', "unknown key 'extra-sources'"),
        (
            '[when.windows.lib]\nextra-sources = ["lib"]\n',
            "lib is the sources directory of lib.app",
        ),
        ('[when.windows.lib]\nextra-sources = ["../x"]\n', "relative path inside the project"),
        (
            '[when.windows.lib]\nextra-sources = ["w"]\n'
            '[when.windows.bin]\nextra-sources = ["w"]\n',
            "w is also in when.windows.lib.app.extra-sources",
        ),
        (
            '[when.windows.lib]\nextra-sources = ["w"]\n[when.msvc.lib]\nextra-sources = ["w"]\n',
            "w is also in when.windows.lib.app.extra-sources",
        ),
        (
            '[when.windows.lib]\nextra-sources = ["w"]\n[when.linux.lib]\nextra-sources = ["w"]\n',
            "combine them with any",
        ),
    ],
)
def test_conditional_kind_and_source_errors(extra, message):
    with pytest.raises(CxyError, match=message):
        parse(PACKAGE + extra)


CONFIGURED = """
[configure.values]
PROJECT_NAME = "Demo"
"Demo_FULL_VERSION" = "1.4.9-r3"
LOGGING = true
QUIET = false
PORT = 8080
[configure.files.version]
from = "version-template"
output = "demo/version.h"
into = "lib"
[configure.files.version-template]
input = "cmake/version.h.in"
output = "version.h"
substitute = "all"
escape-quotes = true
"""


def test_configured_files():
    manifest = parse(PACKAGE + CONFIGURED)
    assert manifest.configure_values == {
        "PROJECT_NAME": "Demo",
        "Demo_FULL_VERSION": "1.4.9-r3",
        "LOGGING": "1",
        "QUIET": "0",
        "PORT": "8080",
    }
    # Each entry comes after the one it reads.
    template, version = manifest.configured_files
    assert (template.name, template.input, template.into) == (
        "version-template",
        "cmake/version.h.in",
        None,
    )
    assert (template.substitute, template.escape_quotes) == ("all", True)
    assert (version.after, version.into, version.substitute) == (
        "version-template",
        "lib.app",
        "at",
    )
    named = parse(
        PACKAGE + '[lib.core]\nsources = "core"\n[configure.files.v]\ninput = "v.h.in"\n'
        'output = "v.h"\ninto = "lib.core"\n'
    )
    assert named.configured_files[0].into == "lib.core"


def test_configured_values_under_conditions():
    manifest = parse(
        PACKAGE
        + '[configure.values]\nDIR = "~/.demo"\n'
        + '[when.windows.configure.values]\nDIR = "%APPDATA%"\n'
        + '[configure.files.c]\ninput = "c.h.in"\noutput = "c.h"\ninto = "lib"\n'
    )
    assert manifest.resolve({"os": "Windows"}).configure_values == {"DIR": "%APPDATA%"}
    assert manifest.resolve({"os": "Linux"}).configure_values == {"DIR": "~/.demo"}


ENTRY = '[configure.files.c]\ninput = "c.h.in"\noutput = "c.h"\ninto = "lib"\n'


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("[configure.files.c]\noutput = 'c.h'\ninto = 'lib'\n", "needs either input"),
        (
            "[configure.files.c]\ninput = 'c.h.in'\nfrom = 'd'\noutput = 'c.h'\ninto = 'lib'\n",
            "needs either input",
        ),
        (
            "[configure.files.c]\nfrom = 'd'\noutput = 'c.h'\ninto = 'lib'\n",
            "there is no entry 'd'",
        ),
        (
            "[configure.files.a]\nfrom = 'b'\noutput = 'a.h'\ninto = 'lib'\n"
            "[configure.files.b]\nfrom = 'a'\noutput = 'b.h'\n",
            "in a cycle: a -> b -> a",
        ),
        ("[configure.files.c]\ninput = 'c.h.in'\noutput = 'c.h'\n", "no entry reads it"),
        (
            ENTRY + "[configure.files.d]\ninput = 'd.h.in'\noutput = 'c.h'\ninto = 'lib'\n",
            "both write c.h",
        ),
        (
            "[configure.files.c]\ninput = 'c.cpp.in'\noutput = 'c.cpp'\ninto = 'lib'\n",
            "not supported yet",
        ),
        ("[configure.files.c]\ninput = 'c.h'\noutput = 'd.h'\ninto = 'lib'\n", "name it c.h.in"),
        (
            "[configure.files.c]\ninput = 'c.h.in'\noutput = '../c.h'\ninto = 'lib'\n",
            "inside the project",
        ),
        (
            "[configure.files.c]\ninput = 'build/c.h.in'\noutput = 'c.h'\ninto = 'lib'\n",
            "inside layout.build",
        ),
        (
            "[configure.files.c]\ninput = 'c.h.in'\noutput = 'c.h'\ninto = 'lib.core'\n",
            "no component lib.core",
        ),
        (
            "[lib.core]\nsources = 'core'\n[configure.files.c]\ninput = 'c.h.in'\noutput = 'c.h'\n"
            "into = 'lib'\n",
            "use lib.NAME",
        ),
        (ENTRY.replace('into = "lib"', 'into = "lib"\nsubstitute = "some"'), "substitute must be"),
        (ENTRY + "[configure.values]\nX = 1.5\n", "must be a string on one line"),
        (ENTRY + "[configure.values]\n'a b' = 'x'\n", "invalid name"),
        ("[when.windows.configure.files.c]\ninput = 'c.h.in'\n", "cannot depend on conditions"),
        (
            ENTRY + "[when.'build_type = \"Debug\"'.configure.values]\nX = 'y'\n",
            "cannot depend on the build type",
        ),
        (
            ENTRY
            + "[when.windows.configure.values]\nX = 'a'\n[when.msvc.configure.values]\nX = 'b'\n",
            "both can apply at once",
        ),
    ],
)
def test_configured_file_errors(extra, message):
    with pytest.raises(CxyError, match=message.replace(".", r"\.").replace("(", r"\(")):
        parse(PACKAGE + extra)


def test_program_include():
    manifest = parse(
        '[package]\nname = "app"\nversion = "1.0"\n'
        '[bin.app]\nsources = "src"\ninclude = "src/include"\n'
        '[bin.tool]\nmain = "tools/tool.cpp"\ninclude = "tools/include"\n'
    )
    app, tool = manifest.components[1:]
    assert (app.include, tool.include) == ("src/include", "tools/include")
    assert "tools/include" in manifest.include_directories


@pytest.mark.parametrize(
    ("value", "std", "extensions", "cppstd"),
    [(17, 17, False, "17"), ('"gnu20"', 20, True, "gnu20")],
)
def test_standard(value, std, extensions, cppstd):
    manifest = parse(f'[package]\nname = "app"\nversion = "1.0"\nstd = {value}\n')
    assert (manifest.std, manifest.extensions, manifest.cppstd) == (std, extensions, cppstd)


@pytest.mark.parametrize(
    ("compiler", "cppstd"), [("gcc", "gnu20"), ("msvc", "20"), (None, "gnu20")]
)
def test_gnu_dialect_for_msvc(compiler, cppstd):
    manifest = parse('[package]\nname = "app"\nversion = "1.0"\nstd = "gnu20"\n')
    assert pipeline._for_compiler(manifest, compiler) == cppstd


@pytest.mark.parametrize("value", ['"gnu21"', '"c++20"', '"20"', "true", '"gnu"'])
def test_invalid_standard(value):
    with pytest.raises(CxyError, match=r'package\.std must be one of .*such as "gnu20"'):
        parse(f'[package]\nname = "app"\nversion = "1.0"\nstd = {value}\n')


def test_openmp():
    manifest = parse(
        '[package]\nname = "app"\nversion = "1.0"\n'
        '[lib.core]\nsources = "core"\nopenmp = true\n'
        "[when.gcc.build]\nopenmp = true\n"
    )
    assert manifest.components[0].settings.openmp
    assert not manifest.build.openmp
    assert manifest.when[0].build.openmp
    assert manifest.resolve({"compiler": "gcc"}).build.openmp
    with pytest.raises(CxyError, match=r"build\.openmp must be"):
        parse('[package]\nname = "app"\nversion = "1.0"\n[build]\nopenmp = "yes"\n')


def test_package_metadata():
    manifest = parse(
        '[package]\nname = "demo"\nversion = "1.0"\ndescription = "A demo"\nlicense = "MIT"\n'
        'repository = "https://github.com/me/demo.git"\ntopics = ["a", "b"]\n'
        'license-files = ["LICENSE", "NOTICE"]\n'
    )
    metadata = manifest.metadata
    assert metadata.description == "A demo" and metadata.license == "MIT"
    assert metadata.topics == ("a", "b") and metadata.license_files == ("LICENSE", "NOTICE")
    # A GitHub repository's release archives, by tag.
    assert metadata.source_url("1.0") == "https://github.com/me/demo/archive/refs/tags/v1.0.tar.gz"
    other = parse(
        '[package]\nname = "demo"\nversion = "1.0"\nrepository = "https://example.com/demo"\n'
    )
    assert other.metadata.source_url("1.0") is None
    given = parse(
        '[package]\nname = "demo"\nversion = "1.0"\n'
        'source = "https://example.com/demo-{version}.zip"\n'
    )
    assert given.metadata.source_url("2.1") == "https://example.com/demo-2.1.zip"
    assert parse('[package]\nname = "demo"\nversion = "1.0"\n').metadata.license is None


def test_package_metadata_errors():
    with pytest.raises(CxyError, match=r"package.source must contain \{version\}"):
        parse('[package]\nname = "demo"\nversion = "1.0"\nsource = "https://example.com/a"\n')
    with pytest.raises(CxyError, match=r"package\.topics must be a list"):
        parse('[package]\nname = "demo"\nversion = "1.0"\ntopics = "a"\n')
    with pytest.raises(CxyError, match="unknown key 'authors'"):
        parse('[package]\nname = "demo"\nversion = "1.0"\nauthors = ["me"]\n')

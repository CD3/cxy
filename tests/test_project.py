import pytest

from cxy.core.errors import CxyError
from cxy.core.project import Project

PACKAGE = '[package]\nname = "app"\nversion = "1.0"\n'


@pytest.fixture
def make(tmp_path):
    def _make(*files, layout=""):
        (tmp_path / "cxy.toml").write_text(PACKAGE + layout)
        for name in files:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return Project.find(tmp_path)

    return _make


def test_default_layout_with_tests_beside_sources(make):
    sources = make(
        "lib/a.cpp",
        "lib/a_test.cpp",
        "include/app/a.hpp",
        "include/app/a.test.cpp",
        "src/main.cpp",
        "src/cli.cpp",
        "src/cli_test.cpp",
        "tests/helpers.cpp",
        "build/cxy/x.cpp",
    ).sources()
    library, program = sources.components
    assert library.sources == ("lib/a.cpp",)
    assert (program.sources, program.main) == (("src/cli.cpp",), "src/main.cpp")
    assert sources.unit_tests == (
        "include/app/a.test.cpp",
        "lib/a_test.cpp",
        "src/cli_test.cpp",
    )
    assert sources.tests == ("tests/helpers.cpp",)
    assert library.has_headers


def test_everything_in_src(make):
    layout = '[layout]\nlib = "src"\ninclude = "src"\ntests = "src/tests"\n'
    sources = make("src/a.cpp", "src/main.cpp", "src/tests/t.cpp", layout=layout).sources()
    library, program = sources.components
    assert (library.sources, program.main, sources.tests) == (
        ("src/a.cpp",),
        "src/main.cpp",
        ("src/tests/t.cpp",),
    )


def test_find_walks_up(make, tmp_path):
    make("lib/deep/a.cpp")
    assert Project.find(tmp_path / "lib" / "deep").root == tmp_path


def test_two_mains(make):
    with pytest.raises(CxyError, match="main file"):
        make("src/main.cpp", "src/main.cc").sources()


def test_components(make):
    layout = """
[lib.core]
sources = "src/core"
[lib.io]
sources = "src/io"
include = "include"
[bin.scatter]
sources = "apps/scatter"
[bin.convert]
main = "tools/convert.cpp"
"""
    project = make(
        "src/core/a.cpp",
        "src/core/a.hpp",
        "src/io/b.cpp",
        "include/io/b.hpp",
        "src/io/b_test.cpp",
        "apps/scatter/main.cpp",
        "apps/scatter/cli.cpp",
        "tools/convert.cpp",
        "tools/unrelated.cpp",
        "tests/t.cpp",
        layout=layout,
    )
    core, io, scatter, convert = project.sources().components
    assert (core.sources, core.has_headers) == (("src/core/a.cpp",), True)
    assert (io.sources, io.has_headers) == (("src/io/b.cpp",), True)
    assert (scatter.sources, scatter.main) == (("apps/scatter/cli.cpp",), "apps/scatter/main.cpp")
    assert (convert.sources, convert.main) == ((), "tools/convert.cpp")
    sources = project.sources()
    assert sources.unit_tests == ("src/io/b_test.cpp",) and sources.tests == ("tests/t.cpp",)
    assert "tools/convert.cpp" in [p.relative_to(project.root).as_posix() for p in project.files()]


def test_a_main_file_in_a_library_directory(make):
    layout = '[layout]\nlib = "src"\n[bin.tool]\nmain = "src/tool.cpp"\n'
    library, tool = make("src/a.cpp", "src/tool.cpp", layout=layout).sources().components
    assert library.sources == ("src/a.cpp",) and tool.main == "src/tool.cpp"


def test_conditional_sources(make):
    layout = (
        '[when.windows.lib]\nextra-sources = ["lib/win32"]\n'
        '[when.unix.lib]\nextra-sources = ["platform/posix"]\n'
    )
    project = make(
        "lib/a.cpp",
        "lib/win32/w.cpp",
        "lib/win32/w.hpp",
        "platform/posix/p.cpp",
        "src/main.cpp",
        layout=layout,
    )
    sources = project.sources()
    library, _ = sources.components
    # A directory in a [when] table is compiled only then, even inside another component's.
    assert library.sources == ("lib/a.cpp",)
    assert [(c.text, files) for c, files in library.conditional] == [
        ("windows", ("lib/win32/w.cpp",)),
        ("unix", ("platform/posix/p.cpp",)),
    ]
    assert project.root / "platform/posix/p.cpp" in project.files()
    windows, _ = sources.for_host({"os": "Windows"}).components
    assert windows.sources == ("lib/a.cpp", "lib/win32/w.cpp") and windows.conditional == ()
    linux, _ = sources.for_host({"os": "Linux"}).components
    assert linux.sources == ("lib/a.cpp", "platform/posix/p.cpp")


def test_tests_cannot_be_conditional(make):
    project = make(
        "lib/a.cpp",
        "lib/win32/w_test.cpp",
        layout='[when.windows.lib]\nextra-sources = ["lib/win32"]\n',
    )
    with pytest.raises(
        CxyError, match=r"lib/win32/w_test\.cpp would be a test only where when\.windows"
    ):
        project.sources()

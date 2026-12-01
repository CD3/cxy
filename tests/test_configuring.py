import pytest

from cxy.core import configuring
from cxy.core.errors import CxyError
from cxy.core.manifest import ConfiguredFile, parse

PACKAGE = '[package]\nname = "app"\nversion = "1.0"\n'

CHAIN = """
[configure.values]
PROJECT_NAME = "Demo"
Demo_FULL_VERSION = "1.4.9-r3"
[configure.files.version-template]
input = "cmake/version.h.in"
output = "version.h"
[configure.files.version]
from = "version-template"
output = "app/version.h"
into = "lib"
"""


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_perform():
    entry = ConfiguredFile("c", "c.h", input="c.h.in")
    values = {"ON": "1", "OFF": "OFF", "NAME": 'say "hi"', "EMPTY": ""}
    text = (
        "#cmakedefine ON extra\n"
        "#  cmakedefine OFF\n"
        "#cmakedefine MISSING\n"
        "#cmakedefine01 ON\n"
        "#cmakedefine01 EMPTY\n"
        "@NAME@ ${NAME} @pre@ON@post@ @@NAME@_x@\n"
    )
    assert configuring.perform(entry, text, values) == (
        "#define ON extra\n"
        "/* #  undef OFF */\n"
        "/* #undef MISSING */\n"
        "#define ON 1\n"
        "#define EMPTY 0\n"
        'say "hi" ${NAME} ON @say "hi"_x@\n'
    )
    every = ConfiguredFile("c", "c.h", input="c.h.in", substitute="all", escape_quotes=True)
    assert configuring.perform(every, "@NAME@ ${NAME}", values) == r"say \"hi\" say \"hi\""
    copy = ConfiguredFile("c", "c.h", input="c.h.in", substitute="none")
    assert configuring.perform(copy, "@NAME@", values) == "@NAME@"


def test_paths():
    manifest = parse(PACKAGE + CHAIN)
    template, version = manifest.configured_files
    assert configuring.output(manifest, template) == "configured/_steps/version-template/version.h"
    assert configuring.output(manifest, version) == "configured/app_lib/app/version.h"
    assert configuring.include_directories(manifest) == {"app_lib": "configured/app_lib"}


def test_check_performs_chains(tmp_path):
    write(tmp_path, {"cmake/version.h.in": '#define V "@@PROJECT_NAME@_FULL_VERSION@"\n'})
    manifest = parse(PACKAGE + CHAIN)
    configuring.check(tmp_path, manifest, resolved=True)
    missing = parse(PACKAGE + CHAIN.replace('Demo_FULL_VERSION = "1.4.9-r3"\n', ""))
    # Only performing the first step shows what the second needs.
    configuring.check(tmp_path, missing, resolved=False)
    with pytest.raises(
        CxyError, match=r"output of configure\.files\.version-template uses Demo_FULL"
    ):
        configuring.check(tmp_path, missing, resolved=True)


@pytest.mark.parametrize(
    ("template", "message"),
    [
        ("@MISSING@ @PROJECT_NAME@ @OTHER@", "uses MISSING, OTHER, which"),
        ("#cmakedefine01 MISSING", "uses MISSING"),
        ("${MISSING}", None),
    ],
)
def test_check_references(tmp_path, template, message):
    write(tmp_path, {"cmake/version.h.in": template})
    manifest = parse(PACKAGE + CHAIN)
    if message is None:
        configuring.check(tmp_path, manifest, resolved=True)
    else:
        with pytest.raises(CxyError, match=message):
            configuring.check(tmp_path, manifest, resolved=True)


def test_check_with_every_substitution(tmp_path):
    write(tmp_path, {"c.h.in": "${MISSING}"})
    entry = '[configure.files.c]\ninput = "c.h.in"\noutput = "c.h"\ninto = "lib"\n'
    manifest = parse(PACKAGE + entry + 'substitute = "all"\n')
    with pytest.raises(CxyError, match="uses MISSING"):
        configuring.check(tmp_path, manifest, resolved=True)
    write(tmp_path, {"c.h.in": "${A${B}}"})
    with pytest.raises(CxyError, match="nested"):
        configuring.check(tmp_path, manifest, resolved=True)
    # Copied files are not checked.
    configuring.check(tmp_path, parse(PACKAGE + entry + 'substitute = "none"\n'), resolved=True)


def test_check_values_under_conditions(tmp_path):
    write(tmp_path, {"c.h.in": "#cmakedefine WIN\n@DIR@\n"})
    manifest = parse(
        PACKAGE
        + '[configure.files.c]\ninput = "c.h.in"\noutput = "c.h"\ninto = "lib"\n'
        + '[when.windows.configure.values]\nWIN = true\nDIR = "C:/"\n'
    )
    # Anywhere, the values of any [when] table count.
    configuring.check(tmp_path, manifest, resolved=False)
    # On Linux, #cmakedefine of a value only Windows sets is fine, but @DIR@ would be empty.
    with pytest.raises(CxyError, match="uses DIR"):
        configuring.check(tmp_path, manifest.resolve({"os": "Linux"}), resolved=True)
    configuring.check(tmp_path, manifest.resolve({"os": "Windows"}), resolved=True)


def test_check_files(tmp_path):
    manifest = parse(PACKAGE + CHAIN)
    with pytest.raises(CxyError, match=r"there is no file cmake/version\.h\.in"):
        configuring.check(tmp_path, manifest, resolved=True)
    write(tmp_path, {"cmake/version.h.in": "", "include/app/version.h": ""})
    with pytest.raises(CxyError, match=r"would find include/app/version\.h in the project"):
        configuring.check(tmp_path, manifest, resolved=True)


def test_builtins():
    assert configuring.builtins("app", "1.4.9-rc1") == {
        "PROJECT_NAME": "app",
        "CXY_VERSION": "1.4.9-rc1",
        "PROJECT_VERSION": "1.4.9",
        "PROJECT_VERSION_MAJOR": "1",
        "PROJECT_VERSION_MINOR": "4",
        "PROJECT_VERSION_PATCH": "9",
    }
    assert configuring.builtins("app", "nightly") == {
        "PROJECT_NAME": "app",
        "CXY_VERSION": "nightly",
    }


def test_check_builtins(tmp_path):
    entry = '[configure.files.c]\ninput = "c.h.in"\noutput = "c.h"\ninto = "lib"\n'
    write(tmp_path, {"c.h.in": "@PROJECT_NAME@ @PROJECT_VERSION_MINOR@ @CXY_VERSION@"})
    configuring.check(tmp_path, parse(PACKAGE + entry), resolved=True)
    # Only the parts that the version has: 1.0 has no patch number.
    write(tmp_path, {"c.h.in": "@PROJECT_VERSION_PATCH@"})
    with pytest.raises(CxyError, match="uses PROJECT_VERSION_PATCH"):
        configuring.check(tmp_path, parse(PACKAGE + entry), resolved=True)
    # [configure.values] overrides them.
    manifest = parse(PACKAGE + entry + '[configure.values]\nPROJECT_NAME = "Demo"\n')
    assert configuring.values(manifest)["PROJECT_NAME"] == "Demo"

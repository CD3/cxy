import pytest

from cxy.core import genex
from cxy.core.conditions import Is, Not
from cxy.core.genex import Entry, Unreadable


@pytest.mark.parametrize(
    ("item", "value", "condition"),
    [
        ("-Wall", "-Wall", None),
        ("$<$<CXX_COMPILER_ID:MSVC>:/W4>", "/W4", "msvc"),
        ("$<$<CXX_COMPILER_ID:GNU,Clang>:-Wall>", "-Wall", "any(gcc, clang)"),
        ("$<$<NOT:$<PLATFORM_ID:Windows>>:-fPIC>", "-fPIC", "unix"),
        ("$<$<PLATFORM_ID:Darwin>:MAC>", "MAC", "macos"),
        ("$<$<PLATFORM_ID:FreeBSD>:BSD>", "BSD", 'os = "FreeBSD"'),
        ("$<$<CONFIG:debug>:TRACE>", "TRACE", 'build_type = "Debug"'),
        (
            "$<$<AND:$<PLATFORM_ID:Windows>,$<CONFIG:Release>>:FAST>",
            "FAST",
            'all(windows, build_type = "Release")',
        ),
        ("$<$<COMPILE_LANGUAGE:CXX>:-Wall>", "-Wall", None),
        ("$<$<COMPILE_LANGUAGE:CXX>:$<$<CXX_COMPILER_ID:MSVC>:/EHsc>>", "/EHsc", "msvc"),
        ("$<BUILD_INTERFACE:$<$<CXX_COMPILER_ID:MSVC>:/W4>>", "/W4", "msvc"),
        ("$<$<CXX_COMPILER_ID:MSVC>:NAME=a,b>", "NAME=a,b", "msvc"),
    ],
)
def test_read(item, value, condition):
    entry = genex.read(item)
    assert entry is not None and entry.value == value
    assert (None if entry.condition is None else genex.text(entry.condition)) == condition


@pytest.mark.parametrize(
    "item",
    [
        "$<$<COMPILE_LANGUAGE:C>:-std=c99>",
        "$<INSTALL_INTERFACE:X>",
        "$<$<AND:$<PLATFORM_ID:Windows>,$<CXX_COMPILER_ID:AppleClang>>:X>",
    ],
)
def test_never(item):
    assert genex.read(item) is None


@pytest.mark.parametrize(
    "item",
    [
        "$<$<BOOL:${X}>:-Wall>",
        "$<TARGET_FILE:x>",
        "$<$<CXX_COMPILER_ID:Pathscale>:-x>",
        "-I$<TARGET_PROPERTY:x,DIR>",
        "$<$<CXX_COMPILER_VERSION:12>:-x>",
    ],
)
def test_unreadable(item):
    with pytest.raises(Unreadable):
        genex.read(item)


@pytest.mark.parametrize(
    ("value", "holds"),
    [
        ("", False),
        ("0", False),
        ("off", False),
        ("FOO-NOTFOUND", False),
        ("IGNORE", False),
        ("1", True),
        ("ON", True),
        ("/usr/lib/x.so", True),
    ],
)
def test_settled_bool(value, holds):
    item = f"$<$<BOOL:{value}>:X>"
    assert genex.settled(item)
    assert genex.read(item) == (Entry("X") if holds else None)


def test_target_exists():
    item = "$<$<AND:$<TARGET_EXISTS:GSL::gsl>,$<CONFIG:Debug>>:HAVE_GSL>"
    entry = genex.read(item, {"GSL::gsl": True})
    assert entry is not None and entry.condition is not None
    assert genex.text(entry.condition) == 'build_type = "Debug"'
    assert genex.read(item, {"GSL::gsl": False}) is None
    with pytest.raises(Unreadable):
        genex.read(item)
    assert not genex.settled("$<$<CONFIG:Debug>:X>")


def test_rejoin():
    split = ["-a", "$<$<CXX_COMPILER_ID:MSVC>:/W4", "/WX>", "-b"]
    assert list(genex.rejoin(split)) == ["-a", "$<$<CXX_COMPILER_ID:MSVC>:/W4;/WX>", "-b"]


def test_text():
    assert genex.text(Not(Is("compiler", "msvc"))) == "not(msvc)"
    assert Entry("x") == genex.read("x")

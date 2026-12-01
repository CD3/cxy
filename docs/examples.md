# Examples

Projects from the simplest to the more complicated. Each one shows its files and its whole
`cxy.toml`, then what changed from the one before. [README.md](../README.md#cxytoml) lists every
setting.

## 1. The fewest settings

A program, in `src/main.cpp`:

```
hello/
├── cxy.toml
└── src/
    └── main.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"
```

`name` and `version` are the only settings that cxy needs. The C++ standard is 20 unless you set
`std`. `cxy run` builds the program and runs it.

Add a library, and the program uses it:

```
hello/
├── cxy.toml
├── include/
│   └── hello/
│       └── greeting.hpp
├── lib/
│   └── greeting.cpp
└── src/
    └── main.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"
```

`cxy.toml` does not change. The library is whatever is in `lib/` and `include/`, and the program
is `src/main.cpp`, which uses the library without being told. These are the default directories
of `[layout]`. Public headers go in `include/`, so `src/main.cpp` can say
`#include "hello/greeting.hpp"`. `cxy new hello` creates a project like this one, with a test and a Catch2 dependency.

## 2. Other directories

The same project, with its files elsewhere:

```
hello/
├── cxy.toml
├── app/
│   └── main.cpp
└── core/
    ├── include/
    │   └── hello/
    │       └── greeting.hpp
    └── src/
        └── greeting.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"

[layout]
lib = "core/src"
include = "core/include"
src = "app"
```

`[layout]` says where each kind of file is. It changes only the directories that you give. `app/main.cpp`
is the program's main file, as `src/main.cpp` was.

Named tables do the same, and let a program have a main file with another name:

```
hello/
├── cxy.toml
├── app/
│   └── hello_cli.cpp
└── core/
    ├── include/
    │   └── hello/
    │       └── greeting.hpp
    └── src/
        └── greeting.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"

[lib.greeting]
sources = "core/src"
include = "core/include"

[bin.hello]
main = "app/hello_cli.cpp"
```

`[lib.greeting]` replaces the library that `[layout]` describes. Its `sources` has its sources
and private headers, and `include` its public headers. Without `include`, headers are found in
the `sources` directory too. `[bin.hello]` has `main`, the file with `main()`, instead of
`sources`, so the program can be one file. The program is named by its table, so the program is
`hello` and the library is `libgreeting.a`. A program links every library, unless it has `uses`.

## 3. Several libraries and programs

```
hello/
├── cxy.toml
├── apps/
│   └── hello/
│       └── main.cpp
├── libs/
│   ├── greeter/
│   │   ├── greeter.cpp
│   │   └── greeter.hpp
│   └── text/
│       ├── include/
│       │   └── text/
│       │       └── text.hpp
│       └── src/
│           └── text.cpp
└── tools/
    └── loud.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"

[lib.text]
sources = "libs/text/src"
include = "libs/text/include"

[lib.greeter]
sources = "libs/greeter"      # headers beside the sources, so no include
uses = ["text"]

[bin.hello]
sources = "apps/hello"        # main.cpp here is the main file

[bin.loud]
main = "tools/loud.cpp"
uses = ["text"]               # by default, every library
```

There are two libraries and two programs, each with its own table. `uses` lists the libraries
that one links: `greeter` calls `text`, so it uses it, and `loud` needs only `text`. A program
that has no `uses`, such as `hello`, links every library. Libraries cannot use each other in a
cycle.

With several programs, `cxy run` needs to be told which: `cxy run --bin loud -- quiet`.
`cxy build` builds them all.

## 4. Dependencies and tests

Back to one library and one program, as in example 1, with a package from Conan and tests:

```
hello/
├── cxy.toml
├── cxy.lock
├── include/
│   └── hello/
│       └── greeting.hpp
├── lib/
│   └── greeting.cpp
├── src/
│   └── main.cpp
└── tests/
    ├── empty_name_test.cpp
    └── greeting_test.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"

[dependencies]
fmt = "11.0.2"

[dev-dependencies]
catch2 = "3.7.1"

[test]
separate = true
```

`cxy add fmt` and `cxy add --dev catch2` write the two dependency tables, and the first build
creates `cxy.lock`. Code that uses `fmt` just includes it, since cxy finds the CMake names of
packages. `[dev-dependencies]` are only for tests, and `cxy test` builds and runs the tests.

Everything in `tests/` is one test program, unless `separate = true`, which makes each test
file its own program, here `greeting_test` and `empty_name_test`. Tests beside the code they
test, such as `lib/greeting_test.cpp`, are always their own programs.

## 5. Platforms and compilers

The same project, with settings that apply only in some places:

```
hello/
├── cxy.toml
├── cxy.lock
├── include/
│   └── hello/
│       ├── greeting.hpp
│       └── platform.hpp
├── lib/
│   ├── greeting.cpp
│   ├── posix/
│   │   └── platform.cpp
│   └── win32/
│       └── platform.cpp
├── src/
│   └── main.cpp
└── tests/
    ├── empty_name_test.cpp
    └── greeting_test.cpp
```

```toml
[package]
name = "hello"
version = "0.1.0"

[dependencies]
fmt = "11.0.2"

[dev-dependencies]
catch2 = "3.7.1"

[test]
separate = true

[when.windows.build]
defines = ["NOMINMAX"]

[when.msvc.build]
flags = ["/W4"]

[when.'any(gcc, clang, apple-clang)'.build]
flags = ["-Wall", "-Wextra"]

[when.'build_type = "Debug"'.lib]
defines = ["HELLO_TRACE"]

[when.windows.lib]
extra-sources = ["lib/win32"]

[when.unix.lib]
extra-sources = ["lib/posix"]

[when.windows.dependencies]
wil = "1.0.240803.1"
```

Each `[when.'<condition>']` table has the same sections as `cxy.toml` does, with settings that
are added to the others when the condition holds. Conditions are tested against the Conan
profile of the build. Here `/W4` is for MSVC and `-Wall` for the others, since flags differ
between compilers; `NOMINMAX` suits Windows, and `HELLO_TRACE` only Debug builds, for the
library and, since it is a definition, whatever uses it.

`extra-sources` names directories that the library compiles only under the condition, so
`lib/posix/platform.cpp` is built on Linux and macOS, and `lib/win32/platform.cpp` on Windows.
`lib/greeting.cpp` is built everywhere, which a library needs. `wil` is a dependency that only
Windows needs: `cxy add --when windows wil` writes it.

## 6. Configured files

Many projects have a header with the version, made from a template. A template is a file with
`@NAME@` where a value goes:

```
hello/
├── cxy.toml
├── include/
│   └── hello/
│       ├── greeting.hpp
│       └── version.h.in
├── lib/
│   └── greeting.cpp
└── src/
    └── main.cpp
```

```c
#pragma once

#define HELLO_VERSION "@CXY_VERSION@"
#define HELLO_VERSION_MAJOR @PROJECT_VERSION_MAJOR@
```

That is `include/hello/version.h.in`, and `src/main.cpp` uses it with
`#include "hello/version.h"`:

```toml
[package]
name = "hello"
version = "0.1.0"

[configure.files.version]
input = "include/hello/version.h.in"
output = "hello/version.h"
into = "lib"
```

Example 1's project plus one template and one table. The version comes from `[package]`:
`CXY_VERSION` is the version as written, and `PROJECT_VERSION` and its parts, such as
`PROJECT_VERSION_MAJOR`, are what CMake's `project()` takes, without a suffix such as `-rc1`.
`PROJECT_NAME` is the package name. Other variables need a value in `[configure.values]`, such as
`LOGGING = true`, and cxy checks that every variable has one. `[configure.files.version]` says
where the template is, where its output goes in the build tree, which is what `#include` uses,
and which component has it in its include directories. `into = "lib"` is the library, and the program that uses the library sees
it too. The output is never in your project, and the template is not compiled, since it has no
C++ suffix.

### A chain of two steps

Some projects that cxy imports configure a file twice. In this template, the first step fills in
a variable's name:

```c
#define HELLO_VERSION "@@PROJECT_NAME@_FULL_VERSION@"
```

This is for importing such projects, not something to copy: one step is clearer, and `cxy import`
writes this form for you. The `from` setting reads another entry's output instead of a template:

```toml
[package]
name = "hello"
version = "0.1.0"

[configure.values]
hello_FULL_VERSION = "0.1.0"

[configure.files.version-template]
input = "include/hello/version.h.in"
output = "version.h"               # an intermediate, in no include directory

[configure.files.version]
from = "version-template"
output = "hello/version.h"
into = "lib"
```

The first step replaces `@PROJECT_NAME@`, giving `@hello_FULL_VERSION@`, and the second replaces
that. The first entry has no `into`, so it is an intermediate: another entry must read it.

# Design: configured files

Status: accepted, with the decisions below. Phases 1 and 2 are implemented, except mapping
configured headers to their templates for isolated tests.

## Problem

Templates such as `version.h.in`, configured with `configure_file`, are common. The earlier
proposal (`custom-build-logic.md`, Plan C) found them by name: `version.hpp.in` became
`version.hpp`. But a real project being imported calls `configure_file` twice in a chain, so the
second call's input is the first call's output, in the build tree. No naming rule can find that.
Each call should be declared in `cxy.toml`, by input and output, without allowing arbitrary CMake
code.

One call per template is the normal case, and the one the README teaches. Chains are supported so
that such projects can be imported, but are not encouraged.

The project's chain inserts the project name into a variable name, then that variable's value:

```
#define VERSION "@@PROJECT_NAME@_FULL_VERSION@"
```

The first pass, with `@ONLY`, replaces `@PROJECT_NAME@` and leaves `@Demo_FULL_VERSION@`, which
the second pass replaces with the version.

## Facts about configure_file

The facts in `custom-build-logic.md` still hold. These matter here as well:

- **When it runs.** `configure_file` runs when CMake configures. It writes the output only if the
  content changes, so builds don't redo work for nothing. CMake records the input, so Ninja reruns
  CMake when the input changes.
- **Multi-config generators.** With those generators it runs once for every configuration.
  Managed builds have a CMakeLists per build type, but an export cannot make a value depend on the
  build type.
- **Relative paths.** A relative input resolves against `CMAKE_CURRENT_SOURCE_DIR`, and a relative
  output against `CMAKE_CURRENT_BINARY_DIR`. In managed builds the source directory is
  `build/cxy/source/<type>/`, not the project.
- **Unset variables.** A variable that isn't set becomes empty. Only `--warn-uninitialized` warns.
- **How references are found.** CMake scans a template from left to right for
  `@[A-Za-z_0-9/.+-]+@`, and continues after each match, so matches never overlap or nest.
  `@pre@name@post@` replaces `@pre@` and `@post@`. In `@@PROJECT_NAME@_FULL_VERSION@`, the first
  `@` can't start a match, since `@` follows it, so `@PROJECT_NAME@` is the match. Only a second
  pass, over the first one's output, can make a nested reference, and only in that `@@inner@rest@`
  form. Python's `re.finditer` with the same pattern finds exactly the same matches. This was
  checked with CMake 3.28.
- **What import does today.** It reports compiled sources that were generated as foreign. It
  drops include directories inside its own build tree without a word, so the `cxy.toml` it writes
  fails to compile `#include "app/version.h"`. (From reading `read_cmake`; not yet confirmed by a
  test.)
- **What the file API gives import.** Its "cmakeFiles" reply should list `configure_file` inputs,
  since CMake records them as its own inputs. This needs checking. It never gives outputs or
  options.

## Recommended design

### Schema

```toml
[package]
name = "demo"
version = "1.4.9-r3"

[lib.core]
sources = "src/core"
include = "include"

[bin.app]
sources = "src/app"

[configure.values]
VERSION = "1.4.9-r3"
DEFAULT_PORT = 8080
ENABLE_LOGGING = true                # 1, for #cmakedefine01 and #if
CONFIG_DIR = "~/.config/demo"

[when.windows.configure.values]
CONFIG_DIR = "%APPDATA%/demo"

# The normal case, one step: #include "demo/version.h"
[configure.files.version]
input = "include/demo/version.h.in"
output = "demo/version.h"
into = "lib.core"
```

An imported chain, such as the project's above:

```toml
[configure.values]
PROJECT_NAME = "Demo"
Demo_FULL_VERSION = "1.4.9-r3"

[configure.files.version-template]
input = "include/demo/version.h.in"
output = "version.h"                 # an intermediate, in no include directory

[configure.files.version]
from = "version-template"
output = "demo/version.h"
into = "lib.core"
```

- **Entries.** Each `[configure.files.NAME]` table is one `configure_file` call. NAME follows the
  component naming rule. It exists so that `from` can refer to an entry, and so that error
  messages can name it.
- **Inputs.** `input` is a project file. `from` is another entry, whose output becomes this
  entry's input. An entry has exactly one of the two.
- **Chains.** Chains are expressed by `from`, not by order. cxy sorts the calls so that each input
  exists before it is read.
- **Outputs.** `output` is a path in the build tree. It is the path that `#include` uses.
- **`into`.** It names a component as `cxy.toml` does: `lib`, `bin`, `lib.NAME` or `bin.NAME`.
  That component gets the output's directory among its include directories. An entry without
  `into` is an intermediate, which another entry must read.
- **Why the entries are top-level.** In the `[lib]` table that `[layout]` describes, any subtable
  is read as a named library, so `[lib.configure]` would be a library called `configure`. An
  intermediate also belongs to no component.
- **Why tables, not arrays.** Tables merge one setting at a time in `import --update`, as
  conditional settings do.

### Paths

- **Inputs.** An `input` is relative to the project root, like every other path in `cxy.toml`. It
  must be inside the project, outside `layout.build`, and exist. It must not have a C++ suffix,
  since cxy would compile, format or lint it. Name it `version.h.in` instead.
- **Outputs.** An output goes in `<binary dir>/configured/<target>/<output>`, such as
  `configured/core_lib/app/version.h`. An intermediate goes in `configured/_steps/<output>`. No
  component name can start with `_`, so that directory can't collide with a target's.
- **Managed builds.** The binary directory is `build/cxy/<type>/`, so Debug and Release builds
  have separate outputs and never overwrite each other's.
- **Exports.** The binary directory is wherever colleagues build.
- **Include directories.** cxy adds `configured/<target>` to the component's include directories:
  - a library: `PUBLIC`, or `INTERFACE` for a header-only one;
  - a program: `PUBLIC` on its object library, so the tests that link it see the headers, and
    `PRIVATE` on the program itself.
- **Generated sources.** In phase 1, an output with a source suffix is an error. Later, it could
  be added to the component's sources.
- **Source tree.** Writing into the source tree can't be expressed. An output is a relative path
  with no `..`, so it always lands in the build tree. Generated files in the source tree make Git
  dirty, and Debug and Release builds would overwrite each other. Format and lint would also pick
  them up. A project that commits its generated header needs no entry at all.

### Values

- **Every variable has a value in cxy.toml.** Every variable that a template uses must be set in
  `[configure.values]`, or in a `[when]` table, or be one of the built-in values below. Nothing
  else comes from CMake, such as `CMAKE_SYSTEM_NAME`. A template therefore configures the same in
  a managed build and an export, and cxy can tell what it will write without running CMake.
- **Built-in values.** cxy gives every template these, from `[package]`. A value in
  `[configure.values]` or a `[when]` table overrides one.
  - `PROJECT_NAME`, the package name.
  - `PROJECT_VERSION`, and `PROJECT_VERSION_MAJOR`, `_MINOR`, `_PATCH` and `_TWEAK`: the numbers
    that the version starts with, up to four, which the generated `project()` call gets as its
    `VERSION`. Only the parts that the version has are set, so a template with
    `@PROJECT_VERSION_PATCH@` and version `1.4` is an error, not an empty patch number. A version
    that doesn't start with a number sets none of them, and `project()` gets no `VERSION`.
  - `CXY_VERSION`, the version as written, with any suffix that CMake doesn't allow, such as
    `-rc1`. The generated function sets it; `project()` sets the others.
- **Types.** A value is a string, an integer or a boolean.
  - Strings are literal text. A `${` in one is escaped in the generated `set()`, so that a later
    pass with `substitute = "all"` sees it.
  - Integers are written in decimal.
  - `true` and `false` become `1` and `0`, which suit `@VAR@` inside `#if`, `#cmakedefine` and
    `#cmakedefine01`.
- **Names.** Keys are plain variable names, without the `@`s, since one value serves `@X@`,
  `${X}` and `#cmakedefine X`. They may use the characters CMake allows between `@`s: letters,
  digits, `_`, `/`, `.`, `+` and `-`. A name such as `"my-app_FULL_VERSION"` needs quotes in TOML.
- **Scope.** The values are set, and the files configured, inside a function that cxy generates.
  The values are local to it, so a value named `PROJECT_NAME` or `BUILD_SHARED_LIBS` changes
  nothing else in the build, and no names need to be reserved. This works with any CMake that
  cxy supports, where `block()` would need 3.25.
- **Checking templates.** cxy finds each template's references with CMake's own patterns, which
  are regular expressions, not a parser:
  - `@NAME@` with `re.finditer(r"@[A-Za-z_0-9/.+-]+@")`, as above;
  - `${NAME}` when `substitute = "all"`. A nested `${${NAME}}` is an error;
  - `#cmakedefine NAME` and `#cmakedefine01 NAME`.

  Every name must be set. Otherwise it is an error, since CMake would quietly write nothing.
  `#cmakedefine` of a name that only a `[when]` table sets is fine: elsewhere it becomes
  `#undef`.
- **Checking chains.** Since every value is known, cxy performs each step in Python, with the same
  substitution, and checks the next step's input. A missing `Demo_FULL_VERSION` is found in the
  intermediate, without reasoning about nesting.
- **`[when.X.configure.values]`.** These tables replace single values, as `shared` does:
  - Two tables that can both apply must agree, which `can_both_hold` checks.
  - A condition on `build_type` is an error, since exports configure once for every
    configuration.
  - Managed builds resolve the values in Python. Exports write `if()` blocks.

### Options

| Key | Values | CMake |
|---|---|---|
| `substitute` | `"at"` (default) | `@ONLY` |
| | `"all"` | CMake's default: `@VAR@` and `${VAR}` |
| | `"none"` | `COPYONLY`; `#cmakedefine` is left alone too |
| `escape-quotes` | `false` (default), `true` | `ESCAPE_QUOTES` |

- **Why `"at"` is the default.** C++ rarely contains `@NAME@`, but it can contain `${`, for
  example in raw strings. Import writes `substitute` whenever it differs.
- **`NEWLINE_STYLE`.** It isn't offered in phase 1. Compilers don't care, and import warns that
  it is left out.
- **What two-step chains are for.**
  - Building a variable name from another variable, as in `@@PROJECT_NAME@_FULL_VERSION@`.
  - A first pass with `@ONLY` that fills in values which themselves refer to `${VAR}`, then a
    second pass that expands those.
  - Copying one generated file to a second place or name. That is `substitute = "none"` with
    `from`.
  - In cxy most chains could be one step, since values are literal text. `from` exists so that
    import can reproduce a project faithfully.
- **What isn't covered.** The other common pattern regenerates the header when building, for
  example from `git describe`. That is a custom command, which this design doesn't cover (Plan B2
  in `custom-build-logic.md`).

## Generated CMake

**Managed builds,** in `build/cxy/source/debug/CMakeLists.txt`, for the imported chain. The call
comes before the targets. `[when]` values are already resolved:

```cmake
# Configure the files that cxy.toml declares, with values local to this function.
function(cxy_configure_files)
  # cmake-lint: disable=C0103
  set(PROJECT_NAME "Demo")
  set(Demo_FULL_VERSION "1.4.9-r3")
  configure_file(
    "${ROOT_DIR}/include/demo/version.h.in"
    "${CMAKE_CURRENT_BINARY_DIR}/configured/_steps/version.h"
    @ONLY
  )
  configure_file(
    "${CMAKE_CURRENT_BINARY_DIR}/configured/_steps/version.h"
    "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib/demo/version.h"
    @ONLY
  )
endfunction()
cxy_configure_files()

add_library(core_lib STATIC ...)
target_include_directories(core_lib PUBLIC "${ROOT_DIR}/include")
target_include_directories(core_lib PUBLIC "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib")
```

A program's directory goes on its object library, `PUBLIC`, and on the program, `PRIVATE`.

**Export,** at the project root. It is the same, except for two things:

- Inputs are relative paths, which CMake resolves against the project root.
- Values from `[when]` tables come in `if()` blocks after the unconditional ones, inside the
  function.

```cmake
function(cxy_configure_files)
  set(CONFIG_DIR "~/.config/demo")
  if(WIN32)
    set(CONFIG_DIR "%APPDATA%/demo")
  endif()
  configure_file(
    "include/demo/version.h.in"
    "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib/demo/version.h"
    @ONLY
  )
endfunction()
cxy_configure_files()
...
target_include_directories(core_lib PUBLIC "include")
target_include_directories(core_lib PUBLIC "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib")
```

No `ROOT_DIR` is needed in exports. Installing headers will need `$<BUILD_INTERFACE:…>` around
the build-tree directory once `cxy package` installs headers.

## Integration

- **Stamps.** Nothing new is needed.
  - Values are in the generated text, so changing one reconfigures.
  - Ninja reruns CMake when a template changes.
  - `--fresh` doesn't touch configured files, and an unchanged output keeps its timestamp.
- **Format and lint.**
  - `Workspace.files()` leaves out declared inputs, even ones named on the command line.
    Otherwise gersemi would format `config.h.cmake`, since its suffix is `.cmake`.
  - Outputs are in the build tree, so they are never project files.
  - clang-tidy and clangd find the configured directories through the compile database. As with
    CMake, an editor shows the include as missing until the first configure.
- **Isolated tests.**
  - Their targets get every component's `configured/<target>` directory, as they get
    `include_directories` now.
  - `closure.included_files` maps an include that matches an `output` to the input at the start
    of its chain. The template's own includes are then followed, and `version.cpp` is found by
    name as usual.
  - Generated sources aren't compiled into isolated tests in phase 1, which is documented.
- **Sources.** `Project.sources()` needs no change: inputs have no C++ suffix, and the manifest
  maps outputs to inputs.
- **Checking.** The checks that read templates run in `_prepare` and `export`, before any tool
  runs. `Manifest.parse` can't read files.

## Import

- **Phase 1:**
  - Report include directories inside import's build tree as a problem, rather than dropping them
    silently. The message says to declare the files in `[configure.files]`.
  - With `--update`, drop that problem, and the foreign-source problem, when your `cxy.toml`
    declares an output into the matching component. A generated include directory matches when
    its path below the build tree equals a declared `output`. A generated source matches when its
    path ends with the `output`.
  - A first import still reports the problems. `--force` writes the file, you declare the
    entries, and later updates stay clean.
- **Phase 2: recover the calls, with a hook.**
  - Import already configures the project in place, with `-DCMAKE_PROJECT_INCLUDE=<hook>`. CMake
    includes that file at the end of every `project()` call, and the hook lists the targets after
    the top-level `CMakeLists.txt` has run.
  - The hook would also define a function named `configure_file`. A function with a built-in
    command's name replaces it for every later call, and the original stays reachable as
    `_configure_file`. The function reads the input, finds its `@NAME@` references with
    `string(REGEX MATCHALL)` and CMake's pattern, records the input, output, options, and each
    name with its value `${${NAME}}` where it is called, and then calls `_configure_file`. The
    build is unchanged.
  - A chain needs no reasoning about nesting: when the second call runs, its input, the first
    call's output, already exists, so its references are found as written.
  - This was tried with CMake 3.28, on the chain above: it recorded `PROJECT_NAME=Demo` for the
    first call and `Demo_FULL_VERSION=1.4.9-r3` for the second.
  - Only calls whose input is in the project, or was written by an earlier recorded call, are
    kept, which leaves out CMake's own modules. Calls before `project()` are missed, which is
    rare.
  - Replacing a built-in command works but isn't documented. If a CMake stops allowing it, the
    hook records nothing and import reports the generated files as problems, as in phase 1.
  - Paths map as follows:

    | The call's path | Becomes |
    |---|---|
    | An input in the project | `input` |
    | An input that an earlier call wrote | `from` |
    | An output in a target's build-tree include directory | `into`, with `output` relative to that directory |
    | An output elsewhere in the build tree that a later call reads | An intermediate |
    | An output in the source tree, or one that nothing reads | A problem |

  - Options map too: `@ONLY` becomes `"at"`, `COPYONLY` becomes `"none"` and `ESCAPE_QUOTES`
    becomes `escape-quotes`.
  - Entries are named after their outputs, such as `version`, and an intermediate gets
    `-step`, such as `version-step`.
  - A variable that isn't set where a template is configured gets an empty value, with a
    warning, since that is what CMake writes.
  - A call whose output nothing includes or reads is left out with a warning. Calls on
    templates outside the project, such as CTest's, are ignored.
  - Values come from the hook's record, as strings. Two calls that see different values for the
    same name are a problem, since `[configure.values]` holds one value for each name.
- The merge needs nothing new: entries and values are tables.

## Validation

At parse time:

- unknown keys;
- a bad entry or value name;
- neither or both of `input` and `from`;
- `from` naming no entry;
- a cycle, such as `a from b from a`, which is reported like library cycles;
- an absolute output, or one with `..`;
- an `into` naming no component, or `lib` when there are `[lib.NAME]` tables;
- an intermediate that nothing reads ("configure.files.x has no `into`, and no entry reads it");
- two entries writing the same place;
- a value that isn't a string, integer or boolean;
- a `[when]` value with a `build_type` condition;
- two `[when]` tables that can both apply and set a value differently.

Before building:

- a missing input, or one that is a directory;
- an input with a C++ suffix, or inside `layout.build`;
- an output with a source suffix;
- an output whose include path is also a project header in the component's include directories
  ("app/version.h would be hidden by include/app/version.h");
- a template variable that nothing sets, in a project input or, by performing the steps, in an
  intermediate;
- a nested `${${NAME}}` with `substitute = "all"`.

## Alternatives rejected

- **An array of tables, `[[configure]]`, in call order.** `import --update` treats an array as one
  value, so any edit conflicts with any upstream change. Steps would also refer to each other by
  position.
- **Outputs as keys, `[configure.files."app/version.h"]`.** These need quoting. They can't express
  `version.h -> version.h` with the same file name in two places. Renaming an output becomes a
  removal and an addition.
- **Entries per component, `[lib.core.configure]`.** This breaks the `[lib]` table of `[layout]`,
  and gives intermediates no home.

## Size and phases

Conditional settings phase 1 counts as 1.0.

1. **The feature, 0.6 to 0.8.**
   - Parsing, values with `[when]`, and the checks.
   - The managed and exported CMake.
   - Checking templates, and performing chains, in a new `configuring.py`.
   - Leaving inputs out of format and lint.
   - Isolated tests' include directories and the closure mapping.
   - Import's build-tree problem and dropping it with `--update`.
   - The README.
   - Tests: the generated text for each option, chains and their order, every error, and an
     end-to-end build and export.
   - About 9 files.
2. **Import recovers the calls with the hook, 0.3 to 0.5.**
3. **Later, if asked for, about 0.1 to 0.2 each:**
   - generated sources, and in isolated tests;
   - files in `[when]` tables;
   - `newline`;
   - writing into the source tree.

Other generated files, such as protobuf's, would get sections of their own, if cxy supports them
at all. `[configure]` is only for `configure_file`.

## Decisions

1. **Names.** `[configure.files.NAME]` and `[configure.values]`.
2. **Values.** Every variable a template uses has a value in cxy.toml. The package's name and
   version are built in, as CMake's `PROJECT_NAME` and `PROJECT_VERSION` values, and as
   `CXY_VERSION` for the whole version; `[configure.values]` overrides them. The generated
   `project()` call gets the version.
3. **Scope.** Values are local to a generated function, not set in the directory scope or a
   `block()`.
4. **The real project.** Its second call fills in a variable whose name the first call built.
   `from` covers it, and it is supported for import, not taught.
5. **Generated sources.** Not in phase 1.

## Questions for review

1. **Source tree.** Should writing into the source tree stay impossible, or get an explicit
   opt-in such as `in-source = true`?
2. **Default substitution.** Is `"at"` the right default, although CMake's default is `"all"`?

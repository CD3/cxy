# Design: configured files

Status: proposed, for review. Nothing is implemented yet.

## Problem

The earlier proposal (`custom-build-logic.md`, Plan C) found templates by name: `version.hpp.in`
became `version.hpp`. A real project being imported calls `configure_file` twice in a chain, so
the second call's input is the first call's output, in the build tree. No naming rule can find
that. Each call should be declared in `cxy.toml`, by input and output, without allowing arbitrary
CMake code.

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
- **Unset variables.** A variable that isn't set becomes empty, without a warning.
- **`project(VERSION)`.** It accepts only up to four numeric parts, so `1.0.0-rc1` is rejected.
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
name = "app"
version = "1.4.0-rc1"

[lib.core]
sources = "src/core"
include = "include"

[bin.app]
sources = "src/app"

[configure.values]
APP_DEFAULT_PORT = 8080
APP_ENABLE_LOGGING = true            # 1, for #cmakedefine01 and #if
APP_CONFIG_DIR = "~/.config/app"
APP_LOG_DIR = "${APP_CONFIG_DIR}/logs"

[when.windows.configure.values]
APP_CONFIG_DIR = "%APPDATA%/app"

# One step: #include "app/version.h"
[configure.files.version]
input = "include/app/version.h.in"
output = "app/version.h"
into = "lib.core"

# Two steps. The first fills @APP_LOG_DIR@ and leaves ${APP_CONFIG_DIR},
# and the second fills that in.
[configure.files.build-info-template]
input = "cmake/build_info.h.in"
output = "build_info.h"              # an intermediate, in no include directory

[configure.files.build-info]
from = "build-info-template"
output = "build_info.h"
into = "bin.app"
substitute = "all"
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
- **Generated sources.** An output with a source suffix is added to the component's sources. It
  is an error for a header-only library.
- **Source tree.** Writing into the source tree can't be expressed. An output is a relative path
  with no `..`, so it always lands in the build tree. Generated files in the source tree make Git
  dirty, and Debug and Release builds would overwrite each other. Format and lint would also pick
  them up. A project that commits its generated header needs no entry at all.

### Values

- **Types.** A value is a string, an integer or a boolean.
  - Strings are passed as they are, quoted with `cmake.quote()`.
  - Integers are written in decimal.
  - `true` and `false` become `1` and `0`, which suit `@VAR@` inside `#if`, `#cmakedefine` and
    `#cmakedefine01`.
- **Names.** Names are C identifiers. They must not start with `CMAKE_`, `CXY_` or `PROJECT_`.
  They must not be `ROOT_DIR`, `BUILD_TESTING` or `BUILD_SHARED_LIBS`, since they are set in the
  directory scope.
- **From `[package]`.**
  - `project()` gets `VERSION` from the numeric start of `package.version`, so `1.4.0-rc1` gives
    `1.4.0`.
  - That gives `PROJECT_NAME`, `PROJECT_VERSION` and its parts.
  - `CXY_PACKAGE_VERSION` holds the whole string. It is written only if a template uses it.
  - A template that uses `PROJECT_VERSION*` is an error if the version has no numeric start. It
    gets a warning if the version has a suffix, which `PROJECT_VERSION` drops.
- **Checking templates.** cxy reads each project input for `@VAR@`, for `${VAR}` when
  `substitute = "all"`, and for `#cmakedefine` and `#cmakedefine01`.
  - Every name must be set in `[configure.values]`, in a `[when]` table, or come from
    `[package]`. Otherwise it is an error, since CMake would quietly write nothing.
  - `#cmakedefine` of a name that only a `[when]` table sets is fine: elsewhere it becomes
    `#undef`.
  - Other CMake variables are errors that explain why:
    - `CMAKE_BUILD_TYPE` is empty with multi-config generators.
    - `PROJECT_SOURCE_DIR` and the like point at `build/cxy/source/<type>` in managed builds.
  - Inputs that are other entries' outputs aren't checked.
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
- **`NEWLINE_STYLE`.** It isn't offered in phase 1. Compilers don't care, and import reports it as
  a problem.
- **What two-step chains are for.**
  - A first pass with `@ONLY` that fills in values which themselves refer to `${VAR}`, then a
    second pass that expands those, as in the example.
  - Copying one generated file to a second place or name. That is `substitute = "none"` with
    `from`.
  - In cxy most chains collapse into one step, since values are literal text. `from` exists so
    that import can reproduce a project faithfully.
- **What isn't covered.** The other common pattern regenerates the header when building, for
  example from `git describe`. That is a custom command, which this design doesn't cover (Plan B2
  in `custom-build-logic.md`).

## Generated CMake

**Managed builds,** in `build/cxy/source/debug/CMakeLists.txt` on Linux. The calls come after
`find_package` and before the targets:

```cmake
project(app VERSION 1.4.0 LANGUAGES CXX)
...
get_filename_component(ROOT_DIR "../../../.." ABSOLUTE)
...
set(APP_DEFAULT_PORT "8080")
set(APP_ENABLE_LOGGING "1")
set(APP_CONFIG_DIR "~/.config/app")
set(APP_LOG_DIR "\${APP_CONFIG_DIR}/logs")
configure_file(
  "${ROOT_DIR}/include/app/version.h.in"
  "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib/app/version.h"
  @ONLY
)
configure_file(
  "${ROOT_DIR}/cmake/build_info.h.in"
  "${CMAKE_CURRENT_BINARY_DIR}/configured/_steps/build_info.h"
  @ONLY
)
configure_file(
  "${CMAKE_CURRENT_BINARY_DIR}/configured/_steps/build_info.h"
  "${CMAKE_CURRENT_BINARY_DIR}/configured/app/build_info.h"
)

add_library(core_lib STATIC ...)
target_include_directories(core_lib PUBLIC "${ROOT_DIR}/include")
target_include_directories(core_lib PUBLIC "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib")
...
target_include_directories(app_app PUBLIC "${CMAKE_CURRENT_BINARY_DIR}/configured/app")
target_include_directories(app PRIVATE "${ROOT_DIR}/src/app" "${CMAKE_CURRENT_BINARY_DIR}/configured/app")
```

**Export,** at the project root. It is the same, except for two things:

- Inputs are relative, which resolves against the project root, also under `add_subdirectory`.
- Values from `[when]` tables come in `if()` blocks after the unconditional ones.

```cmake
set(APP_CONFIG_DIR "~/.config/app")
if(WIN32)
  set(APP_CONFIG_DIR "%APPDATA%/app")
endif()
configure_file(
  "include/app/version.h.in"
  "${CMAKE_CURRENT_BINARY_DIR}/configured/core_lib/app/version.h"
  @ONLY
)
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
- **Phase 2: recover the calls.**
  - Import configures with `--trace-expand --trace-format=json-v1 --trace-redirect=<file>` and
    reads the `configure_file` lines. This needs checking.
  - These are expanded arguments, not CMake code, so this keeps the rule against parsing CMake.
  - The trace includes Conan's files too and can be large, but it is read once, as a stream.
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
  - For values, import reads the names that each template uses. `PROJECT_*` needs nothing. Cache
    entries, which include `option()`, come from the cache reply that import already reads; `ON`
    and `OFF` become booleans. Anything else is a problem that names the variable and the
    template.
  - Following `set()` calls through the trace would be a small CMake interpreter, so it is out.
- The merge needs nothing new: entries and values are tables.

## Validation

At parse time:

- unknown keys;
- a bad entry or value name, or a reserved value name;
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
- an output with a source suffix into a header-only library;
- an output whose include path is also a project header in the component's include directories
  ("app/version.h would be hidden by include/app/version.h");
- a template variable that nothing sets;
- a template that uses a CMake variable that cxy doesn't allow;
- a template that uses `PROJECT_VERSION*` when the version has no numeric start;
- a warning when a string value is a CMake false constant, such as `"OFF"` or `""`, and a
  `#cmakedefine` tests it.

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
   - The managed and exported CMake, including `project(VERSION)`.
   - Checking templates, which would be a new `configuring.py`.
   - Leaving inputs out of format and lint.
   - Isolated tests' include directories and the closure mapping.
   - Import's build-tree problem and dropping it with `--update`.
   - The README.
   - Tests: the generated text for each option, chains and their order, every error, and an
     end-to-end build and export.
   - About 9 files.
2. **Import recovers the calls from the trace, 0.3 to 0.5.**
3. **Later, if asked for, about 0.1 to 0.2 each:**
   - files in `[when]` tables;
   - `newline`;
   - generated sources in isolated tests;
   - writing into the source tree.

## Questions for review

1. **Names.** Are `[configure.files.NAME]` and `[configure.values]` right, given the
   `cxy configure` command? The alternatives are `generated-files` or `configured-files`.
2. **Source tree.** Should writing into the source tree stay impossible, or get an explicit
   opt-in such as `in-source = true`?
3. **CMake variables in templates.** Beyond `PROJECT_*`, should templates be allowed a short list
   that is the same in managed and exported builds, such as `CMAKE_SYSTEM_NAME` and
   `CMAKE_CXX_COMPILER_ID`? And should there be a root-directory variable?
4. **Versions.** Should the whole version be `CXY_PACKAGE_VERSION`? Should every project get
   `project(VERSION)`, or only those with templates?
5. **Default substitution.** Is `"at"` the right default, although CMake's default is `"all"`?
6. **Variable scope.** Should values be set in the directory scope, with reserved names, or inside
   `block()`, which needs CMake 3.25 rather than 3.24?
7. **The real project.** What does the imported project's second `configure_file` do? Does `from`
   with `substitute` cover it?
8. **Generated sources.** Should a configured `.cpp` be in phase 1, or wait?

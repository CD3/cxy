# Design: build logic that cxy.toml can't describe

Status: proposed, for review. Nothing is implemented yet.

## Problem

Real projects need a little logic of their own that `cxy.toml` can't describe: a version header
made with `configure_file`, sources made by protobuf or a project's own script, or
`find_package` for a library that Conan doesn't supply. cxy should support common layouts that
follow good practice, not every build in the wild, but it needs some way for a project to add
what it can't describe, without giving up `cxy export` for colleagues who don't use cxy.

## Which cases are worth serving

| Case | How common in well-kept projects | Best served by |
|---|---|---|
| Version or config header (`configure_file(version.hpp.in …)`, `#cmakedefine01`) | Very common; often the only CMake trick a tidy project has | A declarative feature (Plan C) |
| Code generators (protobuf and gRPC, flatbuffers, a project's own script) | Common in services; protobuf far ahead | An escape hatch; Conan's protobuf ships `protobuf_generate()` |
| `find_package` for libraries Conan doesn't supply (`Threads`, `OpenGL`, SDKs) | Moderate; `system-libs` and `[when]` cover the simple ones | An escape hatch |
| Embedded resources (shaders, certificates) | Moderate; C++26 `#embed` will remove most of the need | An escape hatch, or a generator |
| Platform checks (`check_include_file`, `check_symbol_exists`) | Mostly legacy; `__has_include` and `[when]` cover modern code | Never declarative |
| Custom compile steps or per-file flags | Rare, and rarely good practice | An escape hatch, or nothing |
| Install rules and packaging | Needed | `cxy install` and `cxy package`, which are planned; never hooks |

## Facts that constrain every plan

- **The managed `CMakeLists.txt` is not in the project root.** It is in
  `build/cxy/source/<type>/`, so in managed builds `CMAKE_SOURCE_DIR`, `PROJECT_SOURCE_DIR` and
  `CMAKE_CURRENT_SOURCE_DIR` point there; only the generated `ROOT_DIR` points at the project.
  In an export, paths are relative to the root and `ROOT_DIR` doesn't exist. User CMake must use
  `${CMAKE_CURRENT_LIST_DIR}`, or a root variable that cxy defines in both, or a relative
  `configure_file` input would resolve against the wrong directory, and only in managed builds.
- **Stamps:** `_configure` hashes the generated text, Conan's files, tool versions and the
  environment. CMake reconfigures by itself when an `include()`d file or `configure_file` input
  changes, but not with `--fresh`, so cached results such as `check_*` go stale. Hashing a user
  file into the cmake stamp fixes that.
- **Isolated tests** compile sources directly without linking the libraries, so include
  directories that user code adds to a library don't reach them, and `closure.included_files`
  ignores headers outside the project tree.
- **Lint and format** are mostly unaffected: generated `.cpp` files aren't linted, since they
  aren't project files, generated include directories reach clang-tidy and clangd through the
  compile database, and templates such as `version.hpp.in` aren't C++ by suffix.
- **Target names** (`<name>_lib`, `<name>`, `<name>_app`) become public the moment user code
  refers to them.

## Plan A: a CMake file of the project's own, included into the generated CMakeLists

```toml
[cmake]
include = "cmake/extra.cmake"   # one file; not allowed in [when]
```

```cmake
# cmake/extra.cmake
configure_file("${CMAKE_CURRENT_LIST_DIR}/../include/app/version.hpp.in"
               "${CMAKE_CURRENT_BINARY_DIR}/generated/app/version.hpp" @ONLY)
target_include_directories(core_lib PUBLIC "${CMAKE_CURRENT_BINARY_DIR}/generated")
protobuf_generate(TARGET core_lib PROTOS "${CMAKE_CURRENT_LIST_DIR}/../proto/api.proto")
```

- **Where:** one `include()` at the end of `cmakelists()`, after the tests, when every package is
  found and every target exists. Managed builds include `${ROOT_DIR}/cmake/extra.cmake`; exports
  `cmake/extra.cmake`. A second point, before the targets, can come later if needed.
- cxy defines a root variable in both builds when `[cmake]` is used, and `project()` gets
  `VERSION` from `package.version`, so `@PROJECT_VERSION@` works.
- **Stamps:** the file's digest goes in the cmake stamp, so a change gives a fresh configure.
- **Isolated tests** get the libraries' include directories and definitions through
  `$<TARGET_PROPERTY:core_lib,INTERFACE_INCLUDE_DIRECTORIES>` and the like, so generated headers
  work there. Generated sources don't, which is documented.
- **Export** works as it is, since the result is CMake: colleagues build exactly what cxy builds.
  Export notes that the file is part of the build.
- **Import** can't translate CMake code into the file. Its problems about generated sources,
  find modules and custom commands can point to the file, and become warnings once it exists,
  so that `import --update` doesn't need `--force` forever. It never writes the file. The merge
  keeps the `[cmake]` key, which only you have.
- **Trust:** the file is the project's own code, as trusted as its C++.
- **Risks:** target names become a promise; users write `CMAKE_SOURCE_DIR`, which breaks only in
  managed builds (cxy can warn); the file can contradict the manifest; and it weakens the
  pressure to stay declarative, so the README should present it as an escape hatch.
- **Size:** 4 to 6 files, about a third of conditional settings phase 1.

## Plan B: Python

**B1: hooks that cxy calls at pipeline stages**, such as `pre-configure = "tools/hooks.py:gen"`.
cxy can't know what a hook reads, so it reruns on every build unless users declare inputs and
outputs. Exported projects can't call it, cxy's own Python and packages leak into user code, and
the hook API needs keeping stable. Not recommended.

**B2: generator commands declared in cxy.toml, run by the build:**

```toml
[[generate]]
command = ["python", "tools/gen_tables.py", "${input}", "${output}"]
inputs  = ["data/tables.csv"]
outputs = ["tables.cpp"]          # in the build tree
into    = "lib.core"
```

Each becomes `add_custom_command(OUTPUT … DEPENDS …)` and `target_sources` on the component, so
Ninja decides when to run it. Managed builds pass cxy's Python; exports use
`find_package(Python3 COMPONENTS Interpreter)`, so colleagues need only Python. It is
`add_custom_command` spelled in TOML, which Plan A already allows, so it is worth building only
if many projects write the same thing. About 0.6 of phase 1.

## Plan C: configured headers and sources, by convention

A file in a component's directory, or its include directory, named like a C++ file plus `.in`,
such as `include/app/version.hpp.in`, is a template. cxy configures it with `@ONLY` into the
build tree at the same relative path, so `#include "app/version.hpp"` works, adds that directory
to the component's include directories, and compiles a configured `.cpp`.

```toml
[configure]
ENABLE_LOGGING = true        # for #cmakedefine01 ENABLE_LOGGING
DEFAULT_PORT = 8080

[when.windows.configure]
PATH_SEP = "\\"
```

`PROJECT_NAME`, `PROJECT_VERSION` and its parts come from `[package]`. `[configure]` can't depend
on the build type, since files are configured when CMake configures.

- Managed builds resolve `[when]` in Python as usual; exports use `if()` blocks.
- `Project.sources()` reports templates; `closure.included_files` maps `app/version.hpp` to its
  template, so isolated tests follow its includes.
- CMake reconfigures when a template changes, and the variables are in the generated text, so
  the stamps need nothing new.
- Import can stop reporting a generated file whose template is in the project. Recovering
  `[configure]` values, by recording `configure_file` calls in the import hook, is possible but
  fragile, and belongs to a later phase.
- **Risks:** `.in` files that aren't templates (unlikely, given the naming rule), versions such as
  `1.0.0-rc1` that CMake's `VERSION` rejects, and pressure to grow it into a CMake clone: it stops
  at templates.
- **Size:** 7 to 9 files, 0.5 to 0.8 of phase 1.

## Comparison

| | A: CMake include | B1: Python hooks | B2: declared generators | C: templates |
|---|---|---|---|---|
| Version and config headers | Yes, by hand | Yes | Awkwardly | Yes, without code |
| Protobuf, generators, odd packages | Yes | Partly | Generators only | No |
| Export works without cxy | Yes, identically | No | Yes, with Python | Yes |
| Stamps | One digest | Inputs must be declared | Ninja | Nothing new |
| Isolated tests | Headers only | Unclear | Needs care | Yes |
| Import | A place to point problems to | Nothing | Some custom commands | Recognises templates |
| New public API | Target names, root variable | A Python API | A TOML schema | A TOML schema, the `.in` rule |
| Fits a declarative, good-practice tool | Weakly | No | Moderately | Strongly |
| Effort (phase 1 = 1.0) | 0.25 to 0.35 | 1.0 or more | About 0.6 | 0.5 to 0.8 |

## Recommendation

1. **First, Plan A, kept minimal:** one include file at the end, a root variable in both builds,
   its digest in the stamp, `project(VERSION)`, include directories for isolated tests, target
   names documented as stable, and import's problems pointing to the file.
2. **Next, Plan C's templates,** if what people write in their include files is mostly version
   headers. A project that needs only a version header shouldn't need CMake.
3. **Defer B2** unless many projects write the same custom command. Protobuf may deserve its own
   feature first.
4. **Never:** B1, declarative platform checks, or install rules through hooks.

## Questions for review

1. Can `<name>_lib`, `<name>` and `<name>_app` be permanent public names, or should cxy publish
   them as variables, such as `${cxy_lib_core}`, so that they can change later?
2. Should the root variable be the existing `ROOT_DIR`, added to exports that use `[cmake]`, or a
   namespaced `CXY_ROOT`?
3. For `project(VERSION)`, should cxy use the numeric part of `package.version` and expose the
   whole string separately, or require numeric versions?
4. Once a project has an include file, should import's problems about generated or foreign
   files become warnings, given that cxy can't check that the file handles them?
5. Is one insertion point, after every target, enough?

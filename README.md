# cxy

A cargo-like project tool for C++, similar to [cppship](https://github.com/qqiangwu/cppship).
Rather than reinventing the wheel, `cxy` uses the
tools that people are already using to manage dependencies, configure builds, run
builds, format and check code. It even supports exporting projects to "standard"
Conan/CMake format so you can share it with people that don't want to use it.

## Features

- Simple interface makes it easy to create new projects, build existing projects, run the unit tests, etc.
   - Create and setup a new project with `cxy new <PROJECT_NAM>`
   - Build and run tests with one command, `cxy test`
- Interop with non-cxy projects. 
   - `cxy import` reads the CMake and Conan configuration for an existing project and writes `cxy.toml` file that can be used to build with `cxy`.
   - `cxy export` writes `CMakeLists.txt` and `conanfile.py` that can be used to build the project without `cxy`.
   - `cxy package` makes a Conan package of the project, which other projects, with cxy or without, can require.
   - `cxy recipe` adds the project's version to an index of Conan recipes laid out as conan-center-index, for a private index or a pull request.
   - `cxy import --update` re-imports a project and merges changes into an existing `cxy.toml`.
   - This is essential for my use case (working with non `cxy` users) and a requirement for any tool that want to gain adoption in this space in my opinion.

## Basic Usage

`cxy` reads `cxy.toml`, generates Conan and CMake
files, and drives Conan, CMake and Ninja. It also tracks the inputs for each step
and will skip steps whose inputs have not changed to reduce the edit-compile-run cycle time..

```sh
cxy new hello
cd hello
cxy run
cxy test -- "[some-tag]"   # arguments after -- go to the program
cxy build -D TRACE=1       # a definition for this build only, as if added to [build]
```

Commands: `new`, `init`, `import`, `configure`, `build`, `run`, `test`, `install`, `add`, `remove`, `fmt`, `lint`, `lock`, `export`, `clean`.

### On Windows

cxy uses whichever Visual C++ compiler is set up in the shell, so run it from the **x64 Native
Tools Command Prompt for VS 2022**, in the Start menu. The Developer Command Prompt and Developer
PowerShell set up the 32-bit compiler, while Conan builds the dependencies for 64-bit, so a build
fails to link with "library machine type 'x64' conflicts with target machine type 'x86'". If that
happened, run `cxy clean` in the right prompt, since CMake remembers the compiler it found.


## Why?

Because going from an idea for a library or application to a project that
compiles is a pain and going from a project that compiles to a project that uses
best practices is hard.

I had the idea for a tool like this after I wrote my first Rust project ([run-if](https://github.com/CD3/run-if))
and got to see how nice cargo is to work with. C++ does not have a "standard" package manager/build system,
but there are very good, widely-used tools that solve parts of the problem.
Tools exist to do everything that is needed for a complete cargo-like experience, they just have to be setup. Conan does a
good job managing dependencies and CMake is the defacto build configuration standard
whether we like it or not. Ninja is a fast build executor, and `clang-tools` can format and check code. `cxy` 
just brings these tools together in a simple, easy to use tool.

Before I started to write a tool I looked to see if something already existed
and found [cppship](https://github.com/qqiangwu/cppship). I started using it
for some hobby projects an really liked it. I soon ran into limitations that
made it not possible to use. I also could not use it on my exiting projects without
significantly reorganizing them, which ment it wasn't possible to use it on
projects I worked on but did not own (i.e. team projects at work).

A year later, after experimenting with using Claude Code to write tools do make common tasks at work simpler,
I decided to start `cxy` and see how it went. So far, it is working well.


### Why Python?

Because I like Python and it's already a requirement to use Conan. We don't really have to worry about
performance because most of the work is going to be in dependency resolution and compiling. `cxy` just
needs to write some configuration files and call commands. Python works great for that.

## cxy.toml

[Examples](docs/examples.md) show projects from the simplest to the more complicated.

```toml
[package]
name = "hello"
version = "0.1.0"
std = 20                   # standard C++; "gnu20" for GCC's and Clang's extensions

[dependencies]
spdlog = "1.14.1"
boost = { version = "1.86.0", options = { shared = false } }
# Win a version conflict for a direct dependency:
zlib = { version = "1.3.1", force = true }
# Replace the detected CMake names:
openssl = { version = "3.3.2", cmake = { package = "OpenSSL", targets = ["OpenSSL::SSL"] } }

[dev-dependencies]     # only for tests
catch2 = "3.7.1"       # or gtest, or both

[test]                 # optional
framework = "catch2"   # for tests that do not show which framework they use
separate = false       # whether each test file in tests/ is its own program
working-directory = "." # where tests run; by default, the build directory

[dependency-overrides] # versions of transitive dependencies
fmt = "10.2.0"

[tools]                # optional exact versions of formatters and linters, run with uv
clang-format = "18.1.8"

[build]                # optional, for everything compiled, tests included
defines = ["USE_SIMD", 'LOG_LEVEL="info"']
flags = ["-Wall"]      # passed to the compiler as they are
link-flags = ["-Wl,--as-needed"]  # passed to the linker as they are
system-libs = ["m"]    # libraries of the system, without -l or .lib

[lib]                  # optional, for the library
shared = true          # build a shared library; by default it is static
defines = ["HAVE_HDF5"]
flags = ["-O3"]
system-libs = ["dl"]
openmp = true          # compile and link with the compiler's OpenMP, and pass it on

[bin]                  # optional, for the application
defines = ["APP_NAME=\"hello\""]
link-flags = ["-static-libstdc++"]

[layout]               # defaults
lib = "lib"
src = "src"
include = "include"
tests = "tests"
build = "build"
test-patterns = ["*_test.cpp", "*.test.cpp"]
```

- `src/main.cpp` is the application. Other `src/` files are shared with the tests.
- A source matching `test-patterns` beside the code it tests becomes its own test program.
- Everything in `tests/` goes into one test program for each test framework, unless `separate` is
  set.
- Layout directories may coincide, for example `lib = "src"` and `include = "src"`.
- Definitions in `[lib]` reach whatever uses the library, since its headers may depend on them:
  the application and the tests. Those in `[bin]` reach the tests that use the application's
  code. Flags in `[lib]` and `[bin]` apply only to their own sources.
- `openmp = true` uses CMake's `FindOpenMP`, since OpenMP comes with GCC, Clang and MSVC rather
  than from Conan. Apple's Clang has none: set it in a `[when.'any(gcc, clang, msvc)']` table, or
  install libomp. Like definitions, a library's reaches whatever uses it.
- System libraries in `[lib]` are linked with whatever uses the library, and those in `[bin]`
  with the tests that use the application's code. Link flags in `[bin]` apply only to the
  application; libraries have none of their own, so use `[build]` for a shared library's.
- Definitions are `NAME` or `NAME=value`, without `-D`. Flags are not portable between compilers.
- On Windows, a shared library exports all its functions, so that it needs no export macros, but
  not its global variables.

### Settings for some platforms

`[when.'<condition>']` tables add settings that apply only on some platforms, with some
compilers, or in some build types:

```toml
[when.windows.build]
defines = ["WIN32_LEAN_AND_MEAN", "NOMINMAX"]

[when.msvc.build]
flags = ["/W4", "/permissive-"]

[when.'any(gcc, clang, apple-clang)'.build]
flags = ["-Wall", "-Wextra"]

[when.'build_type = "Debug"'.lib]
defines = ["TRACE"]

[when.'all(windows, msvc)'.lib.core]   # for [lib.core]
defines = ["CORE_USE_WINAPI"]

[when.windows.lib]
system-libs = ["ws2_32"]
extra-sources = ["lib/win32"]          # compiled only on Windows

[when.unix.lib]
shared = true                          # a shared library, except on Windows
extra-sources = ["lib/posix"]

[when.windows.dependencies]            # also dev-dependencies
wil = "1.0.240803.1"
```

- A condition is `windows`, `linux`, `macos` or `unix` (any system but Windows); `msvc`, `gcc`,
  `clang` or `apple-clang`; or `os`, `compiler` or `build_type` with a value as Conan names it,
  such as `os = "FreeBSD"`. `all(...)`, `any(...)` and `not(...)` combine them. `clang` is not
  Apple's Clang, as for Conan and CMake.
- Each table may have `build`, `lib` and `bin` tables, or `lib.NAME` and `bin.NAME` for named
  libraries and programs, with `defines`, `flags`, `link-flags` and `system-libs`. These are
  added to the others.
- Library tables may set `shared`, which replaces the library's own setting. It cannot depend on
  the build type, and two tables that can apply at once must agree.
- Library and program tables may have `extra-sources`, directories with more of their sources,
  compiled only then. A directory may be inside the component's own; its files are compiled only
  under that condition. The component needs sources of its own too, and tests cannot be in such a
  directory yet.
- It may also have `dependencies` and `dev-dependencies`, which are needed only then. A
  dependency is either always needed or needed under one condition, and cannot depend on the
  build type. `cxy add --when windows wil` adds one.
- cxy tests the conditions against the settings of the Conan profile it builds with. `cxy export`
  writes them as CMake conditions, such as `if(WIN32)` or `$<CONFIG:Debug>`, so the exported
  project chooses the same way. An exported library that is shared on some platforms gets its
  kind from those conditions, rather than from `BUILD_SHARED_LIBS` or Conan's `shared` option.
- Compiler conditions suit flags, which differ between compilers; system conditions suit
  definitions.

### Several libraries and programs

Named `[lib.NAME]` and `[bin.NAME]` tables replace the library and program that `[layout]`
describes, so one kind can be named while `[layout]` still describes the other:

```toml
[lib.core]
sources = "src/core"       # its sources and private headers
include = "include"        # its public headers; by default, the sources directory
shared = true              # also defines and flags, as in [lib]

[lib.io]
sources = "src/io"
uses = ["core"]            # libraries it links, which pass on their definitions

[bin.scatter]
sources = "apps/scatter"   # main.cpp here is the main file
include = "apps/include"   # more headers that its sources include, if any

[bin.convert]
main = "tools/convert.cpp" # a program may be only its main file
uses = ["io"]              # by default, every library
```

- The deepest directory decides where a file belongs, as with `[layout]`.
- Tests link every library and the code of every program, and find a program's `include`
  headers too.
- `cxy run --bin NAME` chooses the program to run, if there are several.
- A static library that a shared one uses is compiled as position-independent code.
- In exported files, `BUILD_SHARED_LIBS` and Conan's `shared` option choose the kind of library
  only if all libraries are alike. Otherwise each keeps its own kind.

### Configured files

A header made from a template with CMake's `configure_file`, such as a version header, is
declared in `[configure.files.NAME]`, with the values it uses in `[configure.values]`:

```toml
[configure.values]
LOGGING = true                         # 1, for #cmakedefine01 or #if
CONFIG_DIR = "~/.config/demo"

[when.windows.configure.values]        # replaces values on some platforms
CONFIG_DIR = "%APPDATA%/demo"

[configure.files.version]
input = "include/demo/version.h.in"    # the template, in the project
output = "demo/version.h"              # #include "demo/version.h"
into = "lib"                           # whose include directories have it: lib, bin, lib.NAME...
substitute = "at"                      # @VAR@ only, the default; "all" for ${VAR} too;
                                       # "none" to copy
```

- The output goes in the build tree, never the project, so Debug and Release builds each have
  their own.
- Every variable that a template uses must be in `[configure.values]`, or be one of the
  built-in values from `[package]`: cxy checks, since CMake would quietly write nothing. The
  values are local to the configuring, so they change nothing else in the build.
- The built-in values are `PROJECT_NAME`, `PROJECT_VERSION` and its parts
  (`PROJECT_VERSION_MAJOR`, `_MINOR`, `_PATCH`, `_TWEAK`), as CMake's `project()` sets them, and
  `CXY_VERSION`, the version as written. For version `1.4.0-rc1`, `PROJECT_VERSION` is `1.4.0`
  and `CXY_VERSION` is `1.4.0-rc1`. A value in `[configure.values]` replaces a built-in one.
- A template must not be named like C++, such as `version.h`, since cxy would also compile,
  format or lint it. `version.h.in` or `version.h.cmake` is fine.
- Configured sources, and files configured only on some platforms, aren't supported yet.
- For projects that configure a file twice, an entry can read another's output with
  `from = "NAME"` instead of `input`. The first entry then has no `into`. This is for importing
  such projects; one step is clearer.

## Dependencies

```sh
cxy add fmt                          # the newest release
cxy add fmt@11.0.2 spdlog            # fmt/11.0.2 works too
cxy add --dev trompeloeil            # only for tests
cxy add boost -o shared=false        # with a Conan option
cxy add fmt@10.2.0 --force-version   # win a version conflict
cxy add --override zlib@1.3.1        # version of an indirect dependency
cxy remove fmt                       # from whichever section it is in
```

These edit `cxy.toml`, keeping its comments, and update `cxy.lock`. If the dependencies cannot be
resolved, or a package does not have an option, nothing changes. Overriding a package that nothing depends on gives a warning.

## Locking

`cxy.lock` records the exact version and revision of every dependency. Building creates and
updates it, and keeps locked versions until you upgrade them. Commit it.

```sh
cxy lock                         # update it without building
cxy lock --upgrade               # newest versions that cxy.toml allows
cxy lock --upgrade-package fmt   # ...of one package
cxy lock --check                 # fail if it is out of date
cxy lock --profile default --profile windows   # for several platforms at once
cxy build --locked               # ...and likewise for other commands, for use in CI
```

Dependencies can differ between platforms, as with `[when.windows.dependencies]`, and a lock
covers only the platforms it was made for. Run `cxy lock` on each, which adds what is missing, or
lock them all at once with a Conan profile for each: locking resolves versions without building
anything, so it works for other systems and compilers. Changing dependencies in `cxy.toml`
removes entries that are not needed on the first of them.

`cxy export` needs the CMake names of every dependency, which Conan gives only where the package
is needed. Each build records those of conditional dependencies in `cxy.lock`. For a package that
has never been built, set them in `cxy.toml`:
`wil = { version = "...", cmake = { package = "wil", targets = ["WIL::WIL"] } }`.

## Testing

```sh
cxy test                           # everything
cxy test --test http               # only lib/net/http_test.cpp
cxy test --test http --isolated    # ...without compiling unrelated sources
cxy test --filter timeout          # only tests with this in their names
```

Test programs normally link the whole library. `--isolated` instead compiles only the sources
a test needs, so you can port code one file at a time after a breaking change. It finds them by
following includes, and assumes that `http.hpp` is implemented in `http.cpp`.

### Test frameworks

Catch2 (version 3) and gtest are supported. New projects use Catch2. To use gtest, add it:

```sh
cxy add --dev gtest
cxy remove catch2      # unless you want both
```

Either framework supplies `main()`, but your tests can define their own instead. gmock is linked
too, if the gtest package was built with it.

With both frameworks, for example while moving from one to the other, each test uses the one that
it includes, directly or through the project's headers:

- A test beside a source uses its own framework.
- `tests/` becomes two programs, such as `hello_tests_catch2` and `hello_tests_gtest`. Files that
  include neither framework are compiled into both.
- One file cannot include both. Each framework has a `main()`, and the linker might silently choose
  one, so that the other's tests never run.

If cxy cannot tell which framework some tests use, it stops and asks you to set `framework` in the
`[test]` section.

### Separate programs in `tests/`

```toml
[test]
separate = true
```

This makes each test file in `tests/` its own program, as tests beside sources always are. Use it if
files reuse the same test names, which is common in projects that were built that way, or to build
one file at a time. Linking takes longer, as there are more programs.

A test file is one that matches `test-patterns` or uses a macro such as `TEST` or `TEST_CASE`. The
others in `tests/` are helpers, such as a custom `main()`, and are compiled into every program.

### Working directory

Tests run in the build directory, such as `build/cxy/debug`, wherever you call `cxy test` from, so
that files they write stay out of the source tree. If tests read files by relative path, choose a
directory relative to the project root:

```toml
[test]
working-directory = "tests/data"
```

Relative paths in arguments to the tests, such as for a report, are relative to that directory too.
`ctest` uses the same directory, including in exported projects: `ctest --test-dir build/cxy/debug`
works after building.

### Choosing tests

`--test` takes the name of a test program. For a test with its own program, it also takes the
test's path or name, or the name of the source it tests. `tests` means everything in `tests/`. If
that is one program, use `--filter` to run only some of it. `--test` may be repeated.

`--filter` works with either framework. It ignores case with Catch2 but not with gtest. It need not
match something in every program, but `cxy test` fails if it matches nothing at all, which gtest
alone would call a success.

Arguments after `--` go to the test programs unchanged, so they depend on the framework:

```sh
cxy test -- "[some-tag]"                  # Catch2
cxy test -- --gtest_filter='Suite.*'      # gtest
```

If the tests use both, choose some with `--test` first: the frameworks take different arguments.

### CTest

`cxy test` runs the test programs directly. `cxy test --ctest` runs them with CTest instead, which
starts a process for each test case. That is slower, but a crash loses only that test, and CTest has
features such as timeouts and running failed tests again:

```sh
cxy test --ctest                          # --test and --filter work too
cxy test --ctest --jobs 8                 # run tests in parallel
cxy test --ctest -- --rerun-failed        # arguments after -- go to CTest
cxy test --ctest -- --timeout 10
```

Tests run one at a time unless you use `--jobs`: those that write the same file could interfere with
each other. `--filter` considers case here, whichever the framework.

## Formatting

```sh
cxy fmt                       # the whole project
cxy fmt lib CMakeLists.txt    # some of it
cxy fmt --check               # change nothing; fail if anything needs formatting
cxy fmt --diff                # ...and show what would change
```

| Files | Tool | Configuration |
|---|---|---|
| C++ | clang-format | `.clang-format` |
| `CMakeLists.txt`, `*.cmake` | gersemi | `.gersemirc` |
| `conanfile.py` | ruff | `ruff.toml` or `pyproject.toml` |

In a project that does not use cxy, this covers every file in the git repository that is not
ignored. Without git, it covers the current directory. A tool with no configuration uses its
defaults, and cxy says so.

## Linting

```sh
cxy lint                      # the whole project; fails if there are any problems
cxy lint lib CMakeLists.txt   # some of it
cxy lint --fix                # fix what the tools can, then report the rest
cxy lint --deep               # add slower static analysis
```

| Files | Tool | Configuration |
|---|---|---|
| C++ | clang-tidy | `.clang-tidy` |
| C++, with `--deep` | cppcheck | |
| `CMakeLists.txt`, `*.cmake` | cmake-lint, if installed | `.cmake-format.yaml` and others |
| `conanfile.py` | ruff | `ruff.toml` or `pyproject.toml` |

clang-tidy and cppcheck are not installed with cxy: install them or pin them in `[tools]`. The
versions of cppcheck and cmake-lint to pin are those of the Python packages `cppcheck` and
`cmakelang`.

The C++ tools need `compile_commands.json`. cxy configures its own projects to get one. It never
configures other projects: it searches the usual build directories, or use `--build-dir`. If there
is none the C++ files are not checked, and the command fails.

Project configuration can run code: cmake-lint reads `.cmake-format.py`, and gersemi can load
extensions. Be careful when checking a project that you do not trust.

## Installing

```sh
cxy install                   # build with optimizations, and install to ~/.local
cxy install --prefix /opt/app # or elsewhere
```

- The programs go in `bin/` under the prefix, as uv and pipx put theirs in `~/.local/bin`. The
  project's shared libraries that they use go in `lib/`, or beside them on Windows, and the
  programs find them there.
- CMake does the installing, with `install()` rules in the generated `CMakeLists.txt`, so an
  exported project installs the same way: `cmake --install build/Release --prefix ...`. Static
  and import libraries and the libraries' headers are in its `development` component, which
  `cxy install` leaves out.
- Shared libraries from Conan packages are not installed. Packages are static by default; cxy
  warns when one is shared.
- Nothing is recorded for uninstalling yet; CMake lists what it installed in
  `install_manifest.txt` in the build directory.

## Editors

Language servers based on clangd, as in Neovim, Helix, Vim with ALE or coc.nvim, VS Code's clangd
extension, Zed and others, work in a cxy project without setup. Every build, test, run or lint
copies the compile database to `build/compile_commands.json`, where clangd looks by itself:

```sh
cxy configure   # write it without compiling anything, such as after cloning
```

- It is the database of the last build configured, Debug or Release, and covers sources and tests.
  clangd infers the flags of headers from a source beside them.
- A `build/compile_commands.json` that cxy did not write, such as one from a CMake build of an
  imported project, is left alone, and cxy says so once. Delete it to use cxy's.
- With another `layout.build`, clangd won't find it by itself: add a `.clangd` file with
  `CompileFlags: { CompilationDatabase: <layout.build> }`.
- Microsoft's C/C++ extension for VS Code needs `C_Cpp.default.compileCommands` set to
  `${workspaceFolder}/build/compile_commands.json`.
- On Windows, clangd finds Visual C++'s headers by itself, but its library rejects a clangd
  older than the Clang it expects (`error STL1000`). Use a newer clangd, or add a `.clangd` file
  with `CompileFlags: { Add: [-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH] }`.

## Using cxy in an existing project

In a CMake project that uses Conan, `cxy import` writes a `cxy.toml` that builds the same thing, so
that you can use cxy while everyone else keeps their own setup. It writes nothing else in the
project apart from `cxy-import.json`, a record of what it imported: it runs Conan and CMake on the
project in `build/cxy/import`, and reads what CMake reports
about each target with its File API. The File API leaves out interface libraries, so a file that
`import` has CMake include after `project()` lists them. `cxy import --dry-run` prints the manifest
instead.

It finds the dependencies, their options and overrides, the C++ standard and whether it is the
GNU dialect, which CMake uses unless a project turns it off, which directories hold
the libraries, programs, headers and tests, which libraries each uses, the test framework, and the definitions, compiler
options and link options that the project sets, which go in `[build]`, `[lib]` and `[bin]`. Those
that the project sets with generator expressions on the compiler, the platform or the build type,
such as `$<$<CXX_COMPILER_ID:MSVC>:/W4>`, go in `[when]` tables, including those that don't apply
where you import. So do `$<BOOL:${MSVC}>`, `$<BOOL:${WIN32}>`, `$<BOOL:${APPLE}>` and
`$<BOOL:${UNIX}>`, which import finds in the project's CMake code. Other `$<BOOL:…>` conditions
and `$<TARGET_EXISTS:…>` were settled when CMake configured the project, so import keeps what
they gave where you import, with a warning. Conditions in CMake code, such as `if(WIN32)`, can't
be read, so only what applies where you import is found. An interface library
with headers in the project is a header-only library, with the definitions it passes on. Anything that cxy would build
differently is a problem, and then `cxy.toml` is written only with `--force`:

- a program whose main file cannot be found. A program whose main file has another name, such
  as `app.cpp`, is written as a `[bin.NAME]` table with `main`;
- libraries or programs that cxy cannot tell apart, such as two in one directory;
- files that one of them compiles and cxy would not, or the reverse;
- compile definitions and options that cxy cannot give the same targets, such as one only for the
  tests, or a library's definition that the application does not get but uses;
- link options of a library, or only of the tests;
- generator expressions that a `[when]` table cannot say, such as `$<TARGET_FILE:…>`;
- what an interface library passes on that cxy cannot: compiler options, conditions on anything
  but definitions, and definitions from one with no headers in the project;
- flags and libraries from somewhere other than Conan, such as CMake's `FindOpenMP`;
- tool requirements other than CMake and Ninja, and options for packages that are not direct
  dependencies;
- headers included from the build tree that no `configure_file` call writes, such as those of
  a custom command, and `configure_file` calls that cxy can't describe: one that writes into
  the source tree, or two that see different values for a variable. A build-tree directory that
  nothing configures or builds files into is left out, with a warning.

If cxy can't describe the project in a `cxy.toml` at all, `--force` still writes what it has, for
you to fix by hand, and `--dry-run` prints it.

`configure_file` calls become [configured files](#configured-files), with the values that their
templates use where they are called. Import records them as CMake makes them, so it reads no
CMake code. Calls whose output nothing includes are left out, with a warning. A call that
configures its own output again, in place, makes the first call's output an intermediate step.

Warnings are for what to check, such as a C++ standard that only comes from your Conan profile. A
recipe or `CMakeLists.txt` can run any code, so only import projects that you trust.

### Keeping up with the project

Files added to the directories in `cxy.toml` are built without importing again. Other changes,
such as new targets, requirements or definitions, need `cxy import --update`, which imports again
and merges the result into your `cxy.toml`:

```sh
cxy import --update --dry-run   # list the changes and conflicts
cxy import --update             # apply them
```

`cxy build`, `run` and `test` warn when the project's CMake or Conan files have changed since the
last import.

The merge compares each setting in three versions: what the last import wrote, recorded in
`cxy-import.json`, your `cxy.toml`, and what importing writes now. A setting that only you changed
keeps your value, and one that only the project changed takes the project's, including additions
and removals. Comments and formatting are kept. A setting changed on both sides, differently, is a
conflict: cxy shows the three values and asks which to use. Without a terminal, such as in CI, it
lists the conflicts and changes nothing; `--resolve yours` or `--resolve upstream` decides them
all. The problems that importing finds still need `--force`.

Your own `[when]` tables are kept like any other setting. A value that you moved into one, such as
`/W4` from `[build]` into `[when.msvc.build]`, is not a change, as long as you import where it
applies.

`cxy-import.json` also records the system and compiler of the last import. Updating with a
different one is an error, since what the project does only on one of them would look like a
change; import with a profile like the last one, or use `--any-configuration` to merge anyway.

Keep `cxy-import.json` with `cxy.toml`: commit both, or neither. Without it, every difference
between your `cxy.toml` and the project counts as a conflict, once.

## Sharing a project with people who do not use cxy

`cxy export` writes `conanfile.py`, `CMakeLists.txt` and `conan.lock` to the project root. It replaces
files that it wrote, but needs `--force` for any that have been edited or were there before. To build the result:

```sh
conan install . --build=missing -s compiler.cppstd=20
cmake --preset conan-release
cmake --build --preset conan-release
ctest --preset conan-release
```

Conan uses `conan.lock` automatically. On a platform it does not cover, add `--lockfile-partial`.
After editing dependencies in an exported `conanfile.py`, delete `conan.lock` or make a new one:
overrides recorded in it take precedence over the recipe's.

If the project has a compiled library, the recipe has a `shared` option, which defaults to
`lib.shared`, so `-o "&:shared=True"` builds it as a shared library. Without Conan, use
`-DBUILD_SHARED_LIBS=ON`. Conan sets `BUILD_SHARED_LIBS` only in a new build directory, so use
another one, or delete it, to change this.

Source files are listed explicitly, so export again after adding or removing any.

## Packaging

```sh
cxy package                       # a Release package in Conan's cache
cxy package --user me --channel stable
cxy package --no-create           # only write the files, for conan create
```

`cxy package` exports the project, whose `conanfile.py` also packages it, and runs `conan create`
on it. Conan builds the project from the exported files in its cache, without the tests, which
`cxy test` runs, and other projects can then require it, as `demo = "1.4.0"` in a `cxy.toml` or
`demo/1.4.0` in a recipe. Conan can build it again for other settings, such as a Debug build or
another compiler, with `--build=missing`, and `conan upload` shares it through a remote.

- The package has the programs, the libraries, and the headers of the libraries' include
  directories, configured ones included, all in `include/`.
- Each library is a Conan component, `demo::core` for `[lib.core]`, which requires the
  libraries it uses, or else the dependencies, and passes on its definitions, system libraries
  and OpenMP, also from `[when]` tables. `demo::demo` is all of them. A project with one library
  has no components.
- The dependencies' headers are visible to those who use the package, as cxy links a
  library's dependencies publicly.
- The recipe has `shared` and `fPIC` options when the libraries are all of one kind, as in
  export.
- OpenMP is passed on as the compiler's flag, for GCC, Clang, Intel's compiler and Visual C++.
  Apple's Clang has none.
- The license files, `LICENSE*` and `COPYING*` in the project root or `package.license-files`, go
  in the package's `licenses/`. The recipe has the description, license, homepage and topics
  that `[package]` gives:

```toml
[package]
name = "demo"
version = "1.4.0"
description = "Reads and writes demo files"
license = "MIT"                                   # an SPDX expression
homepage = "https://example.com/demo"
repository = "https://github.com/me/demo"
topics = ["files", "parsing"]
# license-files = ["LICENSE", "NOTICE"]
# source = "https://example.com/demo-{version}.tar.gz"   # for cxy recipe
```

`cxy package` then tests the package. Unless the project has a `test_package/` of its own, cxy
writes one in the build directory: a program that finds the package with CMake, includes a header
of each library and links them all, which checks the headers, components and links without
knowing the libraries' API. A project's own, in its root, can test it for real. `--no-test` skips
the test, and a package of programs alone has none unless the project writes one.

```sh
cxy test-package                  # test the package in Conan's cache again, without making it
cxy test-package --debug          # a Debug package, which cxy package --debug makes
```

### Recipes for an index

```sh
cxy recipe ../my-index                 # add this version to ../my-index/recipes/demo/
cxy recipe ../my-index --create        # and build it with conan create, and test it
conan remote add mine ../my-index --type=local-recipes-index
```

`cxy package` packages the files in the project folder, as they are. An index of recipes, such as
[conan-center-index](https://github.com/conan-io/conan-center-index) or a company's own, wants
recipes that download a release's sources instead, so that it builds the same thing wherever it
is used. `cxy recipe` writes one, laid out as conan-center-index is:

```
recipes/demo/
  config.yml                       # the folder of each version's recipe
  all/
    conanfile.py
    conandata.yml                  # the URL and SHA-256 of each version's source archive
    cmake/1.4.0/CMakeLists.txt     # what builds 1.4.0, which cxy export would write
    test_package/                  # the project's own, or the one cxy writes
```

- The recipe needs `description` and `license` in `[package]`, a license file, and the URL of
  the source archive: `source`, with `{version}`, or a GitHub `repository`, whose tag `v1.4.0`
  is 1.4.0's, or `--source`. cxy downloads the archive to record its SHA-256; `--sha256` gives it
  instead. Push the tag first.
- The recipe needs neither cxy nor a build system in the archive: it builds with the
  `CMakeLists.txt` of the version. With `--upstream-cmake`, it uses the one in the archive, which
  `cxy export` writes, if the project commits it.
- It has no tests or dev-dependencies, and applies the patches that an index's maintainers may
  add to `conandata.yml`. cxy keeps what else is in `config.yml` and `conandata.yml`.
- Versions share a folder's recipe and test_package. When this version's would differ, cxy says
  so, and `--folder` gives it a folder of its own, as `--folder 2.x`; `--force` changes the
  shared one.
- `--url` sets the index's URL, which the recipe gives as its `url`; conan-center-index's is the
  default.

## Tools

Set a variable such as `CXY_CONAN` or `CXY_CLANG_FORMAT` to choose a specific tool. Otherwise a
version pinned in `[tools]` is used, then `PATH`, then the copies installed with cxy.

## Development

```sh
uv run poe check          # lint, format-check, typecheck and test
uv run poe lint           # ruff
uv run poe format-check   # ruff; fix with "uv run ruff format"
uv run poe typecheck      # ty
uv run poe test           # unit tests
uv run poe test -m e2e    # real builds; set CONAN_HOME to isolate the Conan cache
uv run poe import-tests   # cxy import on real projects; see import-tests/README.md
```

## License

MIT. See `LICENSE`.

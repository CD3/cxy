# Import report: libInterpolate

- Project: https://github.com/CD3/libInterpolate.git at master (commit d756a773b6701378a6fa8aca66b8577ca6619ab3)
- cxy: 5b386c3 (working tree had uncommitted changes)
- System: Ubuntu 24.04.5 LTS, GCC 13.4.0, Conan profile `default` (gcc 13, cppstd gnu20, libstdc++11, build_type Release)
- Outcome: works with cxy.toml changes

## Summary

libInterpolate is a header-only library (`add_library(Interpolate INTERFACE)` over `src/`) on
Boost and Eigen, with a configured `libInterpolate/version.h` in the build tree, and one globbed
Catch2 test program that optionally uses GSL and OpenMP (`find_package` without `REQUIRED`, then
`$<TARGET_EXISTS:...>`). Import refused over four problems, of which two are false positives
(the configured header, and `TARGET_EXISTS` on a Conan package), one is an MSVC-only definition
written as `$<BOOL:${MSVC}>`, and one is OpenMP. With `--force` and four small cxy.toml edits,
`cxy build` and `cxy test` (Debug and Release) match the project's own CMake build: one test
program, all tests passed (3790 assertions in 40 test cases).

## Steps

### 1. Configured header attributed to the test, then dropped

- Failed: `cxy import`:
  `Problem libInterpolate_CatchTests includes headers from include in the build tree, which no
  configure_file call that cxy can describe writes; cxy writes only configured files there`,
  together with
  `Warning cxy leaves out the configure_file call for src/libInterpolate/version.h.in, since
  nothing includes include/libInterpolate/version.h from the build tree`.
- Cause: `CMakeLists.txt:48-57` gives the interface library `Interpolate` the include directory
  `$<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>` and configures
  `src/libInterpolate/version.h.in` into `${CMAKE_CURRENT_BINARY_DIR}/include/libInterpolate/version.h`;
  lines 89-94 install that directory, so the header is part of the installed library
  (`applications/interp-cli.cpp:1` includes it). The two messages contradict each other: the
  call is well recorded (`cxy-import-configured.jsonl` has its input, output and
  `libInterpolate_FULL_VERSION`), but it is dropped. In `src/cxy/core/importing.py`,
  `_with_interface_libraries` (around lines 1028-1041) builds the interface library's `Target`
  without `generated_includes`, so the build-tree directory is attributed only to the test that
  inherits it. `_carry_configured` (lines 1535-1562) then finds no component among the
  directory's searchers (tests are not components), leaves the call out with the warning, and
  reports the directory as unaccounted for.
- Changed: `cxy import --force`, then added to cxy.toml what import would have written had it
  kept the call:
  ```toml
  [configure.values]
  libInterpolate_FULL_VERSION = "2.7.2-5-gd756a77"

  [configure.files.version]
  input = "src/libInterpolate/version.h.in"
  output = "libInterpolate/version.h"
  into = "lib"
  ```
  cxy writes `build/cxy/debug/configured/libinterpolate_lib/libInterpolate/version.h` with the
  same content as the project's build. `cxy import --update --dry-run` afterwards no longer
  reports the directory, but still prints the "leaves out" warning although cxy.toml declares
  the call.
- Note: upstream fills `libInterpolate_FULL_VERSION` from `git describe` at configure time (or
  from `version.cmake` at a release). cxy.toml freezes the value seen at import; it will go stale
  with the next commit. That is inherent to `[configure.values]` and not fixable by import.
- Kind: cxy bug worked around (`--force` plus cxy.toml edit)

### 2. `$<TARGET_EXISTS:GSL::gsl>` on a Conan dependency

- Failed: `cxy import`:
  `Problem libInterpolate_CatchTests is built with what cxy cannot read: $<$<TARGET_EXISTS:GSL::gsl>:HAVE_GSL>`
- Cause: `testing/CMakeLists.txt:3` `find_package(GSL)` (optional), lines 20-23 define
  `HAVE_GSL` and link `GSL::gsl` only if the target exists. `gsl/2.7.1` is in
  `[test_requires]`, so with Conan the target always exists. Import already put `HAVE_GSL` into
  `[build] defines` and `gsl` into `[dev-dependencies]` (from the File API's evaluated values),
  so the written cxy.toml is right; the problem only blocks writing it.
  (`testing/CatchTests/1D/Performance.cpp:49` uses `HAVE_GSL`.)
- Changed: nothing beyond `--force`; kept `HAVE_GSL` as written.
- Kind: cxy bug worked around (false positive; `--force`)

### 3. MSVC-only definition through `$<BOOL:${MSVC}>`

- Failed: `cxy import`:
  `Problem Interpolate passes on what cxy cannot read: $<$<BOOL:>:_USE_MATH_DEFINES>`
- Cause: `CMakeLists.txt:58-59`
  `target_compile_definitions(Interpolate INTERFACE $<$<BOOL:${MSVC}>:_USE_MATH_DEFINES>)`.
  CMake expands `${MSVC}` when it reads the file, so the property holds `$<BOOL:>`, which is
  constant false here. The original variable is gone, so cxy cannot know the condition was MSVC.
- Changed: added, from reading the CMakeLists.txt:
  ```toml
  [when.msvc.lib]
  defines = ["_USE_MATH_DEFINES"]
  ```
  Not testable here (no MSVC); on GCC it changes nothing.
- Kind: cxy.toml edit

### 4. OpenMP from FindOpenMP

- Failed: `cxy import`:
  `Problem libInterpolate_CatchTests is built with -fopenmp /usr/lib/gcc/x86_64-linux-gnu/13/libgomp.so
  /usr/lib/x86_64-linux-gnu/libpthread.a, which come from something other than a Conan package,
  such as a CMake find module; cxy builds only with Conan packages`
- Cause: `testing/CMakeLists.txt:4` `find_package(OpenMP)` and line 23
  `$<$<TARGET_EXISTS:OpenMP::OpenMP_CXX>:OpenMP::OpenMP_CXX>`. The header
  `src/libInterpolate/Interpolators/_1D/InterpolatorBase.hpp:208` has `#pragma omp parallel for`.
  Same pattern as libField.
- Changed: as for libField:
  ```toml
  [build]
  flags = [..., "-Werror", "-fopenmp"]
  link-flags = ["-fopenmp"]
  ```
  `cxy build` compiles and links with `-fopenmp`; `cxy test`:
  `All tests passed (3790 assertions in 40 test cases)`; `cxy test --release` the same.
- Kind: cxy.toml edit

### Checks (no change needed)

- Completeness: with `BUILD_TESTS=ON` the project builds the interface library `Interpolate` and
  one program, `libInterpolate_CatchTests`, from all 26 `testing/CatchTests/**/*.cpp`. cxy builds
  the header-only library from `src/` and one program, `libinterpolate_tests`, from the same
  files. I built the project's own CMake configuration (import's `build/cxy/import/cmake`) with
  Ninja: the compile command for `1D/Performance.cpp` has the same definitions (`HAVE_GSL`,
  `TESTING`), warning flags, `-fopenmp`, and include directories (the configured directory in
  place of `<build>/include`), and the program passes the same 3790 assertions in 40 test cases.
- Not in the root build, rightly left out: `applications/` (a separate CMake project for
  `interp-cli`, which adds the library with `add_subdirectory(..)`), `testing/client_project`,
  `testing/NoniusBenchmarks`, `testing/CramTests`, `doc/`.
- `file(COPY data ...)` in `testing/CMakeLists.txt:47`: `testing/data` holds only a README and
  the tests read no files from it (they only write output files into the working directory), so
  nothing is lost. The tests write `*.txt` files into their working directory, which under cxy
  is the build directory, as under CMake.
- Small differences that do not affect the result:
  - cxy compiles with `-std=c++17`, CMake with `-std=gnu++17` (`CXX_STANDARD 17` with
    extensions on by default). Same as the gnu-dialect point in libField.
  - Test-only settings (`TESTING`, `HAVE_GSL`, `-Werror`, `-fopenmp`) go in `[build]`; the library
    is header-only, so only the tests are compiled with them, as in the project.
  - The CMake options `BUILD_TESTS` and `TEST_WITH_WERROR` are fixed at ON (import warns).
  - The package version is `2.7.2` (the numeric part); the full `git describe` version only
    appears in the configured header.

## What cxy should do

1. **Give interface libraries their build-tree include directories, so configured headers are
   kept** (removes step 1; new, but related to libField item 1). `_with_interface_libraries`
   should set `generated_includes` from `$<BUILD_INTERFACE:...>` entries inside the build tree,
   so that `_carry_configured` finds the library as the home and writes `[configure.files]`
   with `into = "lib"`, instead of attributing the directory to a test, dropping the call, and
   then complaining that nothing writes the directory. Also, the "leaves out the configure_file
   call" warning should not be printed with `--update` when cxy.toml already declares it.
   Header-only libraries with a configured version header are common (and the CD3 projects use
   this template throughout; libField had the same include line, with the call already removed).
   Test:
   ```cmake
   add_library(lib INTERFACE)
   target_include_directories(lib INTERFACE
     $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/src>
     $<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>)
   configure_file(src/lib/version.h.in ${CMAKE_CURRENT_BINARY_DIR}/include/lib/version.h)
   add_executable(t tests/t.cpp)   # need not include version.h
   target_link_libraries(t lib)
   ```
   Expected: `[configure.files.version]` with `output = "lib/version.h"`, `into = "lib"`, and no
   problem.

2. **Evaluate `$<TARGET_EXISTS:X>` for Conan targets** (removes step 2; new). When `X` is a
   target of a Conan dependency (or dev-dependency for test-only settings), the condition always
   holds in cxy builds, so the value is plain; when `X` is not found and comes from no package,
   it never holds and can be dropped. The same applies to `$<TARGET_NAME_IF_EXISTS:X>`. The
   optional-dependency idiom (`find_package(X)` without `REQUIRED`, then `TARGET_EXISTS`) is
   fairly common in libraries with optional backends. Test:
   ```cmake
   find_package(GSL)   # gsl in [test_requires]
   add_executable(t tests/t.cpp)
   target_compile_definitions(t PRIVATE $<$<TARGET_EXISTS:GSL::gsl>:HAVE_GSL>)
   target_link_libraries(t $<$<TARGET_EXISTS:GSL::gsl>:GSL::gsl>)
   ```
   Expected: `defines = ["HAVE_GSL"]`, gsl a dev-dependency, no problem.

3. **Translate `OpenMP::OpenMP_CXX` into compiler flags** (removes step 4). **Repeats libField
   item 2**; this is the second CD3 project with exactly this pattern (and the third report
   counting laser-safety-calc's mention). Same proposal: recognise `-fopenmp` with
   libgomp/libpthread and write `-fopenmp` to `flags` and `link-flags` (better, per compiler in
   `[when]` tables, or an `openmp = true` setting). Here it also arrives through
   `$<TARGET_EXISTS:OpenMP::OpenMP_CXX>`, which item 2 should treat as "holds if FindOpenMP found
   it". Test:
   ```cmake
   find_package(OpenMP)
   add_executable(t tests/t.cpp)
   target_link_libraries(t $<$<TARGET_EXISTS:OpenMP::OpenMP_CXX>:OpenMP::OpenMP_CXX>)
   ```

4. **Treat a constant `$<BOOL:...>` as the value it evaluates to, with a warning** (removes the
   blocking part of step 3; new). `$<$<BOOL:${VAR}>:X>` reaches cxy with `${VAR}` already
   expanded, so it is constant: `$<BOOL:>` never holds, `$<BOOL:1>` always does. This is the
   same information loss as `if(MSVC)`, which import already accepts silently with "only what
   applies where you import is found". cxy could drop or keep the value accordingly and warn
   ("Interpolate passes on _USE_MATH_DEFINES only where a CMake variable is true, which it isn't
   here; add a [when] table if it applies elsewhere"). Optionally, guess `[when.msvc.lib]` when
   the false value is a well-known MSVC-only definition (`_USE_MATH_DEFINES`,
   `_CRT_SECURE_NO_WARNINGS`, `NOMINMAX`). `$<BOOL:${MSVC}>` / `$<BOOL:${WIN32}>` is a common
   idiom in older CMake. Test:
   ```cmake
   add_library(lib INTERFACE)
   target_include_directories(lib INTERFACE src)
   target_compile_definitions(lib INTERFACE $<$<BOOL:${MSVC}>:_USE_MATH_DEFINES>)
   ```
   Expected on Linux: no problem, a warning, and no define.

5. **Keep the GNU dialect** (minor; **repeats libField item 3**). CMake built with `-std=gnu++17`
   (`CXX_STANDARD 17`, `CXX_EXTENSIONS` on by default), cxy with `-std=c++17`. No effect here.

## Final cxy.toml

```toml
[package]
name = "libinterpolate"
version = "2.7.2"
std = 17

[dependencies]
boost = {version = "1.85.0", options = {header_only = true}}
eigen = "3.4.0"

[dev-dependencies]
catch2 = "3.6.0"
gsl = "2.7.1"

[layout]
tests = "testing/CatchTests"
include = "src"

[build]
defines = ["HAVE_GSL", "TESTING"]
flags = ["-Wall", "-Wextra", "-pedantic", "-Wno-unknown-pragmas", "-Wno-unused-parameter", "-Wno-gnu-zero-variadic-macro-arguments", "-Werror", "-fopenmp"]
link-flags = ["-fopenmp"]

[when.msvc.lib]
defines = ["_USE_MATH_DEFINES"]

[configure.values]
libInterpolate_FULL_VERSION = "2.7.2-5-gd756a77"

[configure.files.version]
input = "src/libInterpolate/version.h.in"
output = "libInterpolate/version.h"
into = "lib"
```

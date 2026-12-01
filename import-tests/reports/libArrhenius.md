# Import report: libArrhenius

- Project: https://github.com/CD3/libArrhenius.git at master (commit 0ec6ec00d0f5a78094ed9409296c6916a4a5a527)
- cxy: 5b386c3 (with uncommitted changes in the working tree)
- System: Ubuntu 24.04.5 LTS, GCC 13.4.0, Conan profile `default` (gcc 13, `compiler.cppstd=gnu20`,
  libstdc++11, x86_64, Ninja Multi-Config); cxy builds Debug unless `--release`
- Outcome: works with cxy.toml changes

## Summary

libArrhenius is a header-only library (`add_library(Arrhenius INTERFACE)` over `src/`) on Boost
(log), Eigen and, when found, OpenMP, with one program (`Arrhenius-cli`, Boost.program_options),
nine Catch2 test programs (one per `tests/CatchTests/*.cpp`, globbed) and a twice-configured
`version.h`. Import found the targets, sources, dependencies and the configured header, and refused
only over OpenMP. Two more differences only showed up after building: cxy compiles with
`-std=c++20` where the project's build uses the profile's `-std=gnu++20`, which makes one test fail
(a latent project bug that strict mode exposes), and the configured `version.h` was attached to the
program instead of the library. With three cxy.toml edits, `cxy build` and `cxy test` (Debug and
Release) give the same nine passing test programs as the project's own CMake build.

## Steps

### 1. OpenMP from FindOpenMP

- Failed: `cxy import`:
  `Problem 10 targets (Arrhenius-cli, libArrhenius_ArrheniusFitting_Tests,
  libArrhenius_ArrheniusIntegral_Tests, ...) are built with -fopenmp
  /usr/lib/gcc/x86_64-linux-gnu/13/libgomp.so /usr/lib/x86_64-linux-gnu/libpthread.a, which come
  from something other than a Conan package, such as a CMake find module; cxy builds only with
  Conan packages`
- Cause: `CMakeLists.txt:30` `find_package(OpenMP)` and lines 66-69, where the interface library
  links `$<$<TARGET_EXISTS:OpenMP::OpenMP_CXX>:OpenMP::OpenMP_CXX>`, so every target that uses the
  library gets it. The headers use `#pragma omp parallel` / `for` / `critical`
  (`src/libArrhenius/Integration/ArrheniusIntegral.hpp:65-74,110-123`,
  `ModifiedArrheniusIntegral.hpp:69-78`) and `ModifiedArrheniusIntegral.hpp:10` includes
  `<omp.h>` unconditionally. Without `-fopenmp` the build still succeeds (GCC ships `omp.h`, the
  pragmas are ignored, and no `omp_*` function is called), but runs serially.
- Changed: `cxy import --force`, then added to the written cxy.toml what `OpenMP::OpenMP_CXX` gives
  with GCC (the problem's 10 targets are every target, so `[build]` scope is right):
  ```toml
  [when.'any(gcc, clang)'.build]
  flags = ["-fopenmp"]
  link-flags = ["-fopenmp"]
  ```
  `cxy build -v` then compiles and links with `-fopenmp`; `ldd bin/arrhenius-cli` shows
  `libgomp.so.1`, as in the project's build.
- Kind: cxy.toml edit (and `--force`)

### 2. One test fails because cxy compiles with -std=c++20, not gnu++20

- Failed: `cxy test`:
  ```
  ArrheniusIntegral Large Profile / Linear Temperature / Exponential Integral
  tests/CatchTests/ArrheniusIntegral_Tests.cpp:138: FAILED:
    CHECK( Omega == Approx(Exact) )
  with expansion:
    0.00128692603147175 == Approx( 0.00128215149073058 )
  Failed libarrhenius_tests_CatchTests_ArrheniusIntegral_Tests
  ```
  It fails every run. The project's own CMake build (same profile, same Conan packages, Debug, in a
  scratch copy) passes all nine tests, this one included.
- Cause: the only relevant compile difference is the dialect. The Conan toolchain sets
  `CMAKE_CXX_STANDARD 20` and `CMAKE_CXX_EXTENSIONS ON` from `compiler.cppstd=gnu20`, so the
  project compiles with `-std=gnu++20`; cxy's generated CMake sets `CMAKE_CXX_EXTENSIONS OFF`
  (`src/cxy/core/cmake.py:105`) and compiles with `-std=c++20`. The project has a latent bug at
  `src/libArrhenius/Integration/ArrheniusIntegral.hpp:115`,
  `if(abs(1 / T[i] - 1 / T[i - 1]) > tolerance)`: an unqualified `abs` on a `double`. Compiling the
  test with `-Wconversion` warns on that line with `-std=c++20` and not with `-std=gnu++20`: in
  strict mode the call resolves to `int abs(int)`, the difference truncates to 0, and the
  integrator always takes the other branch. Adding `-std=gnu++20` to cxy's flags (it comes after
  `-std=c++20`, so it wins) makes the test pass. The library is at fault, but cxy is what changed
  the result: it builds differently from the project with the same profile.
- Changed: added `-std=gnu++20` to the flags from step 1:
  ```toml
  [when.'any(gcc, clang)'.build]
  flags = ["-fopenmp", "-std=gnu++20"]
  link-flags = ["-fopenmp"]
  ```
  This is a workaround; it pins the dialect with a raw flag next to `std = 20`. The proper fix in
  the project is `std::abs`, which I did not make.
- Kind: cxy bug worked around (cxy.toml edit)

### 3. version.h was attached to the program instead of the library

- Failed: nothing failed, but the proposed cxy.toml differs from the project: import wrote
  `into = "bin.arrhenius-cli"` for the configured `libArrhenius/version.h`.
- Cause: `CMakeLists.txt:17-20` configures `version.h.in` into
  `${CMAKE_CURRENT_BINARY_DIR}/include/libArrhenius/version.h` (twice, for the
  `@@PROJECT_NAME@_VERSION@` chain, which import correctly made into `version-step` + `version`),
  and lines 34-39 put `${CMAKE_CURRENT_BINARY_DIR}/include` on the interface library's
  `INTERFACE` include directories; lines 98-103 install it with the library's headers. Only
  `applications/Arrhenius-cli.cpp:18` includes it, so import seems to have chosen the one target
  that includes the header. The interface library is not in the File API, which may be why the
  library was not considered. The build is the same either way, but with `bin` an exported or
  packaged library would lack `libArrhenius/version.h`, which upstream installs.
- Changed:
  ```toml
  [configure.files.version]
  from = "version-step"
  output = "libArrhenius/version.h"
  into = "lib"
  substitute = "all"
  ```
  This works for the header-only library: cxy writes it to
  `build/cxy/debug/configured/libarrhenius_lib/libArrhenius/version.h`, identical to the project's
  `build/include/libArrhenius/version.h` (the empty `GIT_*`/`VERSION_FULL` values are empty in
  CMake too, as import's warnings say), and the program still finds it.
- Kind: cxy.toml edit

### 4. The program is renamed to arrhenius-cli

- Failed: the project's CLI tests (cram, run by `just run-cram-tests`, not by CTest), run against
  cxy's program in a scratch copy of the source:
  ```
  --- tests/cram/test-cli-help.t
  -  Usage: *Arrhenius-cli [global options] cmd [cmd options] (glob)
  +  Usage: .../build/cxy/debug/bin/arrhenius-cli [global options] cmd [cmd options]
  # Ran 5 tests, 0 skipped, 1 failed.
  ```
  Against the project's own `Arrhenius-cli`: `Ran 5 tests, 0 skipped, 0 failed.` The other four
  cram tests (calc-damage, calc-rate, calc-threshold, fit) pass with cxy's program, with or without
  the step 2 workaround.
- Cause: import warns `cxy names the program arrhenius-cli, not Arrhenius-cli`; cxy lowercases
  component names, and the program prints `argv[0]` in its usage line.
- Changed: nothing; cxy.toml cannot keep the file name.
- Kind: not fixed

### Checks (no change needed)

- Completeness: with `BUILD_APPLICATIONS=ON` and `BUILD_TESTS=ON` (the defaults, which import
  reports it used), the project builds the interface library `Arrhenius`, the program
  `Arrhenius-cli` from `applications/Arrhenius-cli.cpp`, and nine test programs
  `libArrhenius_<file>` from each of `tests/CatchTests/*.cpp`, each linking the library and
  `Catch2::Catch2WithMain`. cxy builds the header-only library from `src/` (`[layout] include`),
  `arrhenius-cli` from the same file, and, with `separate = true`, nine programs
  `libarrhenius_tests_CatchTests_<file>` from the same nine files (all have `TEST_CASE`, so none is
  taken for a helper). Per-program results are identical to the project's (for example
  ArrheniusIntegral 12 assertions in 3 test cases, ThresholdCalculator 3 in 2; Examples has no
  assertions in both). `cxy test --release` also passes all nine.
- Definitions: the project sets none (only CMake's own `CMAKE_INTDIR`); cxy adds Boost's
  `BOOST_STACKTRACE_*` definitions from the Conan package, which the project's Conan-based CMake
  build does not show on the command line. Harmless.
- Dependencies: boost 1.81.0, eigen 3.3.7 and catch2 3.7.1 (as a dev-dependency) match
  conanfile.txt. Boost is static in both (`Boost_USE_STATIC_LIBS ON` in the project, Conan's default
  in cxy). The project links only `Boost::log` (and `Boost::program_options` for the CLI); cxy links
  every Boost library into every program, including `unit_test_framework`, `test_exec_monitor`,
  `wave` and `fiber_numa`. Harmless here, apart from link time.
- C++ standard: import warns `the project does not choose a C++ standard, so package.std is 20,
  from your Conan profile`. The project does ask for at least C++17
  (`target_compile_features(Arrhenius INTERFACE cxx_std_17)`, `CMakeLists.txt:41`), on the
  interface library, which the File API leaves out. `std = 20` matches what the project actually
  builds with, so it is kept; the warning could mention the minimum.
- `target_sources` of the interface library (`CMakeLists.txt:42-61`) lists most headers but not
  `Fitting/detail/MinimizeScalingFactors.hpp` or `Integration/detail/Utils.hpp`; cxy takes all of
  `src/`, which is equivalent for a header-only library.
- Import leaves `cxy-import.json` (the `--update` base) and `cxy.lock` in the project; both are in
  the patch.

## What cxy should do

1. **Translate `OpenMP::OpenMP_CXX` into compiler and link flags** (removes step 1 and the need for
   `--force`; repeats libField item 2, so 2 of the 3 related projects tested). With GCC,
   FindOpenMP's `-fopenmp` + `libgomp.so` + `libpthread.a` is exactly `-fopenmp` at compile and link
   time; import could recognise that set and write `-fopenmp` into `flags` and `link-flags` under
   `[when.'any(gcc, clang)'.build]` (and `/openmp` under `[when.msvc.build]`), or cxy could offer an
   `openmp = true` setting. New here: the OpenMP target arrives through an interface library with
   `$<TARGET_EXISTS:OpenMP::OpenMP_CXX>`, so it reaches every consumer, and the problem then names
   all 10 targets; one `[build]` entry covers them. Common in numeric and scientific C++. Test:
   ```cmake
   find_package(OpenMP)
   add_library(lib INTERFACE)
   target_link_libraries(lib INTERFACE $<$<TARGET_EXISTS:OpenMP::OpenMP_CXX>:OpenMP::OpenMP_CXX>)
   add_executable(app main.cpp)
   target_link_libraries(app lib)
   ```
2. **Keep the GNU dialect that the profile and the project's build use** (removes step 2; repeats
   libField item 3, which was minor there and now changes a test result). The Conan toolchain sets
   `CMAKE_CXX_EXTENSIONS ON` for `cppstd=gnu20`, and the project builds with `-std=gnu++20`; cxy's
   CMake sets `CMAKE_CXX_EXTENSIONS OFF` (`src/cxy/core/cmake.py:105`), so the same source
   compiles differently and here a test fails. Options: honour the profile's `gnu` prefix, accept
   `std = "gnu20"` in `[package]`, or have import record the dialect it saw (the File API's
   `languageStandard` together with the `-std=gnu++NN` fragment) and warn when it differs from what
   cxy will use. Any project relying on GNU extensions or, as here, on overloads that strict mode
   hides is affected; how common is hard to say, but every GCC user with a default Conan profile
   (`gnu17`/`gnu20`) builds differently under cxy. Test: a source with
   ```cpp
   #include <cstdlib>
   #include <cmath>
   int main() { double d = 0.5; return abs(d) > 0.1 ? 0 : 1; }
   ```
   or the `typeof` case from libField; built with a `cppstd=gnu20` profile it should behave as with
   `-std=gnu++20`.
3. **Attach a configured header to the library whose include directory holds it** (removes step 3;
   new). Import chose `into = "bin.arrhenius-cli"` because only the program includes
   `version.h`, but the project puts its build-tree include directory on the interface library and
   installs the header with it. When the output directory is an `INTERFACE`/`PUBLIC` include
   directory of a header-only (interface) library, `into` should be `lib`. Version headers in a
   build-tree `include/` on the main library are a common pattern (libField had the leftover
   directory too). Test:
   ```cmake
   configure_file(src/demo/version.h.in ${CMAKE_CURRENT_BINARY_DIR}/include/demo/version.h)
   add_library(demo INTERFACE)
   target_include_directories(demo INTERFACE
     $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/src>
     $<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>)
   add_executable(app app/main.cpp)   # the only file that includes demo/version.h
   target_link_libraries(app demo)
   ```
   Expected: `into = "lib"`.
4. **Allow keeping the program's file name** (step 4; repeats laser-safety-calc item 6, so 2 of
   3). Here it is more than cosmetic: the program prints `argv[0]`, and the project's own CLI test
   (`tests/cram/test-cli-help.t`) expects `*Arrhenius-cli`, so it fails against `arrhenius-cli`. A
   `[bin.NAME]` setting for the output name (for example `output = "Arrhenius-cli"`), written by
   import whenever it lowercases a name, would remove the difference. Mixed-case program names
   are common. Test: `add_executable(Hello-CLI main.cpp)`; expected program file `Hello-CLI`.
5. **Link only the Boost (and other Conan) components the project uses** (minor; repeats libField
   item 4, 2 of 3). The project links `Boost::log` and `Boost::program_options`; cxy links every
   Boost library into every program, test frameworks included. Recording the targets as
   `cmake = { targets = [...] }` would also make export match. Test:
   `find_package(Boost REQUIRED COMPONENTS log)` + `target_link_libraries(t Boost::log)` with
   `boost` in conanfile.txt.
6. **Read the C++ standard of interface libraries** (minor; new). The standard warning says the
   project does not choose one, though it requires `cxx_std_17` on its interface library, which the
   File API omits. Import already lists interface libraries through its own CMake file; it could
   read `INTERFACE_COMPILE_FEATURES` there too and say "the project requires at least C++17; std
   is 20 from your Conan profile". Test:
   `add_library(l INTERFACE)` + `target_compile_features(l INTERFACE cxx_std_17)` +
   `add_executable(app main.cpp)` + `target_link_libraries(app l)`.

## Final cxy.toml

```toml
[package]
name = "libarrhenius"
version = "0.4.0"
std = 20

[dependencies]
boost = "1.81.0"
eigen = "3.3.7"

[dev-dependencies]
catch2 = "3.7.1"

[layout]
tests = "tests/CatchTests"
include = "src"

[bin.arrhenius-cli]
main = "applications/Arrhenius-cli.cpp"

[configure.values]
PROJECT_NAME = "libArrhenius"
libArrhenius_VERSION = "0.4.0"
libArrhenius_VERSION_FULL = ""
libArrhenius_GIT_COMMIT_ID = ""
libArrhenius_GIT_COMMIT_AUTHOR = ""
libArrhenius_GIT_COMMIT_DATE = ""
libArrhenius_GIT_COMMIT_BRANCH = ""
libArrhenius_GIT_COMMIT_DESC = ""

[configure.files.version-step]
input = "src/libArrhenius/version.h.in"
output = "version.h"
substitute = "all"

[configure.files.version]
from = "version-step"
output = "libArrhenius/version.h"
into = "lib"
substitute = "all"

[test]
separate = true

# OpenMP, as FindOpenMP gives it with GCC; gnu++20 as the profile's cppstd=gnu20 gives it
[when.'any(gcc, clang)'.build]
flags = ["-fopenmp", "-std=gnu++20"]
link-flags = ["-fopenmp"]
```

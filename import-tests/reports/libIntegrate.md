# Import report: libIntegrate

- Project: https://github.com/CD3/libIntegrate.git at master (commit a0d895a40b48fea51f3272b11e6f57e250ffd8ff)
- cxy: 5b386c3 (with uncommitted changes in the working tree)
- System: Ubuntu 24.04.5 LTS (Linux 7.0.0-43), GCC 13.4.0, Conan profile `default` (gcc 13,
  cppstd gnu20, libstdc++11, Ninja Multi-Config; cxy builds with std 17, Debug)
- Outcome: works with cxy.toml changes

## Summary

libIntegrate is a header-only numerical integration library (`add_library(Integrate INTERFACE)`
over `src/`) on Boost, with one Catch2 test program globbed from `testing/CatchTests` (14 files)
that uses OpenMP when CMake finds it. Import refused over four problems, of which two are false
positives (an include directory that doesn't exist, and a build-tree directory whose only file
import itself decided to leave out), one is an MSVC-only definition behind `$<BOOL:${MSVC}>`, and
one is OpenMP. After `--force`, the written cxy.toml did not even resolve, because import copied a
Boost option key with a stray space that Conan accepts but cxy rejects. With five cxy.toml edits,
`cxy build` and `cxy test` give the same result as the project's own CMake build: one test
program, all tests passed (61639 assertions in 43 test cases).

## Steps

### 1. MSVC-only definition in `$<$<BOOL:${MSVC}>:...>`

- Failed: `cxy import --profile default`:
  `Problem libIntegrate_CatchTests is built with what cxy cannot read: $<$<BOOL:>:_USE_MATH_DEFINES>`
- Cause: `testing/CMakeLists.txt:23`
  `target_compile_definitions(${testName} PRIVATE -DTESTING $<$<BOOL:${MSVC}>:_USE_MATH_DEFINES>)`.
  CMake expands `${MSVC}` (empty on Linux) before the generator expression reaches cxy, so cxy
  sees the constant `$<BOOL:>`, which `src/cxy/core/genex.py` doesn't read (it reads only
  `CXX_COMPILER_ID`, `PLATFORM_ID` and `CONFIG` conditions). On this system the expression is
  constant false and adds nothing, so the Linux build is unaffected; the intent is "MSVC only".
- Changed: `--force`, then in cxy.toml:
  ```toml
  [when.msvc.build]
  defines = ["_USE_MATH_DEFINES"]
  ```
- Kind: cxy.toml edit

### 2. A second include directory that doesn't exist

- Failed: `cxy import`:
  `Problem the project uses several include directories (src, testing/include), but cxy uses one: src`
- Cause: `testing/CMakeLists.txt:28`
  `target_include_directories(${testName} PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/include")`, but
  there is no `testing/include` directory in the repository (nor is one generated). The check in
  `src/cxy/core/importing.py:1757-1771` counts every include directory, existing or not. A
  false positive; the same kind as libField's empty build-tree directory.
- Changed: nothing; `--force`. The written cxy.toml uses `include = "src"` only, which is the
  same build.
- Kind: cxy bug worked around (false positive; `--force`)

### 3. Build-tree `include` reported as unwritten, though import itself left out the file written there

- Failed: `cxy import`:
  ```
  Problem libIntegrate_CatchTests includes headers from include in the build tree, which no configure_file call that cxy can describe writes; cxy writes only configured files there
  Warning cxy leaves out the configure_file call for src/libIntegrate/version.h.in, since nothing includes include/libIntegrate/version.h from the build tree
  ```
- Cause: `CMakeLists.txt:49-59` gives `Integrate` the include directory
  `$<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>` and configures
  `src/libIntegrate/version.h.in` into `include/libIntegrate/version.h` there. Nothing includes
  `version.h` (only `src/.gitignore` mentions it), so import rightly drops the configure_file
  call (`src/cxy/core/importing.py:1558-1563`, `continue` before the directory is added to
  `accounted`). It then reports the same directory as one "which no configure_file call writes"
  (`importing.py:1650-1658`), which contradicts the warning just above it: a configure_file call
  does write there, and the problem goes away with the file it was about. If the directory's
  only files are configured ones that import left out because nothing includes them, the
  directory is not needed either.
- Changed: nothing; `--force`. cxy's build has no build-tree include directory; nothing needs one.
- Kind: cxy bug worked around (false positive; `--force`)

### 4. OpenMP from FindOpenMP

- Failed: `cxy import`:
  `Problem libIntegrate_CatchTests is built with -fopenmp /usr/lib/gcc/x86_64-linux-gnu/13/libgomp.so /usr/lib/x86_64-linux-gnu/libpthread.a, which come from something other than a Conan package, such as a CMake find module; cxy builds only with Conan packages`
- Cause: `testing/CMakeLists.txt:7` `find_package(OpenMP)` and lines 24-27
  `if(OpenMP_CXX_FOUND) target_link_libraries(${testName} PRIVATE OpenMP::OpenMP_CXX)`. The
  library uses `#pragma omp parallel for` in `src/libIntegrate/_2D/GaussianQuadratures/GaussLegendre.hpp:48`.
  Identical to libField step 2.
- Changed: in cxy.toml, `-fopenmp` to compile and link (what `OpenMP::OpenMP_CXX` gives with
  GCC), and `/openmp` for MSVC (see step 6):
  ```toml
  [when.'any(gcc, clang, apple-clang)'.build]
  flags = [..., "-fopenmp"]
  link-flags = ["-fopenmp"]
  ```
- Kind: cxy.toml edit

### 5. Boost option key with a stray space: written by import, rejected by cxy build

- Failed: after `cxy import --force`, `cxy build`:
  ```
  error: boost has no option 'header_only '; did you mean 'header_only'? (its options are addr2line_location, ...)
  ```
- Cause: `conanfile.py:5` has a typo, `default_options = {'boost/*:header_only ': ' True'}`
  (spaces inside both strings). Conan strips them: `conan graph info .` resolves
  `boost/1.86.0` with `header_only=True` and the header-only package id
  (`da39a3ee5e6b4b0d3255bfef95601890afd80709`), so the project's own build works. Import copied
  the key and value verbatim, `options = {"header_only " = " True"}`: `_option_list` in
  `src/cxy/core/importing.py:742-744` strips keys and values from list-form options but not
  from dict-form ones. cxy's own option check then rejects what import wrote. Import didn't
  warn about it either.
- Changed:
  ```diff
  -boost = {version = "1.86.0", force = true, options = {"header_only " = " True"}}
  +boost = {version = "1.86.0", force = true, options = {header_only = true}}
  ```
- Kind: cxy bug worked around

### 6. Compiler-specific flags: GCC flags unconditional, MSVC branch lost

- Failed: no error. Import put the GCC warning flags in plain `[build]`.
- Cause: `testing/CMakeLists.txt:31-35` chooses flags with
  `if(MSVC) ... /W4 /WX -wd4068 else() -Wall -Wextra ... -Werror endif()`. Import sees only the
  branch that ran (expected: it reads one configuration), so the cxy.toml it wrote would pass
  `-Wall ... -pedantic` to MSVC. Not a difference on this system; recorded so the cxy.toml is
  as portable as the project. (Not verified on Windows.)
- Changed:
  ```toml
  [when.'any(gcc, clang, apple-clang)'.build]
  flags = ["-Wall", "-Wextra", "-Wno-unknown-pragmas", "-Wno-unused-parameter", "-Wno-array-bounds", "-pedantic", "-Werror", "-fopenmp"]
  link-flags = ["-fopenmp"]

  [when.msvc.build]
  defines = ["_USE_MATH_DEFINES"]
  flags = ["/W4", "/WX", "-wd4068", "/openmp"]
  ```
- Kind: cxy.toml edit

### 7. libinterpolate became a library dependency, though the project's CMake never uses it

- Failed: no error. `build/cxy/source/debug/CMakeLists.txt` had
  `find_package(libInterpolate REQUIRED CONFIG)` and
  `target_link_libraries(libintegrate_lib INTERFACE libInterpolate::Interpolate boost::boost)`,
  so the tests were compiled with libinterpolate's and Eigen's include directories as well.
- Cause: `conanfile.py:10` requires `libinterpolate/2.6.2`, but only the separate project in
  `applications/` (its own `conanfile.py` and `CMakeLists.txt:6,9`, not added by the root
  CMakeLists.txt) uses it. The root CMake never calls `find_package(libInterpolate)`, and the
  installed `libIntegrateConfig.cmake` requires only Boost (`CMakeLists.txt:97-101`). Import
  put it in `[dependencies]` without a warning, so a package exported by cxy would make every
  consumer depend on libinterpolate and Eigen. Same pattern as laser-safety-calc step 3
  (a Conan requirement that no target links).
- Changed: removed `libinterpolate = "2.6.2"` from `[dependencies]`.
- Kind: cxy.toml edit

Result: `cxy build` builds the one test program from the same 14 sources
(`testing/CatchTests/*.cpp` and `Boost/GaussKronrodQuadratureTests.cpp`) with the same
definition (`TESTING`), warning flags, `-fopenmp` at compile and link time, Boost and
Catch2WithMain; `cxy test`: `All tests passed (61639 assertions in 43 test cases)`. A plain
CMake Debug build of the project in a scratch directory (`conan install` + toolchain) gives the
same: 15 build steps, `All tests passed (61639 assertions in 43 test cases)`.

### Checks (no change needed)

- Completeness: with `BUILD_TESTS=ON` the project's CMake builds the interface library
  `Integrate` and `libIntegrate_CatchTests`; cxy builds the header-only library from `src/` and
  `libintegrate_tests`. `applications/` (integrate-cli) and `testing/client_project` are separate
  CMake projects that the root doesn't add, so they are rightly left out. `testing/data` is
  copied by `file(COPY ...)` but no test reads it (`IO.cpp` writes and reads its own files).
- Remaining small differences:
  - `-std=c++17` in cxy, `-std=gnu++17` in CMake (the profile has `cppstd=gnu20`; the test sets
    `CXX_STANDARD 17` without `CXX_EXTENSIONS OFF`). Same as libField item 3.
  - cxy adds `-I<project>/lib`, the default `lib` layout directory, which doesn't exist here
    (header-only library). Harmless.
  - The test's `WORKING_DIRECTORY` is `${CMAKE_CURRENT_BINARY_DIR}` (`build/testing`); cxy runs
    tests in its build directory. Nothing depends on it.
  - The library declares `cxx_std_14`, the tests `CXX_STANDARD 17`; cxy has one `std = 17`.
    An exported package would require C++17 of its consumers, where upstream requires C++14.

## What cxy should do

1. **Translate `OpenMP::OpenMP_CXX` into compiler flags, or offer `openmp = true`.** Removes
   step 4. **Repeats libField item 2** (and both are CD3 projects; that's 2 of 3 projects in
   these reports). With GCC/Clang, FindOpenMP gives `-fopenmp` to compile and link; with MSVC
   `/openmp`. Recognise `-fopenmp` + `libgomp`/`libpthread` and write the flags per compiler.
   Common in numerical code. Test:
   ```cmake
   find_package(OpenMP REQUIRED)
   add_executable(app main.cpp)
   target_link_libraries(app OpenMP::OpenMP_CXX)
   ```

2. **Strip keys and values of dict-form `default_options` as Conan does.** Removes step 5,
   which is the only one where import's output didn't work at all. `_option_list`
   (`importing.py:742-744`) strips only the list form. New finding. A typo like this is rare,
   but the fix is one line, and import should never write a cxy.toml that its own option check
   rejects (it could also validate options against the recipe at import time, as `cxy build`
   does). Test:
   ```python
   class Pkg(ConanFile):
       default_options = {'boost/*:header_only ': ' True'}
       def requirements(self): self.requires("boost/1.86.0")
   ```
   Expected: `boost = {version = "1.86.0", options = {header_only = true}}`.

3. **Don't report a build-tree include directory whose only configured file import left out.**
   Removes step 3. Import warns that it drops the `configure_file` call because nothing
   includes its output, then reports the directory as one no `configure_file` call writes. The
   directory should count as accounted for (or be dropped with the warning). **Repeats libField
   item 1** in spirit (build-tree include directory that nothing needs; there it was empty, here
   it holds only an unused version header), so 2 of 3 projects. Version headers configured into
   `${CMAKE_BINARY_DIR}/include` are very common. Test:
   ```cmake
   add_library(lib INTERFACE)
   target_include_directories(lib INTERFACE
     $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/src>
     $<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>)
   configure_file(src/lib/version.h.in ${CMAKE_CURRENT_BINARY_DIR}/include/lib/version.h)
   ```
   with nothing including `lib/version.h`: no problem, only the existing warning.

4. **Ignore include directories that don't exist.** Removes step 2. A directory that is neither
   in the source tree nor in the build tree after configuring holds no headers; drop it (with a
   warning) instead of counting it as a second include directory. New finding as such, but the
   same family as libField item 1 (a nonexistent build-tree include directory). Common in
   templates that add `tests/include` or `include` pre-emptively. Test:
   ```cmake
   add_library(lib INTERFACE)
   target_include_directories(lib INTERFACE src)
   add_executable(t tests/t.cpp)
   target_link_libraries(t lib)
   target_include_directories(t PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/tests/include)  # missing
   ```

5. **Read constant `$<BOOL:...>` conditions, at least the false ones.** Removes the problem in
   step 1. `$<$<BOOL:${MSVC}>:X>`, `$<$<BOOL:${WIN32}>:X>` and the like arrive with the variable
   already expanded, as `$<$<BOOL:>:X>` or `$<$<BOOL:1>:X>`. A constant condition can be
   evaluated: false adds nothing on this system, true adds `X`. Since the variable is lost, cxy
   cannot know the platform it stood for; a warning such as "a definition applies only where a
   CMake variable is true (here it is not): `_USE_MATH_DEFINES`; add it under a [when] table if
   needed" would let the user write the `[when.msvc.build]` by hand. Better still, read the
   CMakeLists source for `$<BOOL:${MSVC}>`/`${WIN32}`/`${APPLE}`/`${UNIX}` and map them to
   `msvc`/`windows`/`macos`/`unix`. New finding. Fairly common: `$<BOOL:${MSVC}>` is a usual
   way to write MSVC-only settings. Test:
   ```cmake
   add_executable(app main.cpp)
   target_compile_definitions(app PRIVATE $<$<BOOL:${MSVC}>:_USE_MATH_DEFINES>)
   ```

6. **Leave out Conan requirements that no target in the build links, or warn about them.**
   Removes step 7. **Repeats laser-safety-calc item 3** (benchmark in `[test_requires]`, linked by
   no test), so 2 of 3 projects. Import knows which packages each target links; a requirement
   that no target uses (here, used only by a separate sub-project in `applications/`) should not
   become a dependency of the library, or at least should be reported. Test:
   ```python
   def requirements(self):
       self.requires("boost/1.86.0")
       self.requires("fmt/10.2.1")   # no find_package(fmt) anywhere
   ```
   ```cmake
   find_package(Boost REQUIRED)
   add_library(lib INTERFACE)
   target_link_libraries(lib INTERFACE Boost::boost)
   ```

7. **Put compiler-specific flags under a compiler condition** (minor). Removes step 6. Flags that
   only GCC/Clang understand (`-W...`, `-pedantic`, `-fopenmp`) could go into
   `[when.'any(gcc, clang, apple-clang)'.build]` rather than `[build]`, since import can only see
   the branch of `if(MSVC)` that ran. New finding; very common pattern (`if(MSVC) /W4 else() -Wall`).
   Test: the `if(MSVC) ... else() target_compile_options(t PRIVATE -Wall) endif()` pattern;
   expected `[when.'any(gcc, clang, apple-clang)'.build] flags = ["-Wall"]`.

8. **Keep the GNU dialect** (minor). `-std=c++17` vs CMake's `-std=gnu++17`. **Repeats libField
   item 3.** No effect here.

9. **Don't add a nonexistent default `lib` directory to the include path** (cosmetic). cxy
   compiles with `-I<project>/lib` though the project has no `lib/`. New finding. Test: any
   header-only project with `include = "src"` and no `lib/`.

## Final cxy.toml

```toml
[package]
name = "libintegrate"
version = "1.3.1"
std = 17

[dependencies]
boost = {version = "1.86.0", force = true, options = {header_only = true}}

[dev-dependencies]
catch2 = "3.3.1"

[layout]
tests = "testing/CatchTests"
include = "src"

[build]
defines = ["TESTING"]

[when.'any(gcc, clang, apple-clang)'.build]
flags = ["-Wall", "-Wextra", "-Wno-unknown-pragmas", "-Wno-unused-parameter", "-Wno-array-bounds", "-pedantic", "-Werror", "-fopenmp"]
link-flags = ["-fopenmp"]

[when.msvc.build]
defines = ["_USE_MATH_DEFINES"]
flags = ["/W4", "/WX", "-wd4068", "/openmp"]
```

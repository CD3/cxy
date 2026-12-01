# Import report: libField

- Project: https://github.com/CD3/libField.git at master (commit 019443f554f33f2b38ccc7c26eca6f5cb5474fba)
- cxy: 9525b37
- System: Ubuntu 24.04.5 LTS, GCC 13.4.0, Conan profile `default` (gcc 13, cppstd gnu20, libstdc++11, build_type Release, Ninja Multi-Config)
- Outcome: works with cxy.toml changes

## Summary

libField is a header-only library (`add_library(Field INTERFACE)` over `src/`) built on Boost
headers, with one Catch2 test program (`testing/CatchTests`, globbed) that also uses HDF5's C++
API and, when CMake's `FindOpenMP` finds it, OpenMP. Import found the layout, dependencies,
definitions and flags correctly, but refused to write cxy.toml over two problems: an include
directory in the build tree that nothing writes and that does not even exist (a false positive),
and OpenMP coming from a CMake find module. With `--force` and `-fopenmp` added to `[build]`
flags and link-flags, `cxy build` and `cxy test` give the same result as the project's own CMake
build: one test program, all tests passed (30510 assertions in 25 test cases).

## Steps

### 1. Build-tree include directory that nothing writes

- Failed: `cxy import`:
  `Problem libField_CatchTests includes headers from include in the build tree, which no
  configure_file call that cxy can describe writes; cxy writes only configured files there`
- Cause: `CMakeLists.txt:30-35` gives `Field` the include directory
  `$<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>` (and installs it, lines 57-63), a
  leftover from a version header. `src/libField/version.h.in` still exists but no
  `configure_file` call uses it any more, and nothing includes `version.h`. Nothing writes into
  `<build>/include`; after import's configure, `build/cxy/import/cmake/include` does not exist.
  The check in `src/cxy/core/importing.py:1608-1621` reports every build-tree include directory
  not accounted for by a configured file, whether or not anything is ever in it.
- Changed: nothing in the project; reran `cxy import --force`. The written cxy.toml simply has no
  such directory, which is the same build, since the directory is empty.
- Kind: cxy bug worked around (false positive; `--force`)

### 2. OpenMP from FindOpenMP

- Failed: `cxy import`:
  `Problem libField_CatchTests is built with -fopenmp /usr/lib/gcc/x86_64-linux-gnu/13/libgomp.so
  /usr/lib/x86_64-linux-gnu/libpthread.a, which come from something other than a Conan package,
  such as a CMake find module; cxy builds only with Conan packages`
- Cause: `testing/CMakeLists.txt:1` `find_package(OpenMP)` and lines 25-27
  `if(OpenMP_CXX_FOUND) target_link_libraries(${testName} OpenMP::OpenMP_CXX)`. The library's
  headers use `#pragma omp parallel for` (`src/libField/Field.hpp:456` and others). Without
  OpenMP, the build still succeeds and the tests pass (`-Wno-unknown-pragmas` hides the pragmas),
  but it runs serially, which differs from the project's build.
- Changed: edited the written cxy.toml so that GCC compiles and links with OpenMP, which is what
  `OpenMP::OpenMP_CXX` gives with GCC (`-fopenmp` adds libgomp and pthread at link time):
  ```toml
  [build]
  flags = ["-Wall", "-Wextra", "-Wno-unknown-pragmas", "-Wno-unused-parameter", "-pedantic", "-Werror", "-fopenmp"]
  link-flags = ["-fopenmp"]
  ```
  `cxy build` then compiled with `-fopenmp` and linked with `-fopenmp`; `cxy test`:
  `All tests passed (30510 assertions in 25 test cases)`.
- Kind: cxy.toml edit

### Checks (no change needed)

- Completeness: the project's CMake (with `UNIT_TESTS=ON`) builds the interface library `Field`
  and one program, `libField_CatchTests`, from all 16 `testing/CatchTests/*.cpp`. cxy builds the
  header-only library from `src/` and one program, `libfield_tests`, from the same 16 files, with
  the same definitions (`HAVE_HDF5_CPP`, `TESTING`), the same warning flags, Boost, HDF5 and
  Catch2WithMain. A plain CMake Debug build of the project, in a scratch directory, gives the same
  test result as `cxy test`. `IntegrateTests.cpp`, `ASCIIIOTests.cpp` and `BinaryIOTests.cpp` are
  under `#ifdef HAVE_LIBINTEGRATE` / `HAVE_GPUTILS` and compile to nothing in both builds.
  `doc/` and `testing/client_project` and `testing/NoniusBenchmarks` are not part of the
  project's CMake build, so they are rightly left out.
- Release: `cxy build --release` fails in `Demos.cpp` with
  `error: 'new_strides$elems$' may be used uninitialized [-Werror=maybe-uninitialized]` inside
  Boost.MultiArray. The project's own CMake Release build fails the same way (GCC 13 at -O3 with
  `-Werror`), so this is the project's problem, and cxy reproduces it faithfully. Not changed.
- Small differences that do not affect the result:
  - cxy compiles with `-std=c++20`, CMake with `-std=gnu++20` (the profile has `cppstd=gnu20`
    and the project sets no standard). Import warns that the standard comes from the profile;
    `std = 20` is kept.
  - cxy links all of hdf5 (`hdf5_hl_cpp`, `hdf5_hl`, `hdf5_cpp`, `hdf5`); the project links only
    the `hdf5::hdf5_cpp` component.
  - hdf5 is in `[dependencies]`, though the project's CMake uses it only for the tests and its
    installed `libFieldConfig.cmake` requires only Boost. `src/libField/HDF5.hpp` does include
    `H5Cpp.h`, so a library dependency is defensible, but it makes hdf5 required for consumers of
    an exported package where upstream treats it as optional.
  - The test-only definitions and flags (`TESTING`, `HAVE_HDF5_CPP`, `-Werror`, ...) go in
    `[build]`; since the library is header-only, only the tests are compiled with them, as in
    the project.

## What cxy should do

1. **Don't report a build-tree include directory that nothing writes.** Removes step 1. If,
   after configuring, the directory does not exist or holds no header (and no custom command or
   `configure_file` output lands there), drop it, perhaps with a warning ("include directory X in
   the build tree is empty; left out"). Leftover `${CMAKE_CURRENT_BINARY_DIR}/include` entries
   from version headers or export headers that were removed are common in older CMake projects,
   and also from templates that add them pre-emptively. Test:
   ```cmake
   add_library(lib INTERFACE)
   target_include_directories(lib INTERFACE
     $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/src>
     $<BUILD_INTERFACE:${CMAKE_CURRENT_BINARY_DIR}/include>)
   ```
   (with headers in `src/` and nothing configured): should import without problems.

2. **Translate `OpenMP::OpenMP_CXX` into compiler flags.** Removes step 2. OpenMP is not a Conan
   package for GCC (it ships with the compiler), so cxy cannot get it from Conan; but what
   FindOpenMP gives is predictable: `-fopenmp` to compile and link with GCC (and Clang with
   libomp), `/openmp` with MSVC. Import could recognise the `-fopenmp` flag together with
   `libgomp`/`libpthread` and write `-fopenmp` into `flags` and `link-flags` (ideally under
   `[when.gcc.build]` / `[when.clang.build]`, with `/openmp` under `[when.msvc.build]`), or cxy
   could offer an `openmp = true` setting that does this per compiler. Optional OpenMP
   (`find_package(OpenMP)` + `if(OpenMP_CXX_FOUND)`) is fairly common in scientific and numeric
   C++ projects. Test:
   ```cmake
   find_package(OpenMP REQUIRED)
   add_executable(app main.cpp)
   target_link_libraries(app OpenMP::OpenMP_CXX)
   ```

3. **Keep the GNU dialect when the profile asks for it** (minor). The profile has
   `compiler.cppstd=gnu20` and the project's own build uses `-std=gnu++20`, but cxy builds with
   `-std=c++20`. Here it made no difference, but code relying on GNU extensions would fail. Either
   carry `gnu` through or mention it in the existing standard warning. Test: a project with no
   `CMAKE_CXX_STANDARD`, built with a `cppstd=gnu20` profile, whose source uses the GNU `typeof`
   keyword (`int a = 1; typeof(a) b = a;`), which compiles with `-std=gnu++20` but not
   `-std=c++20`.

4. **Link only the Conan components the project uses** (minor). The project links
   `hdf5::hdf5_cpp`; cxy links the whole hdf5 package, including the high-level libraries. Harmless
   here; worth recording the targets the project used (as `cmake = { targets = [...] }`) so that
   export reproduces them. Test: `target_link_libraries(t hdf5::hdf5_cpp)` with `hdf5` in
   conanfile.txt.

## Final cxy.toml

```toml
[package]
name = "libfield"
version = "0.9.1"
std = 20

[dependencies]
boost = {version = "1.80.0", options = {header_only = true}}
hdf5 = "1.14.1"

[dev-dependencies]
catch2 = "3.3.1"

[layout]
tests = "testing/CatchTests"
include = "src"

[build]
defines = ["HAVE_HDF5_CPP", "TESTING"]
flags = ["-Wall", "-Wextra", "-Wno-unknown-pragmas", "-Wno-unused-parameter", "-pedantic", "-Werror", "-fopenmp"]
link-flags = ["-fopenmp"]
```

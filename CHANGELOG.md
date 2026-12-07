# Changelog

## Unreleased

### Added

- `cxy package` makes a Conan package of the project, which other projects can require: it
  exports the project and runs `conan create`. The exported `conanfile.py` packages the project,
  with a Conan component for each library that requires what the library links and passes on
  its definitions, system libraries and OpenMP, and `shared` and `fPIC` options. The exported
  `CMakeLists.txt` installs the libraries' headers, configured ones included, in the
  `development` component.
- `cxy package` tests the package with the project's `test_package/`, or else one that cxy
  writes in the build directory, which finds the package with CMake, includes a header of each
  library and links them all; `--no-test` skips it. `cxy test-package` runs the test again,
  against the package in Conan's cache. Packages carry the project's license files.
- `cxy recipe INDEX` adds the project's version to an index of recipes laid out as
  conan-center-index, with a recipe that downloads the version's source archive, recorded with
  its SHA-256 in `conandata.yml`, and builds it with the version's `CMakeLists.txt`. `--create`
  builds and tests it.
- `description`, `license`, `homepage`, `repository`, `topics`, `license-files` and `source` in
  `[package]`, which package recipes carry.
- `docs/examples.md`, example projects with their trees and `cxy.toml` files, from the fewest
  settings to dependencies, tests, `[when]` tables and configured files.
- `[configure.files.NAME]` and `[configure.values]` declare headers that CMake's `configure_file`
  makes from templates, such as a version header, in managed builds and exported projects. cxy
  checks that every variable a template uses has a value, and an entry can read another's output
  with `from`, for projects that configure a file twice. `cxy import` writes them from the project's
  `configure_file` calls, which a hook records with their values as CMake configures, and
  reports other headers that a project includes from its build tree, rather than leaving them
  out silently. A second call that configures a file in place reads the first one's output.
- Templates get the package's name and version without `[configure.values]`, as
  `PROJECT_NAME`, `PROJECT_VERSION` and its parts, and `CXY_VERSION` for the version with any
  suffix, such as `-rc1`. `[configure.values]` overrides them, and `cxy import` leaves out values
  that equal them. The generated `project()` call now has the version.
- `[bin.NAME]` takes `include`, a directory of headers that the program's sources include.
  `cxy import` writes it from a program's own include directories, rather than dropping them.
- `openmp = true` in `[build]`, `[lib]`, `[bin]`, their named and `[when]` forms, compiles
  and links with the compiler's OpenMP through CMake's `FindOpenMP`, and a library passes it on.
  `cxy import` writes it for targets that link `OpenMP::OpenMP_CXX`, also through
  `$<TARGET_EXISTS:...>` or a find_package in a subdirectory, rather than reporting `-fopenmp`
  and `libgomp` as problems.
- `std = "gnu20"` and the like compile with GCC's and Clang's extensions, as `-std=gnu++20`,
  and Conan builds the dependencies with `compiler.cppstd=gnu20`, or `20` with MSVC, which has
  no GNU dialect. `cxy import` writes it for
  projects that compile that way, as CMake does by default, since code can behave differently
  in the two dialects.
- `cxy import --force` writes a `cxy.toml` even when cxy can't describe the project, for you to
  fix by hand.
- `cxy install` builds the programs with optimizations and installs them to `~/.local`, or
  `--prefix`, with the shared libraries they use. The generated and exported `CMakeLists.txt`
  have `install()` rules, so CMake does the work, and `cmake --install` works without cxy.
- Editors with clangd work without setup: builds copy the compile database to
  `build/compile_commands.json`, where clangd looks, and `cxy configure` writes it without
  compiling.
- `[when.'<condition>']` tables in `cxy.toml` add definitions and flags for some platforms,
  compilers or build types, such as `[when.windows.build]` or `[when.msvc.lib.core]`. Managed
  builds test them against the Conan profile, and `cxy export` writes them as CMake conditions.
- `link-flags` and `system-libs` settings, in `[build]`, `[lib]`, `[bin]` and their named and
  `[when]` forms. `link-flags` is only for `[build]` and programs. `cxy import` now carries a
  project's own link options into them, rather than reporting them as problems.
- `[when.'<condition>'.dependencies]` and `dev-dependencies`, for packages that only some
  platforms need, and `cxy add --when <condition>`. The exported conanfile and CMakeLists.txt
  ask for them only on those platforms.
- `shared` and `extra-sources` in `[when]` library and program tables, for libraries that are
  shared on some platforms only, and for directories of sources that only some platforms
  compile, such as `lib/win32`.
- `cxy import` accepts a project with one program whose `main()` is in a file not named
  `main.cpp`, such as `src/app.cpp`, and describes it in a `[bin.NAME]` table with `main`,
  rather than reporting a problem.
- `cxy import` reads the settings that a project sets with generator expressions on the
  compiler, platform or build type into `[when]` tables, with the branches that don't apply
  where it runs. Before, those that applied looked unconditional, and the others were lost
  without a report.
- `cxy import` reads `$<BOOL:${MSVC}>` and the like, which CMake has turned into `$<BOOL:>` or
  `$<BOOL:1>` by the time import sees them, as tests of the platform, by finding them in the
  project's CMake code. Other `$<BOOL:…>` conditions and `$<TARGET_EXISTS:…>` are taken as they
  turned out when CMake configured the project, with a warning, rather than being problems. An
  interface library's definitions under conditions go in `[when]` tables too.
- `cxy import` leaves out a build-tree include directory that nothing configures or builds files
  into, with a warning, rather than reporting a problem.
- `cxy import --update` doesn't count a value you moved into a `[when]` table as a change, and is
  an error on another system or compiler than the last import, unless `--any-configuration`.
  `cxy-import.json` records them.
- `cxy lock --profile A --profile B` locks for several platforms at once. `cxy.lock` records the
  CMake names of conditional dependencies, which `cxy export` needs where they aren't installed.
- `cxy import --update` merges the project's changes since the last import into `cxy.toml`,
  keeping your own, and asks which value to use when a setting changed on both sides.
  `--resolve yours` or `--resolve upstream` decides without asking. `cxy import` now also writes
  `cxy-import.json`, the record that the merge needs.
- `cxy build`, `run` and `test` warn when the CMake or Conan files that `cxy.toml` was imported
  from have changed.

### Changed

- `[overrides]` is now `[dependency-overrides]`, which says what it overrides. `[overrides]` is
  no longer accepted; rename it in existing `cxy.toml` files. `cxy add --override` is unchanged.
- `cxy lock` takes `--profile`, `--release` and `--verbose` itself, and `--profile` may be
  repeated.
- Managed builds write a `CMakeLists.txt` for each build type, in `build/cxy/source/`, so
  Debug and Release builds no longer reconfigure each other.
- `cxy port` is now `cxy import`, the reverse of `cxy export`. It writes a `cxy.toml` that
  describes the project as it is, and never changes the project's layout, which "port"
  suggested. There is no `port` alias: run `cxy import` instead, with the same options. Its
  work directory is now `build/cxy/import`, so `build/cxy/port` can be deleted.

### Fixed

- On Windows, `cxy run` and `cxy test` put the folders of shared dependencies on `PATH`, so
  their programs find the DLLs.
- `cxy import` writes the configured headers of header-only libraries, into the library, rather
  than leaving out their `configure_file` calls and reporting the build-tree directory.
- `cxy import` ignores spaces around the keys and values of a recipe's `default_options`
  dictionary, as Conan does, so `{'boost/*:header_only ': ' True'}` no longer makes a
  `cxy.toml` that cxy rejects.
- `cxy import` leaves out include directories that don't exist, with a warning, rather than
  reporting several include directories.
- `cxy import` reports the files in a build-tree include directory that no `configure_file`
  call wrote, such as headers that `execute_process` copied there, even when a configured file
  is there too. Before, one configured file hid the rest.
- `cxy import` recognizes a definition with a quoted value that a Conan package gives, such as
  Boost's `BOOST_STACKTRACE_ADDR2LINE_LOCATION="/usr/bin/addr2line"`, rather than reporting it
  as a problem.

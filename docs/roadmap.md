# Roadmap

Features to implement, in no particular order. Designs for review go in their own files in
`docs/`. Decisions go in `design-notes.md`.

## Keeping an imported cxy.toml up to date

`cxy import --update`, conflicts reported and decided by the user, and a warning when the
project's CMake or Conan files have changed. Designed in `import-update.md`.

## Editor tooling

Done for clangd: builds copy the compile database to `build/compile_commands.json`, which clangd
finds by itself, and `cxy configure` writes it without compiling. What is left:

- CI runs the clangd test only where clangd is installed, which is Windows. Installing a pinned
  clangd in CI, for example the `clangd` Python package, would cover Linux and macOS too.
- Projects with another `layout.build` need a `.clangd` file; cxy could offer to write one.
- Microsoft's C/C++ extension for VS Code needs a setting, which cxy could write to
  `.vscode/settings.json` on request.

## Setting up Visual C++ on Windows

cxy uses whichever `cl.exe` is first on `PATH`, so on Windows it must run in a shell that has
Visual C++ set up, and for the right architecture. From VS 2022's Developer Command Prompt or
Developer PowerShell, which start the 32-bit compiler, a new project fails to link: Conan builds
the dependencies for the profile's `arch=x86_64`, and Ninja compiles the project for x86
("library machine type 'x64' conflicts with target machine type 'x86'"). The x64 Native Tools
Command Prompt works, after `cxy clean`, since CMake caches the compiler it found. CI never sees
this, because it calls `vcvars64.bat` first.

- When the profile's compiler is `msvc`, run CMake's configure and build in the environment of
  the `conanvcvars.bat` that Conan writes beside the toolchain, which finds Visual Studio with
  `vswhere` and sets up the compiler for the profile's architecture. cxy would then work from a
  plain `cmd` or PowerShell window, and the architecture would always match the dependencies.
  Check first that Conan writes it for an MSVC profile with the Ninja generator.
- Also check, after configuring, that the compiler CMake chose matches the profile's `arch`, and
  stop with an error that names both and says to run `cxy clean`, rather than failing to link.
- Add a Windows end-to-end job that doesn't call `vcvars64.bat`.
- Until then, the README says to use the x64 Native Tools Command Prompt.

## Visual Studio

Visual Studio can't open a managed build usefully: the generated `CMakeLists.txt` is in
`build/cxy/source/<type>/`, is rewritten when `cxy.toml` changes, and needs Conan's toolchain, so
opening it would configure a second build of its own without the dependencies. What works today,
untested, is `cxy export`, then `conan install . -s build_type=Debug --build=missing`, which writes
`CMakeUserPresets.json` at the root, then opening the folder. The export is a snapshot, so it
must be run again after adding or removing files or changing `cxy.toml`.

- Let Visual Studio open the managed build itself, so that it builds in cxy's `build/` with
  Conan's toolchain, and cxy and the IDE share one build.
- Check whether `.vs/CMakeWorkspaceSettings.json`, whose `sourceDirectory` can name another
  directory, can point it at the generated `CMakeLists.txt`.
- Or write a `CMakeUserPresets.json` at the root with cxy's build directories, toolchain and
  generator. Presets belong beside a `CMakeLists.txt`, so this may need the setting above too.
- Conan's presets for Visual C++ with Ninja name the architecture, so Visual Studio should set up
  the x64 compiler itself. Check that, since it would avoid the x86 problem above.
- Test both with VS 2022 on Windows first.

## Install command

Done: `cxy install` builds in Release and runs `cmake --install` for the `runtime` component,
the programs and the project's shared libraries, to `~/.local` or `--prefix`. What is left:

- Installing from a path or a Git URL, as `cargo install --git` does.
- Shared libraries from Conan packages, which are not installed; Conan's `runtime_deploy`
  deployer, or CMake's `install(RUNTIME_DEPENDENCY_SET)`, could copy them.
- Uninstalling, from CMake's `install_manifest.txt`.
- An option to install the `development` component, which has the headers and static
  libraries now, for a library's users; it would want CMake package files too.

## Package command

Done: `cxy package` exports the project, whose recipe now packages it, with a component for each
library, and runs `conan create`. What is left:

- CMake package files (`install(EXPORT)`, a config file and a version file), with
  `$<BUILD_INTERFACE:…>` around the include directories, so that `cxy install --dev` can install
  a library for CMake projects that don't use Conan.
- Uploading, which `conan upload` does now.
- `cxy package --shared` and the like, to package other variants than the default one.
- `cxy import` could read the description, license, homepage and topics from a recipe.

Also done: a generated `test_package`, and `cxy recipe` for indexes of recipes.

## A build script from export

An option to `cxy export`, such as `--script`, that writes a short shell script running Conan and
CMake on the exported `conanfile.py` and `CMakeLists.txt`. It shows how to call the tools
correctly, and lets people who don't use cxy build the project.

- It should mirror what cxy runs: the profile, build type, generators, and the `--build=missing`
  and lockfile options, then the configure, build and test steps.
- Windows needs a PowerShell or batch version, or the script should be documented as POSIX only.

## Adding cxy's tool configuration to an existing project

`cxy new` and `cxy init` write `.clang-format` and `.clang-tidy`, but `cxy import` writes only
`cxy.toml`. An option, such as `cxy import --configs`, or a separate command, should add the
configuration files that cxy's tools use, such as `.clang-format`, `.clang-tidy` and
`.gersemirc`.

- Never overwrite a file the project already has: report it, and offer to show the difference.
- A team project may not want cxy's style imposed, so this stays opt-in.

## Custom default configuration files

Use the user's own defaults for the configuration files that `new`, `init` and the option above
write, instead of cxy's built-in ones, when they exist. For example,
`~/.config/cxy/defaults/.clang-tidy`.

- Follow the XDG base directories, `$XDG_CONFIG_HOME/cxy` with `~/.config/cxy` as the fallback,
  and the platform's equivalent on Windows and macOS.
- A file that exists replaces the built-in one. There is no merging.
- Perhaps a command to see which defaults are used, and where they come from.

## A skill for AI agents

A command, such as `cxy skill`, that writes instructions telling an AI coding agent how to use
cxy in the project: which commands to run for building, testing, formatting and linting, what
`cxy.toml` holds, and what not to edit by hand, such as `cxy.lock` and the files in `build/cxy`.

- Write it in the formats agents read, such as a `SKILL.md` for Claude Code (in
  `.claude/skills/cxy/`), or a section for `AGENTS.md` or `CLAUDE.md`.
- Generate it from the installed cxy's commands and help text, so it matches the version, and
  include project details such as the components and the test framework.
- Never overwrite a file the project already has. Report it, as for configuration files.

## Installing compilers

Trying the newest C++ features often needs a GCC or Clang newer than the system's package
manager has. cxy should install one, and build with it, without anyone building a compiler by
hand. It should use an existing compiler manager rather than build compilers itself.

- Candidates to evaluate:
  - conda-forge's prebuilt GCC and Clang, through pixi or micromamba: per-user, with no root
    needed, on Linux, macOS and Windows;
  - Homebrew's `gcc` and `llvm`, on macOS and Linux;
  - apt.llvm.org and the Ubuntu toolchain PPA, for Debian and Ubuntu, though they need root;
  - Spack, which builds compilers from source, including versions that no one packages yet;
  - xPack's GCC and Clang binaries;
  - Conan's own tool requirements, if ConanCenter has usable compiler recipes. This needs
    checking.
- Check for each one: how new its versions are, the platforms it covers, whether it needs root,
  how long an install takes, and whether its standard library and linker work with Conan
  packages built by the system compiler.
- cxy would then write a Conan profile for the installed compiler: `compiler`,
  `compiler.version`, `compiler.libcxx`, and the executables in
  `tools.build:compiler_executables`. You would choose it with `--profile`, or a setting in
  `cxy.toml`.
- Possible commands: `cxy toolchain add gcc@15`, `cxy toolchain list`, and
  `cxy toolchain remove`.
- Packages from ConanCenter must be built from source for a compiler version that has no
  prebuilt binaries. `--build=missing` already does that, but the first build is slow.

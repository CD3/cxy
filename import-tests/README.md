# Import tests

Tests of `cxy import` on real projects. `projects.toml` lists them, each one a git repository,
local or remote, at a branch, tag or commit:

```toml
[projects.demo]
source = "https://github.com/OWNER/demo.git"
ref = "v2.0.3"
```

A test clones the project, puts it back to its ref, and runs `cxy import` and `cxy build` in it,
and `cxy test` if `test = true`. It passes if they all succeed with no change to the project.

```sh
uv run poe import-tests                 # test the projects that haven't passed here
uv run poe import-tests run NAME        # test one project, even if it passed
uv run poe import-tests run --all       # test every project, to check that they still pass
uv run poe import-tests status          # the last result of each project
uv run poe import-tests sync            # clone what's missing and fetch the rest
uv run poe import-tests reset NAME      # put a clone back to its ref
```

Clones, logs and results are in `.import-tests/` in the repository, which git ignores, or in
`$CXY_IMPORT_TESTS_DIR`. Results belong to the machine, so each machine, platform and compiler
tests what hasn't passed on it. A project that passed is tested again only when its ref moves to
another commit, or with `run NAME` or `--all`. A local repository is cloned like any other, so
only its commits are tested, not its uncommitted changes.

Only list projects that you trust: importing runs their CMake and Conan code.

## When a project fails

1. Ask Claude Code to use the `import-tester` agent on the project. It works in the clone until
   the project imports and builds, changing `cxy.toml` and, when it must, the project's own
   files. It never changes cxy.
2. It writes `reports/NAME.md`, which says step by step what failed, what it changed and why, and
   what cxy should do so that none of it is needed. `reports/NAME.patch` has its changes.
3. Make cxy do what the report asks, then test the project again with
   `uv run poe import-tests run NAME`. Once it passes, the report has served its purpose: delete
   it, or keep it as a record.

## Adding a project

Add it to `projects.toml` and run `uv run poe import-tests`. It is cloned and tested, and the
projects that already passed are not.

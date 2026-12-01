"""Test `cxy import` on real projects, which projects.toml lists.

    uv run poe import-tests                 # clone what's missing, test what hasn't passed
    uv run poe import-tests run --all       # test every project, to check that they still work
    uv run poe import-tests run NAME...     # test these projects
    uv run poe import-tests status          # the last result of each project, on this machine
    uv run poe import-tests sync            # clone what's missing and fetch the rest
    uv run poe import-tests reset NAME      # put a clone back to its ref, for working on it
    uv run poe import-tests info NAME       # where a project's clone and report are, as JSON

A test resets the clone to its ref, then runs `cxy import` and `cxy build` in it, and `cxy test`
if the project says so. A project passes if they all succeed without any change. The clones,
logs and results are in .import-tests/ in the repository, or $CXY_IMPORT_TESTS_DIR, and the
results are for this machine only, so each machine tests what hasn't passed on it.
$CXY_IMPORT_TESTS_CONFIG names another projects.toml.

Projects that must not be committed, such as private repositories, go in projects.local.toml
beside projects.toml, which git ignores, or in the file that $CXY_IMPORT_TESTS_LOCAL names.
They are private: their reports go in the work directory, not in import-tests/reports/.
"""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parent
CONFIG = Path(os.environ.get("CXY_IMPORT_TESTS_CONFIG", HERE / "projects.toml"))
LOCAL = Path(os.environ.get("CXY_IMPORT_TESTS_LOCAL", HERE / "projects.local.toml"))
SYSTEM = platform.system()  # Linux, Darwin or Windows


@dataclass
class Project:
    name: str
    source: str
    """A git URL, or a path to a local repository, absolute or relative to projects.toml."""
    ref: str | None = None
    """A branch, tag or commit; the default branch if None."""
    path: str = "."
    """Where the project is in the repository, for one that isn't at the top."""
    profile: str = "default"
    test: bool = False
    platforms: list[str] = field(default_factory=list)
    """The systems to test on (Linux, Darwin, Windows), or all if empty."""
    notes: str = ""
    private: bool = False
    """From the local file: its report stays out of the repository."""
    config: Path = CONFIG
    """The file that lists it, which a relative source is relative to."""


def work_dir() -> Path:
    return Path(os.environ.get("CXY_IMPORT_TESTS_DIR", REPOSITORY / ".import-tests"))


def clone_dir(project: Project) -> Path:
    return work_dir() / "clones" / project.name


def project_dir(project: Project) -> Path:
    return clone_dir(project) / project.path


def report_path(project: Project) -> Path:
    directory = work_dir() / "reports" if project.private else HERE / "reports"
    return directory / f"{project.name}.md"


def load() -> dict[str, Project]:
    known = set(Project.__dataclass_fields__) - {"name", "private", "config"}
    projects: dict[str, Project] = {}
    for config, private in ((CONFIG, False), (LOCAL, True)):
        if private and not config.is_file():
            continue
        with config.open("rb") as file:
            table = tomllib.load(file).get("projects", {})
        for name, settings in table.items():
            where = f"{config.name}: projects.{name}"
            unknown = set(settings) - known
            if unknown:
                sys.exit(f"{where}: unknown settings {', '.join(sorted(unknown))}")
            if "source" not in settings:
                sys.exit(f"{where}: source is required")
            if name in projects:
                sys.exit(f"{where}: {projects[name].config.name} has a project of that name too")
            projects[name] = Project(name, **settings, private=private, config=config)
    return projects


def source_url(project: Project) -> str:
    if "://" in project.source or project.source.startswith("git@"):
        return project.source
    return str((project.config.parent / Path(project.source).expanduser()).resolve())


def git(*args: str, cwd: Path | None = None) -> str:
    # Fail rather than wait for a password that nobody will type.
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=environment)
    if done.returncode != 0:
        message = f"git {' '.join(args)} failed:\n{done.stderr.strip()}"
        if "terminal prompts disabled" in done.stderr:
            message += (
                "\nThe repository needs credentials: use an SSH URL, or set up a git "
                "credential helper, so that git can clone without asking."
            )
        raise RuntimeError(message)
    return done.stdout.strip()


def sync(project: Project) -> str:
    """Clone or fetch a project, and return the commit of its ref."""
    clone = clone_dir(project)
    if not (clone / ".git").is_dir():
        print(f"cloning {project.name} from {project.source}", flush=True)
        clone.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--quiet", source_url(project), str(clone))
    else:
        git("fetch", "--quiet", "--tags", "--force", "origin", cwd=clone)
    if project.ref is None:
        return git("rev-parse", "origin/HEAD", cwd=clone)
    for candidate in (f"origin/{project.ref}", f"refs/tags/{project.ref}", project.ref):
        try:
            return git("rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}", cwd=clone)
        except RuntimeError:
            continue
    raise RuntimeError(f"no branch, tag or commit named {project.ref}")


def reset(project: Project, commit: str) -> None:
    """Put a clone back to a commit, without anything that a test or a person added."""
    clone = clone_dir(project)
    git("checkout", "--quiet", "--force", "--detach", commit, cwd=clone)
    git("clean", "--quiet", "-ffdx", cwd=clone)
    # Submodules at the commits that the project records, with their URLs relative to its own.
    git("submodule", "--quiet", "sync", "--recursive", cwd=clone)
    git("submodule", "--quiet", "update", "--init", "--recursive", "--force", cwd=clone)
    git("submodule", "--quiet", "foreach", "--recursive", "git clean -ffdx", cwd=clone)


def cxy() -> list[str]:
    """The cxy of this repository's environment."""
    found = shutil.which("cxy", path=str(Path(sys.executable).parent))
    return [found] if found else ["uv", "run", "--project", str(REPOSITORY), "cxy"]


def cxy_commit() -> str:
    try:
        commit = git("rev-parse", "--short", "HEAD", cwd=REPOSITORY)
        dirty = git("status", "--porcelain", "--untracked-files=no", cwd=REPOSITORY)
    except RuntimeError:
        return "unknown"
    return commit + ("-dirty" if dirty else "")


def results_file() -> Path:
    return work_dir() / "results.json"


def load_results() -> dict[str, dict]:
    try:
        return json.loads(results_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_results(results: dict[str, dict]) -> None:
    results_file().parent.mkdir(parents=True, exist_ok=True)
    results_file().write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", "utf-8")


def test(project: Project, commit: str) -> dict:
    """Run the steps of a test, and return its result."""
    reset(project, commit)
    log_path = work_dir() / "logs" / f"{project.name}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    steps = [["import", "--profile", project.profile], ["build", "--profile", project.profile]]
    if project.test:
        steps.append(["test", "--profile", project.profile])
    started = time.time()
    failed = None
    with log_path.open("w", encoding="utf-8") as log:
        log.write(f"# {project.name} at {commit}, cxy {cxy_commit()}, {SYSTEM}\n")
        for step in steps:
            command = [*cxy(), *step]
            log.write(f"\n$ cxy {' '.join(step)}\n")
            log.flush()
            print(f"  cxy {step[0]}", flush=True)
            done = subprocess.run(
                command,
                cwd=project_dir(project),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )
            log.write(f"[exit {done.returncode}]\n")
            if done.returncode != 0:
                failed = step[0]
                break
    return {
        "outcome": "fail" if failed else "pass",
        "failed_step": failed,
        "commit": commit,
        "ref": project.ref,
        "cxy": cxy_commit(),
        "system": SYSTEM,
        "seconds": round(time.time() - started),
        "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "log": str(log_path),
    }


def applies(project: Project) -> bool:
    return not project.platforms or SYSTEM in project.platforms


def command_run(projects: dict[str, Project], names: list[str], every: bool) -> int:
    results = load_results()
    chosen = [projects[n] for n in names] if names else list(projects.values())
    failures = []
    errors = []
    for project in chosen:
        if not names and not applies(project):
            continue
        try:
            commit = sync(project)
        except RuntimeError as error:
            print(f"{project.name}: {error}", file=sys.stderr)
            errors.append(project.name)
            continue
        last = results.get(project.name, {})
        if (
            not names
            and not every
            and last.get("outcome") == "pass"
            and last.get("commit") == commit
        ):
            continue
        print(f"testing {project.name} at {commit[:12]}", flush=True)
        result = test(project, commit)
        results[project.name] = result
        save_results(results)
        if result["outcome"] == "pass":
            print(f"  passed in {result['seconds']}s", flush=True)
        else:
            print(f"  failed at cxy {result['failed_step']}; see {result['log']}", flush=True)
            failures.append(project.name)
    if errors:
        print(f"\ncould not clone or check out: {', '.join(errors)}")
    if failures:
        print(
            f"\n{len(failures)} failed: {', '.join(failures)}\n"
            "To find out what each needs, ask Claude Code to use the import-tester agent on it.",
        )
    if errors or failures:
        return 1
    print("\nall passed" if chosen else "\nno projects in projects.toml")
    return 0


def command_status(projects: dict[str, Project]) -> int:
    results = load_results()
    rows = [("project", "ref", "result", "commit", "cxy", "when")]
    for project in projects.values():
        result = results.get(project.name)
        if not applies(project):
            outcome = f"not on {SYSTEM}"
        elif result is None:
            outcome = "untested"
        else:
            outcome = result["outcome"]
            if result["failed_step"]:
                outcome += f" ({result['failed_step']})"
        rows.append(
            (
                project.name,
                project.ref or "(default)",
                outcome,
                (result or {}).get("commit", "")[:12],
                (result or {}).get("cxy", ""),
                (result or {}).get("when", ""),
            )
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("run", help="test the projects that haven't passed, or these")
    run.add_argument("names", nargs="*")
    run.add_argument("--all", action="store_true", help="test every project")
    commands.add_parser("status", help="show the last result of each project")
    sync_parser = commands.add_parser("sync", help="clone what's missing and fetch the rest")
    sync_parser.add_argument("names", nargs="*")
    reset_parser = commands.add_parser("reset", help="put a clone back to its ref")
    reset_parser.add_argument("name")
    reset_parser.add_argument("--print-dir", action="store_true", help="print the project dir")
    info_parser = commands.add_parser("info", help="where a project's clone and report are")
    info_parser.add_argument("name")
    args = parser.parse_args()
    projects = load()
    names = getattr(args, "names", None) or ([args.name] if hasattr(args, "name") else [])
    unknown = [n for n in names if n not in projects]
    if unknown:
        sys.exit(f"not in projects.toml: {', '.join(unknown)}")
    if args.command in (None, "run"):
        return command_run(projects, names, getattr(args, "all", False))
    if args.command == "status":
        return command_status(projects)
    if args.command == "info":
        project = projects[args.name]
        report = report_path(project)
        information = {
            "name": project.name,
            "source": project.source,
            "ref": project.ref,
            "profile": project.profile,
            "test": project.test,
            "notes": project.notes,
            "private": project.private,
            "project_dir": str(project_dir(project)),
            "report": str(report),
            "patch": str(report.with_suffix(".patch")),
        }
        print(json.dumps(information, indent=2))
        return 0
    try:
        if args.command == "sync":
            for project in [projects[n] for n in names] or projects.values():
                print(f"{project.name}: {sync(project)[:12]}")
        else:
            project = projects[args.name]
            reset(project, sync(project))
            print(project_dir(project) if args.print_dir else f"reset {project_dir(project)}")
    except RuntimeError as error:
        sys.exit(f"{project.name}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

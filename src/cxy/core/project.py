"""Locate a project and classify its source files."""

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from cxy.core import conditions
from cxy.core import manifest as manifests
from cxy.core.errors import CxyError
from cxy.core.manifest import (
    HEADER_SUFFIXES,
    SOURCE_SUFFIXES,
    Component,
    Conditional,
    Kind,
    Manifest,
)


@dataclass(frozen=True)
class ComponentSources:
    """The files found for a library or program, relative to the project root."""

    component: Component
    sources: tuple[str, ...] = ()
    """What it compiles, apart from a program's main file."""
    main: str | None = None
    has_headers: bool = False
    """Whether a library has public headers."""
    conditional: tuple[tuple[Conditional, tuple[str, ...]], ...] = ()
    """What it compiles only when a condition holds, from extra-sources in [when] tables."""

    @property
    def exists(self) -> bool:
        if self.component.kind is Kind.LIBRARY:
            return bool(self.sources) or self.has_headers
        return self.main is not None


@dataclass(frozen=True)
class Sources:
    """Source paths relative to the project root, in POSIX form."""

    components: tuple[ComponentSources, ...] = ()
    """Every component of the layout, including those without files."""
    unit_tests: tuple[str, ...] = ()
    """Tests beside the code they test. Each becomes its own program."""
    tests: tuple[str, ...] = ()
    """Sources in the tests directory. Together they become one program."""

    @classmethod
    def default(
        cls,
        manifest: Manifest,
        *,
        lib: tuple[str, ...] = (),
        app: tuple[str, ...] = (),
        main: str | None = None,
        has_headers: bool = False,
        unit_tests: tuple[str, ...] = (),
        tests: tuple[str, ...] = (),
    ) -> "Sources":
        """Return the sources of a project with one library and one program."""
        library, program = manifest.components
        return cls(
            (
                ComponentSources(library, lib, has_headers=has_headers),
                ComponentSources(program, app, main),
            ),
            unit_tests,
            tests,
        )

    @property
    def libraries(self) -> list[ComponentSources]:
        return [c for c in self.components if c.component.kind is Kind.LIBRARY and c.exists]

    @property
    def programs(self) -> list[ComponentSources]:
        return [c for c in self.components if c.component.kind is Kind.PROGRAM and c.exists]

    @property
    def compiled(self) -> tuple[str, ...]:
        """The sources of every component, apart from main files."""
        return tuple(source for c in self.components for source in c.sources)

    def for_host(self, settings: Mapping[str, str]) -> "Sources":
        """The sources of a build with these Conan host settings."""
        return replace(
            self,
            components=tuple(
                replace(
                    found,
                    sources=(
                        *found.sources,
                        *(
                            file
                            for conditional, files in found.conditional
                            if conditions.evaluate(conditional.condition, settings)
                            for file in files
                        ),
                    ),
                    conditional=(),
                )
                for found in self.components
            ),
        )

    def described_by(self, manifest: Manifest) -> "Sources":
        """The same files, with the components as a manifest describes them, such as one
        whose [when] conditions are resolved."""
        current = {component.where: component for component in manifest.components}
        return replace(
            self,
            components=tuple(
                replace(found, component=current.get(found.component.where, found.component))
                for found in self.components
            ),
        )


@dataclass(frozen=True)
class Project:
    root: Path
    manifest: Manifest

    @classmethod
    def find(cls, start: Path | None = None) -> "Project":
        start = (start or Path.cwd()).resolve()
        for directory in (start, *start.parents):
            if (directory / manifests.FILENAME).is_file():
                return cls(directory, manifests.load(directory / manifests.FILENAME))
        raise CxyError(f"no {manifests.FILENAME} in {start} or any parent directory")

    @property
    def build_dir(self) -> Path:
        """Where cxy keeps its files, apart from other users of the build directory.

        An exported project builds in ``build/Debug``, which must not collide with ours on
        a case-insensitive filesystem.
        """
        return self.root / self.manifest.layout.build / "cxy"

    def sources(self) -> Sources:
        manifest = self.manifest
        components = manifest.components
        # (directory, component index or None for the tests directory, whether it holds
        # headers, and the [when] table whose condition it depends on, if any)
        claims: list[tuple[PurePosixPath, int | None, bool, int | None]] = [
            (PurePosixPath(manifest.layout.tests), None, False, None)
        ]
        for index, component in enumerate(components):
            if component.directory is not None:
                claims.append((PurePosixPath(component.directory), index, False, None))
            if component.include is not None:
                claims.append((PurePosixPath(component.include), index, True, None))
        indices = {component.where: index for index, component in enumerate(components)}
        for when, conditional in enumerate(manifest.when):
            for where, directories in conditional.sources.items():
                for directory in directories:
                    claims.append((PurePosixPath(directory), indices[where], False, when))
        conditional: list[dict[int, list[str]]] = [{} for _ in components]
        found: list[list[str]] = [[] for _ in components]
        mains: list[str | None] = [None for _ in components]
        headers = [False for _ in components]
        unit_tests: list[str] = []
        tests: list[str] = []
        for path in self._files():
            # The deepest configured directory containing the file decides its role.
            # A program's main file may also be outside every directory.
            matches = [claim for claim in claims if path.is_relative_to(claim[0])]
            depth = max((len(d.parts) for d, _, _, _ in matches), default=0)
            deepest = [claim for claim in matches if len(claim[0].parts) == depth]
            owners = [(index, public) for _, index, public, _ in deepest]
            if (
                path.suffix in SOURCE_SUFFIXES
                and (when := next((w for _, _, _, w in deepest if w is not None), None)) is not None
            ):
                index = next(i for _, i, _, w in deepest if w == when)
                assert index is not None
                if any(fnmatchcase(path.name, p) for p in manifest.layout.test_patterns):
                    raise CxyError(
                        f"{path.as_posix()} would be a test only where "
                        f"{manifest.when[when].where} applies, which cxy cannot do yet; "
                        "move it out of that directory"
                    )
                conditional[index].setdefault(when, []).append(path.as_posix())
                continue
            if path.suffix in HEADER_SUFFIXES:
                for index, public in owners:
                    if public and index is not None:
                        headers[index] = True
                continue
            name = path.as_posix()
            owned = sorted({index for index, public in owners if index is not None and not public})
            if any(index is None for index, _ in owners):
                tests.append(name)
            elif any(fnmatchcase(path.name, p) for p in manifest.layout.test_patterns):
                unit_tests.append(name)
            elif (
                program := next(
                    (i for i, c in enumerate(components) if c.is_main(path, i in owned)), None
                )
            ) is not None:
                if (main := mains[program]) is not None:
                    raise CxyError(f"both {main} and {name} look like the application's main file")
                mains[program] = name
            elif owned:
                found[owned[0]].append(name)
        return Sources(
            tuple(
                ComponentSources(
                    component,
                    tuple(found[i]),
                    mains[i],
                    headers[i],
                    tuple(
                        (manifest.when[when], tuple(files))
                        for when, files in sorted(conditional[i].items())
                    ),
                )
                for i, component in enumerate(components)
            ),
            tuple(unit_tests),
            tuple(tests),
        )

    def files(self) -> list[Path]:
        """Return every file in the layout directories and directly in the root."""
        found = {path for path in self.root.iterdir() if path.is_file()}
        for top in self._tops():
            found.update(self._walk(top))
        found.update(self.root / main for main in self._main_files())
        return sorted(found)

    def _main_files(self) -> list[str]:
        """Programs' main files, which may be outside every directory."""
        mains = [c.main for c in self.manifest.components if c.main is not None]
        return [m for m in mains if PurePosixPath(m).suffix and (self.root / m).is_file()]

    def _tops(self) -> set[str]:
        manifest = self.manifest
        extra = {d for c in manifest.when for ds in c.sources.values() for d in ds}
        return {manifest.layout.tests, *manifest.include_directories, *extra}

    def _files(self) -> list[PurePosixPath]:
        found = {
            PurePosixPath(path.relative_to(self.root).as_posix())
            for top in self._tops()
            for path in self._walk(top)
            if path.suffix in SOURCE_SUFFIXES | HEADER_SUFFIXES
        }
        found.update(map(PurePosixPath, self._main_files()))
        return sorted(found)

    def _walk(self, top: str) -> Iterator[Path]:
        for current, directories, names in os.walk(self.root / top):
            here = Path(current)
            directories[:] = [
                d
                for d in directories
                if not d.startswith(".") and here / d != self.build_dir.parent
            ]
            for name in names:
                yield here / name

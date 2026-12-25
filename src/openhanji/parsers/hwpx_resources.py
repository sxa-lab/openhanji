"""Archive-local resource index; only requested payloads are materialized."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Iterable, Iterator, Mapping

from openhanji.diagnostics import ExtractionReport
from openhanji.exceptions import CorruptedFileError, NotSupportedError


class ResourceResolver:
    """Resolve explicit IDs before unique filename compatibility aliases."""

    def __init__(self, paths: Iterable[str]) -> None:
        self.aliases: dict[str, set[str]] = {}
        self.explicit: dict[str, set[str]] = {}
        for path in paths:
            stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            self.aliases.setdefault(stem, set()).add(path)
            match = re.search(r"(\d+)", stem)
            if match:
                digits = match.group(1).lstrip("0") or "0"
                self.aliases.setdefault(digits, set()).add(path)

    def add_explicit(self, reference: str, path: str | None) -> None:
        targets = self.explicit.setdefault(reference, set())
        if path is not None:
            targets.add(path)

    def resolve(self, reference: str, available: set[str]) -> str | None:
        targets = self.explicit.get(reference, self.aliases.get(reference, set()))
        if reference in self.explicit and not targets:
            return None
        if len(targets) > 1:
            raise CorruptedFileError(f"Ambiguous resource reference: {reference}")
        if not targets or not targets <= available:
            raise KeyError(reference)
        return next(iter(targets))


class ResourceIndex(Mapping[str, tuple[bytes, str]]):
    def __init__(
        self,
        archive: zipfile.ZipFile,
        names: list[str],
        manifest: Mapping[str, str],
        *,
        max_bytes: int,
        report: ExtractionReport,
        strict: bool,
    ) -> None:
        self._archive = archive
        self._max_bytes = max_bytes
        self._report = report
        self._strict = strict
        self._available = set(names)
        self._resolver = ResourceResolver(
            name
            for name in names
            if name.lower().startswith("bindata/") and not name.endswith("/")
        )
        for reference, path in manifest.items():
            self._resolver.add_explicit(reference, path)
        self._cache: dict[str, tuple[bytes, str]] = {}
        self._failed: set[str] = set()
        self._unresolved: set[str] = set()

    def __iter__(self) -> Iterator[str]:
        return iter(dict.fromkeys((*self._resolver.aliases, *self._resolver.explicit)))

    def __len__(self) -> int:
        return len(self._resolver.aliases.keys() | self._resolver.explicit.keys())

    def __contains__(self, key: object) -> bool:
        return key in self._resolver.aliases or key in self._resolver.explicit

    def __getitem__(self, key: str) -> tuple[bytes, str]:
        if key not in self or key in self._unresolved:
            raise KeyError(key)
        try:
            path = self._resolver.resolve(key, self._available)
        except CorruptedFileError:
            self._report.add(
                "ambiguous_image_resource", f"Ambiguous image reference: {key}"
            )
            if self._strict:
                raise
            self._unresolved.add(key)
            raise KeyError(key) from None
        except KeyError as exc:
            message = f"Could not read image resource: {key}"
            self._report.add("image_resource_unavailable", message)
            if self._strict:
                raise CorruptedFileError(message) from exc
            self._unresolved.add(key)
            raise
        if path is None:
            raise KeyError(key)
        if path in self._cache:
            return self._cache[path]
        if path in self._failed:
            raise KeyError(key)
        # A resource index never reopens a closed archive.
        if self._archive.fp is None:
            raise CorruptedFileError("HWPX resource archive is closed")
        try:
            with self._archive.open(path) as source:
                data = source.read(self._max_bytes + 1)
            if len(data) > self._max_bytes:
                raise NotSupportedError(f"{path}: HWPX part byte limit")
        except (KeyError, OSError, zipfile.BadZipFile, RuntimeError) as exc:
            message = f"Could not read image resource: {path}"
            self._report.add("image_resource_unavailable", message, source=path)
            if self._strict:
                raise CorruptedFileError(message) from exc
            self._failed.add(path)
            raise KeyError(key) from exc
        filename = path.rsplit("/", 1)[-1]
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        self._cache[path] = (data, ext)
        return self._cache[path]

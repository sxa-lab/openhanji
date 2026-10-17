"""Archive-local resource index; only requested payloads are materialized."""
from __future__ import annotations

import re
import zipfile
from collections.abc import Iterator, Mapping

from openhanji.diagnostics import ExtractionReport
from openhanji.exceptions import CorruptedFileError, NotSupportedError


class ResourceIndex(Mapping[str, tuple[bytes, str]]):
    def __init__(
        self, archive: zipfile.ZipFile, names: list[str],
        manifest: Mapping[str, str], *, max_bytes: int,
        report: ExtractionReport, strict: bool,
    ) -> None:
        self._archive = archive
        self._max_bytes = max_bytes
        self._report = report
        self._strict = strict
        self._paths: dict[str, str] = {}
        self._cache: dict[str, tuple[bytes, str]] = {}
        self._failed: set[str] = set()
        for name in names:
            if not name.lower().startswith("bindata/") or name.endswith("/"):
                continue
            stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            self._paths[stem] = name
            match = re.search(r"(\d+)", stem)
            if match:
                self._paths[str(int(match.group(1)))] = name
        # Explicit package IDs take precedence over filename compatibility aliases.
        self._paths.update(manifest)

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)

    def __contains__(self, key: object) -> bool:
        return key in self._paths

    def __getitem__(self, key: str) -> tuple[bytes, str]:
        path = self._paths[key]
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

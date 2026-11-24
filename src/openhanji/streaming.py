"""Context-managed, section-at-a-time extraction with deterministic cleanup."""

from __future__ import annotations

import pathlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from openhanji.diagnostics import ExtractionReport
from openhanji.document import Metadata, Section
from openhanji.exceptions import ExtractionCancelledError
from openhanji.inputs import Input, detect_format, input_path
from openhanji.options import ParseOptions, SectionProgress


class _SectionParser(Protocol):
    report: ExtractionReport
    metadata: Metadata

    def iter_sections(
        self, path: pathlib.Path, *, section_indices: frozenset[int] | None = None
    ) -> Iterator[Section]: ...


@dataclass(frozen=True)
class SectionEvent:
    section: Section
    progress: SectionProgress


class SectionStream(Iterator[SectionEvent]):
    """Own parser iteration without retaining previously emitted sections."""

    def __init__(
        self, parser: _SectionParser, path: pathlib.Path, options: ParseOptions
    ) -> None:
        self._parser = parser
        parser.metadata = Metadata()
        self._options = options
        selected = None if options.sections is None else frozenset(options.sections)
        self._iterator = parser.iter_sections(path, section_indices=selected)
        self._completed = 0
        self._closed = False
        self._exhausted = False
        self._initial_diagnostics = list(parser.report.diagnostics)

    @property
    def metadata(self) -> Metadata:
        """Metadata becomes available after the first section is requested."""
        return self._parser.metadata

    @property
    def report(self) -> ExtractionReport:
        report = self._parser.report
        for item in self._initial_diagnostics:
            if item not in report.diagnostics:
                report.diagnostics.append(item)
        return report

    def __iter__(self) -> SectionStream:
        return self

    def __next__(self) -> SectionEvent:
        if self._closed:
            raise StopIteration
        try:
            try:
                cancelled = bool(self._options.cancelled and self._options.cancelled())
            except StopIteration as exc:
                raise RuntimeError(
                    "Cancellation callback raised StopIteration"
                ) from exc
            if cancelled:
                self.report.cancelled = True
                self.close()
                raise StopIteration
            try:
                section = next(self._iterator)
            except ExtractionCancelledError:
                self.report.cancelled = True
                self.close()
                raise StopIteration from None
            except StopIteration:
                self._exhausted = True
                raise
            self._completed += 1
            progress = SectionProgress(
                section.index, section.source_path, self._completed
            )
            if self._options.progress:
                try:
                    self._options.progress(progress)
                except StopIteration as exc:
                    raise RuntimeError(
                        "Progress callback raised StopIteration"
                    ) from exc
            return SectionEvent(section, progress)
        except StopIteration:
            self.close()
            raise
        except BaseException:
            self.report.failed = True
            self.close()
            raise

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            if not self._exhausted and not self.report.failed:
                self.report.cancelled = True
            close = getattr(self._iterator, "close", None)
            if close is not None:
                close()


def _make_parser(path: pathlib.Path, options: ParseOptions) -> _SectionParser:
    from openhanji.parsers.hwp import HwpParser
    from openhanji.parsers.hwp_records import Limits
    from openhanji.parsers.hwpx import HwpxParser

    format_name = detect_format(path)

    def finish(parser: _SectionParser) -> _SectionParser:
        if path.suffix and path.suffix.lower() != f".{format_name}":
            parser.report.add(
                "extension_mismatch",
                f"File extension {path.suffix!r} differs from detected {format_name}",
                str(path),
                recovery="parsed using the detected format",
            )
        return parser

    if format_name == "hwp":
        hwp = HwpParser(
            strict=options.strict,
            with_images=options.with_images,
            heading_detection=options.heading_detection,
        )
        hwp.limits = Limits(
            stream_bytes=options.limits.part_bytes,
            document_bytes=options.limits.document_bytes,
            records=options.limits.records,
            depth=options.limits.depth,
            text_units=options.limits.text_units,
        )
        hwp.cancelled = options.cancelled
        hwp.max_diagnostics = options.limits.diagnostics
        hwp.max_parts = options.limits.parts
        hwp.max_xml_elements = options.limits.xml_elements
        return finish(hwp)
    hwpx = HwpxParser(
        strict=options.strict,
        with_images=options.with_images,
        heading_detection=options.heading_detection,
    )
    hwpx.cancelled = options.cancelled
    hwpx.max_part_bytes = options.limits.part_bytes
    hwpx.max_document_bytes = options.limits.document_bytes
    hwpx.max_diagnostics = options.limits.diagnostics
    hwpx.max_parts = options.limits.parts
    hwpx.max_xml_depth = options.limits.depth
    hwpx.max_xml_elements = options.limits.xml_elements
    hwpx.max_text_units = options.limits.text_units
    return finish(hwpx)


@contextmanager
def iter_sections(
    source: Input, *, options: ParseOptions | None = None
) -> Iterator[SectionStream]:
    """Yield events lazily; use ``with`` to release resources on early exit.

    At most one decoded section is retained by this iterator. Parser format
    indexes and requested image resources may also occupy memory. Non-path input
    is bounded and spooled before parsing. Cancellation is checked between
    sections and at parser checkpoints within sections. A cancelled section is
    discarded; previously yielded sections remain available. Individual I/O and
    native-library operations are not preempted.
    """
    selected_options = options or ParseOptions()
    with input_path(source, selected_options.limits.input_bytes) as path:
        stream = SectionStream(
            _make_parser(path, selected_options), path, selected_options
        )
        try:
            yield stream
        finally:
            stream.close()

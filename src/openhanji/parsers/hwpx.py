"""Parses HWPX files (ZIP + OWPML XML) into a Document."""

from __future__ import annotations

import json
import logging
import pathlib
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from typing import cast

from openhanji.document import (
    Cell,
    Chart,
    Document,
    Drawing,
    ImageRef,
    Metadata,
    Paragraph,
    ParagraphStyle,
    Row,
    Run,
    Section,
    Table,
    _metadata_only,
)
from openhanji.exceptions import (
    CorruptedFileError,
    ExtractionCancelledError,
    NotSupportedError,
    OpenHanjiError,
    ProtectedDocumentError,
    UnknownRecordError,
)
from openhanji.inputs import HWPX_SECTION
from openhanji.parsers.base import BaseParser, HeadingDetection
from openhanji.parsers.comments import index_hwpx_comments, resolve_threads
from openhanji.parsers.hwp_charts import read_chart
from openhanji.parsers.hwpx_charts import (
    ChartData,
    extract_chart,
    validate_chart_cache,
    workbook_sources,
)
from openhanji.parsers.hwpx_numbering import (
    NumberingIndex,
    NumberingState,
    numbering_child_owned,
    numbering_scope,
    paragraph_heading,
)
from openhanji.parsers.hwpx_resources import ResourceIndex
from openhanji.parsers.hwpx_revision_metadata import RevisionMetadata, revision_key
from openhanji.parsers.hwpx_support import (
    _BULLET_NUM_FORMATS,
    _EQUATION_TAGS,
    _HEADING_STYLES,
    _INLINE_OBJECT_TAGS,
    _NOTE_TAGS,
    _SKIP_TAGS,
    _SPACE_TAGS,
    BoundedXmlBuilder,
    CharShape,
    HeaderIndex,
    ParaShape,
    _empty_text_run,
    _extract_hyperlink_url,
    _resolve_part,
    _strip_ns,
    _t_text,
    character_revision_snapshot,
    control_properties,
    geometry_properties,
    local_properties,
    paragraph_revision_snapshot,
    select_chart_alternatives,
)
from openhanji.parsers.numbering import format_auto_number
from openhanji.revisions import RevisionLimitError, split_revision_scope

__all__ = ["HwpxParser", "CharShape", "HeaderIndex", "ParaShape"]

logger = logging.getLogger(__name__)

_TEXT_REVISION_TAGS = frozenset(
    {
        "insertBegin",
        "insertEnd",
        "deleteBegin",
        "deleteEnd",
    }
)

_REVISION_TAGS = _TEXT_REVISION_TAGS | {
    "trackChange",
    "trackChangeBegin",
    "trackChangeEnd",
}

_DRAWING_TAGS = frozenset(
    {
        "container",
        "gso",
        "drawText",
        "rect",
        "ellipse",
        "arc",
        "line",
        "polygon",
        "curve",
        "connectLine",
        "textart",
    }
)


_REVISION_BOUNDARY_TAGS = (
    _DRAWING_TAGS
    | _INLINE_OBJECT_TAGS
    | _NOTE_TAGS
    | _EQUATION_TAGS
    | _SPACE_TAGS
    | {
        "p",
        "subList",
        "header",
        "footer",
        "autoNum",
        "lineBreak",
        "ole",
        "chart",
        "video",
    }
)


class _CancellationCallbackFailure(Exception):
    """Keep application callback failures out of format-recovery handlers."""

    def __init__(self, error: Exception) -> None:
        self.error = error


class HwpxParser(BaseParser):
    max_part_bytes = 64 * 1024 * 1024
    max_document_bytes = 256 * 1024 * 1024
    max_parts = 10_000
    max_xml_depth = 128
    max_xml_elements = 1_000_000
    max_text_units = 1_000_000

    def __init__(
        self,
        strict: bool = False,
        with_images: bool = False,
        heading_detection: HeadingDetection = "structural",
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(strict, with_images, heading_detection)
        self.cancelled = cancelled
        self._work_since_checkpoint = 0
        self._revision_chunks: dict[
            int, list[tuple[str, dict[str, object] | None]]
        ] = {}
        self._paragraph_end_runs: dict[int, Run] = {}
        self._formatting_revisions: dict[int, dict[str, object]] = {}
        self._chart_data: dict[int, ChartData] = {}
        self._source_locations: dict[int, str] = {}
        self._source_part: str | None = None
        self._metadata_expansion_bytes = 0
        self._indexed_part_names: list[str] | None = None
        self._exact_part_names: set[str] = set()
        self._part_aliases: dict[str, str | None] = {}

    def _check_cancelled(self) -> None:
        if self.cancelled is None:
            return
        try:
            cancelled = self.cancelled()
        except Exception as exc:
            raise _CancellationCallbackFailure(exc) from exc
        if cancelled:
            raise ExtractionCancelledError("HWPX extraction cancelled")

    def _checkpoint(self) -> None:
        if self.cancelled is not None:
            self._work_since_checkpoint += 1
            if self._work_since_checkpoint >= 128:
                self._work_since_checkpoint = 0
                self._check_cancelled()

    def _reserve_metadata(self, size: int, message: str) -> None:
        self._metadata_expansion_bytes += size
        if self._metadata_expansion_bytes > self.max_document_bytes:
            raise NotSupportedError(message)

    def _validate_archive(self, zf: zipfile.ZipFile) -> None:
        infos = zf.infolist()
        if len(infos) > self.max_parts:
            raise NotSupportedError("HWPX archive part count limit")
        if len({info.filename for info in infos}) != len(infos):
            raise CorruptedFileError("HWPX archive has duplicate part names")
        if sum(info.file_size for info in infos) > self.max_document_bytes:
            raise NotSupportedError("HWPX expanded document byte limit")
        for info in infos:
            if info.file_size > self.max_part_bytes:
                raise NotSupportedError(f"{info.filename}: HWPX part byte limit")
            if info.flag_bits & 1:
                raise ProtectedDocumentError("Encrypted HWPX ZIP parts are unsupported")

        if "META-INF/manifest.xml" in zf.namelist():
            manifest = self._read_xml(zf, "META-INF/manifest.xml")
            if any(
                _strip_ns(element.tag) == "encryption-data"
                for element in manifest.iter()
            ):
                raise ProtectedDocumentError(
                    "Encrypted HWPX package parts are unsupported"
                )

    def _read_xml(self, zf: zipfile.ZipFile, name: str) -> ET.Element:
        parser = ET.XMLParser(
            target=BoundedXmlBuilder(
                self.max_xml_depth,
                self.max_xml_elements,
                self._check_cancelled if self.cancelled is not None else None,
            )
        )
        total = 0
        with zf.open(name) as source:
            while True:
                self._check_cancelled()
                chunk = source.read(min(64 * 1024, self.max_part_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_part_bytes:
                    raise NotSupportedError(f"{name}: HWPX part byte limit")
                parser.feed(chunk)
        return parser.close()

    def _unsupported(
        self,
        context: str,
        *,
        feature: str | None = None,
        source: str | None = None,
        xml_path: str | None = None,
    ) -> None:
        self.report.add(
            "unsupported_content",
            context,
            source=source,
            feature=feature,
            source_location={"source_path": source, "xml_path": xml_path}
            if source is not None and xml_path is not None
            else None,
        )
        if self.strict:
            raise UnknownRecordError(context)
        logger.warning("%s", context)

    def _index_charts(
        self,
        root: ET.Element,
        zf: zipfile.ZipFile,
        names: list[str],
        manifest: Mapping[str, str],
    ) -> None:
        cache: dict[str, tuple[ChartData | None, int]] = {}
        elements = list(root.iter())
        expanded_count = len(elements)
        name_set = set(names)
        for elem in elements:
            self._checkpoint()
            tag = _strip_ns(elem.tag)
            if tag not in {"chart", "ole"}:
                continue
            try:
                if tag == "ole":
                    path = manifest.get(elem.get("binaryItemIDRef", ""))
                    if path not in name_set:
                        continue
                else:
                    path = self._match_name(elem.get("chartIDRef", ""), names)
            except CorruptedFileError:
                if self.strict:
                    raise
                self.report.add(
                    "ambiguous_chart_part", "Ambiguous chart part reference"
                )
                continue
            if path is None:
                continue
            if path not in cache:
                try:
                    if tag == "ole":
                        chunks = []
                        size = 0
                        with zf.open(path) as stream:
                            while True:
                                self._checkpoint()
                                chunk = stream.read(
                                    min(65536, self.max_part_bytes - size + 1)
                                )
                                if not chunk:
                                    break
                                size += len(chunk)
                                if size > self.max_part_bytes:
                                    raise NotSupportedError("HWPX OLE part byte limit")
                                chunks.append(chunk)
                        decoded = read_chart(
                            b"".join(chunks),
                            max_part_bytes=self.max_part_bytes,
                            max_document_bytes=self.max_document_bytes
                            - self._metadata_expansion_bytes,
                            max_parts=self.max_parts,
                            max_depth=self.max_xml_depth,
                            max_elements=self.max_xml_elements - expanded_count,
                            checkpoint=self._checkpoint,
                        )
                        self._check_cancelled()
                        if decoded is None:
                            cache[path] = (None, 0)
                            continue
                        data, decoded_bytes, _ = decoded
                        self._reserve_metadata(
                            decoded_bytes, "Chart metadata expansion byte limit"
                        )
                        data["source_part"] = path + "/" + data["source_part"]
                        chart_root = ET.Element("chartSpace")
                    else:
                        chart_root = self._read_xml(zf, path)
                        data = extract_chart(chart_root, checkpoint=self._checkpoint)
                        data["source_part"] = path
                        data["workbooks"] = workbook_sources(
                            chart_root,
                            path,
                            name_set,
                            lambda part: self._read_xml(zf, part),
                            checkpoint=self._checkpoint,
                        )
                    for workbook in data["workbooks"]:
                        if workbook["status"] == "malformed":
                            if self.strict:
                                raise CorruptedFileError(
                                    "Malformed chart relationship part"
                                )
                            self.report.add(
                                "malformed_chart_relationship",
                                "Malformed chart relationship part",
                                source=path,
                            )
                        elif workbook["status"] not in {"resolved", "external"}:
                            self._unsupported(
                                "Unresolved chart workbook relationship",
                                feature="chart",
                                source=path,
                            )
                    validate_chart_cache(data, self.max_text_units, self._checkpoint)
                    cost = len(json.dumps(data, ensure_ascii=False).encode("utf-8"))
                    cache[path] = (data, cost)
                except (ET.ParseError, CorruptedFileError) as exc:
                    if self.strict:
                        raise CorruptedFileError(
                            f"Malformed chart part: {path}"
                        ) from exc
                    self.report.add(
                        "malformed_chart", f"Malformed chart part: {path}", source=path
                    )
                    logger.warning("Malformed chart part %s; data unavailable", path)
                    cache[path] = (None, 0)
            chart_data, cost = cache[path]
            original_attributes = dict(elem.attrib)
            if chart_data is not None:
                geometry, issues = geometry_properties(
                    elem, self._checkpoint, self._reserve_metadata
                )
                for issue in issues:
                    self._unsupported(
                        f"Unsupported HWPX chart geometry: {issue}",
                        feature="geometry",
                        source=path,
                    )
                source_object: dict[str, object] = {
                    "attributes": original_attributes,
                    "properties": local_properties(
                        elem,
                        _DRAWING_TAGS
                        | {
                            "p",
                            "subList",
                            "caption",
                            "tbl",
                            "pic",
                            "header",
                            "footer",
                            "chart",
                        },
                        self._checkpoint,
                    ),
                }
                if geometry:
                    source_object["geometry"] = geometry
                self._chart_data[id(elem)] = {
                    **chart_data,
                    "source_object": source_object,
                }
                cost += len(
                    json.dumps(source_object, ensure_ascii=False).encode("utf-8")
                )
            self._reserve_metadata(cost, "Chart metadata expansion byte limit")
            if chart_data is not None and not chart_data["supported"]:
                self._unsupported(
                    "Incomplete or unsupported chart cache",
                    feature="chart",
                    source=path,
                )

    def _parse_chart(
        self,
        element: ET.Element,
        index: int,
        bindata: Mapping[str, tuple[bytes, str]] | None,
        header_index: HeaderIndex | None,
    ) -> Chart:
        data = self._chart_data[id(element)]
        captions = self._caption_blocks(element, bindata, header_index)
        return Chart(
            data=json.loads(json.dumps(data, ensure_ascii=False)),
            index=index,
            source_ref=self._source_locations.get(id(element)),
            caption=Cell(blocks=captions).text.strip()
            or element.get("caption")
            or element.get("title"),
            caption_blocks=captions,
            geometry=deepcopy(
                cast(dict[str, object], data["source_object"].get("geometry", {}))
            ),
        )

    def _revision_text_elements(
        self, paragraph: ET.Element
    ) -> Iterator[ET.Element | None]:
        in_control = _strip_ns(paragraph.tag) == "ctrl"
        for child in paragraph:
            self._checkpoint()
            tag = _strip_ns(child.tag)
            if tag in _REVISION_TAGS:
                yield child
            elif tag in _SKIP_TAGS:
                continue
            elif in_control:
                yield None
            elif tag == "t":
                yield child
            elif tag in {"tbl", "pic"} or id(child) in self._chart_data:
                yield child
            elif tag in _REVISION_BOUNDARY_TAGS:
                yield None
            else:
                yield from self._revision_text_elements(child)

    def _resolve_memo_replies(
        self,
        comments: list[dict[str, object]],
        memo_annotations: list[dict[str, object]],
    ) -> None:
        relationships = [
            relation
            for annotation in memo_annotations
            for relation in cast(
                list[dict[str, object]], annotation.get("relationships", [])
            )
        ]
        resolve_threads(
            comments,
            relationships,
            self._checkpoint,
            self.max_xml_depth,
            complete=all(
                a.get("relationship_status") == "decoded" for a in memo_annotations
            ),
        )

    def _check_content(
        self,
        root: ET.Element,
        source: str,
        revision_paragraphs: set[int],
        paragraph_next: dict[int, str],
        header_index: HeaderIndex,
        memo_annotations: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        """Retain source annotations and diagnose unsupported content semantics."""
        annotations: list[dict[str, object]] = []
        snapshots: dict[int, dict[str, object]] = {}
        character_changes: dict[int, set[tuple[object, ...]] | None] = {}
        paragraph_changes: dict[int, int] = {}
        paragraph_shapes: dict[int, int | None] = {}
        merged_paragraphs: set[str] = set()
        if revision_paragraphs:
            for paragraph in root.iter():
                self._checkpoint()
                if _strip_ns(paragraph.tag) == "p" and paragraph.get("merged") in {
                    "1",
                    "true",
                }:
                    merged_paragraphs.add(self._source_locations[id(paragraph)])
        comment_links = index_hwpx_comments(
            root,
            source,
            self._source_locations,
            self._checkpoint,
            _DRAWING_TAGS
            | {"subList", "tc", "header", "footer", "footNote", "endNote", "caption"},
        )
        comments = list(comment_links.values())
        self._resolve_memo_replies(comments, memo_annotations)
        for comment in comments:
            status = comment["thread_status"]
            if status not in {"root", "resolved"}:
                self._unsupported(
                    "No matching parent in the same comment region"
                    if status == "missing"
                    else f"Unresolved memo relationship ({status})",
                    feature="comment",
                    source=str(comment.get("relationship_source", source)),
                    xml_path=str(
                        comment.get("relationship_ref", comment["source_ref"])
                    ),
                )
        comment_tags = {"memo", "comment"}
        object_tags = {"ole", "chart", "video"}
        supported_markers = {
            key
            for key, link in comment_links.items()
            if link.get("anchor_status") == "resolved"
            and link.get("body_status") == "resolved"
        }

        object_annotations: dict[int, list[dict[str, object]]] = {}
        for elem in root.iter():
            self._checkpoint()
            if id(elem) in revision_paragraphs:
                elements = list(self._revision_text_elements(elem))
                if any(
                    _strip_ns(child.tag) in _TEXT_REVISION_TAGS
                    for text in elements
                    if text is not None
                    for child in text
                ):
                    end_ranges: list[dict[str, str]] = []
                    object_ranges: dict[int, list[dict[str, str]]] = {}
                    try:
                        header_index.revision_metadata.validate_text_references(
                            elements, self._checkpoint
                        )
                        chunks = split_revision_scope(
                            elements,
                            max_depth=self.max_xml_depth,
                            checkpoint=self._checkpoint,
                            paragraph_end_ranges=end_ranges,
                            allow_repeated_ends=True,
                            object_ranges=object_ranges,
                            allow_overlapping_kinds=True,
                        )
                    except RevisionLimitError:
                        raise
                    except NotSupportedError:
                        pass
                    else:
                        self._revision_chunks.update(chunks)
                        for object_id, ranges in object_ranges.items():
                            object_item: dict[str, object] = {
                                "type": "revision",
                                "element_type": "object_range",
                                "source": source,
                                "source_ref": self._source_locations[object_id],
                                "ranges": ranges,
                            }
                            self._reserve_metadata(
                                len(json.dumps(object_item).encode("utf-8")),
                                "Revision object metadata byte limit",
                            )
                            object_annotations.setdefault(id(elem), []).append(
                                object_item
                            )
                        next_merged = paragraph_next.get(
                            id(elem)
                        ) in merged_paragraphs and any(
                            _strip_ns(child.tag) == "deleteBegin"
                            for text in elements
                            if text is not None
                            for child in text
                        )
                        if end_ranges or next_merged:
                            boundary = Run(
                                text="",
                                semantic={
                                    "type": "paragraph_end",
                                    "next_source_ref": paragraph_next.get(id(elem)),
                                    "merged": elem.get("merged"),
                                    **({"next_merged": True} if next_merged else {}),
                                },
                                revision={"ranges": end_ranges} if end_ranges else None,
                            )
                            self._reserve_metadata(
                                len(json.dumps(boundary.to_dict()).encode("utf-8")),
                                "Revision paragraph-end metadata byte limit",
                            )
                            self._paragraph_end_runs[id(elem)] = boundary
                        supported_markers.update(
                            id(child)
                            for text in elements
                            if text is not None
                            for child in text
                            if _strip_ns(child.tag) in _TEXT_REVISION_TAGS
                        )
            snapshot = None
            key = revision_key(elem.get("charTcId"))
            if _strip_ns(elem.tag) == "run" and key not in {None, 0}:
                assert key is not None
                current = header_index.char_shapes.get(
                    str(revision_key(elem.get("charPrIDRef")))
                )
                snapshot = character_revision_snapshot(
                    elem, header_index, supported_markers
                )
                properties = (
                    (
                        current.bold,
                        current.italic,
                        current.underline,
                        current.font_size,
                        current.color,
                        current.font_face,
                        current.font_face_latin,
                    )
                    if current is not None and snapshot is not None
                    else None
                )
                group = character_changes.setdefault(key, set())
                if properties is None:
                    character_changes[key] = None
                elif group is not None and not _empty_text_run(elem):
                    group.add(properties)
                    if len(group) > 1:
                        character_changes[key] = None
            key = revision_key(elem.get("paraTcId"))
            if _strip_ns(elem.tag) == "p" and key not in {None, 0}:
                assert key is not None
                paragraph_changes[key] = paragraph_changes.get(key, 0) + 1
                snapshot = paragraph_revision_snapshot(elem, header_index)
                current_shape = (
                    revision_key(elem.get("paraPrIDRef"))
                    if snapshot is not None
                    and set(cast(dict[str, object], snapshot["original"])) == {"align"}
                    else None
                )
                if key not in paragraph_shapes:
                    paragraph_shapes[key] = current_shape
                elif paragraph_shapes[key] != current_shape:
                    paragraph_shapes[key] = None
            if snapshot is not None:
                self._reserve_metadata(
                    len(json.dumps(snapshot).encode("utf-8")),
                    "HWPX revision formatting byte limit",
                )
                snapshots[id(elem)] = snapshot

        def visit(elem: ET.Element, location: str) -> None:
            self._checkpoint()
            location = self._source_locations.get(id(elem), location)
            tag = _strip_ns(elem.tag)
            memo_field = tag == "fieldBegin" and elem.get("type") == "MEMO"
            formatting_id = None
            if tag == "p":
                formatting_id = elem.get("paraTcId")
            elif tag == "run":
                formatting_id = elem.get("charTcId", elem.get("paraTcId"))
            formatting = formatting_id is not None and revision_key(formatting_id) != 0
            if id(elem) in object_annotations:
                annotations.extend(object_annotations.pop(id(elem)))
            if (
                formatting
                or memo_field
                or tag in _REVISION_TAGS | comment_tags
                or (tag in object_tags and id(elem) not in self._chart_data)
            ):
                kind = (
                    "revision"
                    if formatting or tag in _REVISION_TAGS
                    else "comment"
                    if memo_field or tag in comment_tags
                    else "unsupported_object"
                )
                source_element = (
                    ET.Element(elem.tag, elem.attrib) if formatting else deepcopy(elem)
                )
                source_element.tail = None
                annotations.append(
                    {
                        "type": kind,
                        "element_type": tag,
                        "attributes": dict(elem.attrib),
                        "xml": ET.canonicalize(
                            ET.tostring(source_element, encoding="unicode")
                        ),
                        "source": source,
                        "source_ref": location,
                    }
                )
                if memo_field:
                    annotations[-1].update(comment_links[id(elem)])
                self._reserve_metadata(
                    len(json.dumps(annotations[-1]).encode("utf-8")),
                    "HWPX annotation metadata byte limit",
                )
                metadata = header_index.revision_metadata
                reference = formatting_id if formatting else elem.get("TcId")
                metadata_valid = True
                if formatting or (tag in _TEXT_REVISION_TAGS and metadata.has_changes):
                    expected = None
                    if tag in _TEXT_REVISION_TAGS:
                        expected = "Insert" if tag.startswith("insert") else "Delete"
                    metadata_valid = metadata.link_change(
                        annotations[-1], reference, expected
                    )
                snapshot = snapshots.pop(id(elem), None)
                if snapshot is not None and metadata_valid:
                    key = revision_key(formatting_id)
                    assert key is not None
                    if tag == "run":
                        if character_changes[key] is not None:
                            self._formatting_revisions[id(elem)] = snapshot
                            supported_markers.add(id(elem))
                    elif (
                        paragraph_changes[key] == 1 or paragraph_shapes[key] is not None
                    ):
                        annotations[-1]["formatting_revision"] = snapshot
                        supported_markers.add(id(elem))
                if not metadata_valid or id(elem) not in supported_markers:
                    description = (
                        f"character-formatting history {reference!r} is unresolved; "
                        "current formatting is retained"
                        if formatting and metadata_valid and tag == "run"
                        else f"{tag} semantics are unsupported"
                    )
                    self._unsupported(
                        f"{source}: {description}; source XML and "
                        "available text or preview content are retained",
                        feature=kind,
                        source=source,
                        xml_path=location,
                    )
            for index, child in enumerate(elem):
                visit(child, f"{location}/{_strip_ns(child.tag)}[{index}]")

        visit(root, f"/{_strip_ns(root.tag)}")
        return annotations

    def parse(self, path: pathlib.Path) -> Document:
        sections = list(self.iter_sections(path))
        return Document(metadata=self.metadata, sections=sections, report=self.report)

    def iter_sections(
        self,
        path: pathlib.Path,
        *,
        section_indices: frozenset[int] | None = None,
    ) -> Iterator[Section]:
        self._start_report(path, "hwpx")
        self._chart_data.clear()
        self._formatting_revisions.clear()
        self._source_locations.clear()
        self._source_part = None
        self._metadata_expansion_bytes = 0
        self._indexed_part_names = None
        self._exact_part_names.clear()
        self._part_aliases.clear()
        self._revision_chunks.clear()
        self._paragraph_end_runs.clear()
        self._work_since_checkpoint = 0
        try:
            self._check_cancelled()
            with zipfile.ZipFile(path, "r") as zf:
                self._validate_archive(zf)
                names = zf.namelist()
                self.metadata = self._parse_metadata(zf, names)
                image_seq = 0
                for section in self._iter_body(zf, names, section_indices):
                    for image in Document(sections=[section]).iter_images():
                        image.image_seq = image_seq
                        image_seq += 1
                    yield section
        except _CancellationCallbackFailure as exc:
            raise exc.error from None
        except zipfile.BadZipFile as exc:
            raise CorruptedFileError(f"Not a valid HWPX file: {path}") from exc
        except OpenHanjiError:
            raise
        except Exception as exc:
            raise CorruptedFileError(f"Failed to parse {path}: {exc}") from exc
        finally:
            self._formatting_revisions.clear()
            self._chart_data.clear()
            self._source_locations.clear()
            self._source_part = None
            self._metadata_expansion_bytes = 0
            self._indexed_part_names = None
            self._exact_part_names.clear()
            self._part_aliases.clear()
            self._revision_chunks.clear()
            self._paragraph_end_runs.clear()

    def _parse_metadata(self, zf: zipfile.ZipFile, names: list[str]) -> Metadata:
        meta = Metadata()

        # Header metadata takes precedence; OPF fields below fill missing values.
        header = next((n for n in names if n.endswith("header.xml")), None)
        if header:
            try:
                header_xml = self._read_xml(zf, header)
                for elem in header_xml.iter():
                    self._checkpoint()
                    tag = _strip_ns(elem.tag)
                    text = (elem.text or "").strip()
                    if not text:
                        continue
                    if tag == "title":
                        meta.title = text
                    elif tag in ("creator", "author"):
                        meta.author = text
                    elif tag == "subject":
                        meta.subject = text
            except ET.ParseError as exc:
                self.report.add(
                    "malformed_metadata", "Could not parse header.xml", source=header
                )
                if self.strict:
                    raise CorruptedFileError("Could not parse header.xml") from exc
                logger.warning("Could not parse header.xml: %s", exc)

        hpf = next((n for n in names if n.endswith("content.hpf")), None)
        if hpf:
            try:
                hpf_xml = self._read_xml(zf, hpf)
                for elem in hpf_xml.iter():
                    self._checkpoint()
                    tag = _strip_ns(elem.tag)
                    text = (elem.text or "").strip()
                    name_attr = elem.get("name", "")
                    if tag == "title" and text and meta.title is None:
                        meta.title = text
                    elif tag == "meta":
                        if name_attr == "creator" and text and meta.author is None:
                            meta.author = text
                        elif name_attr == "subject" and text and meta.subject is None:
                            meta.subject = text
                        elif name_attr == "CreatedDate" and text:
                            try:
                                meta.created_at = datetime.fromisoformat(
                                    text.replace("Z", "+00:00")
                                )
                            except ValueError:
                                pass
                        elif name_attr == "ModifiedDate" and text:
                            try:
                                meta.modified_at = datetime.fromisoformat(
                                    text.replace("Z", "+00:00")
                                )
                            except ValueError:
                                pass
                        elif name_attr == "keyword" and text:
                            meta.keywords = [
                                k.strip()
                                for k in re.split(r"[,\r\n]+", text)
                                if k.strip()
                            ]
                        elif name_attr.lower() == "pagecount" and text:
                            try:
                                meta.page_count = int(text)
                            except ValueError:
                                pass
            except ET.ParseError as exc:
                self.report.add(
                    "malformed_metadata", "Could not parse content.hpf", source=hpf
                )
                if self.strict:
                    raise CorruptedFileError("Could not parse content.hpf") from exc
                logger.warning("Could not parse content.hpf: %s", exc)

        return meta

    def _iter_body(
        self,
        zf: zipfile.ZipFile,
        names: list[str],
        section_indices: frozenset[int] | None = None,
    ) -> Iterator[Section]:
        package = self._parse_package(zf, names)
        bindata = self._index_bindata(
            zf, names, cast(Mapping[str, str], package["manifest"])
        )
        header_index = self._index_header(zf, names)

        section_files = self._section_files(names, package)
        if not section_files:
            raise CorruptedFileError("Missing required HWPX section parts")

        self._validate_sections(section_indices, len(section_files))
        numbering_state = NumberingState(
            header_index.numbering_source, self._checkpoint, self.max_text_units
        )

        def reserve_annotation(
            annotation: dict[str, object], feature: str = "numbering"
        ) -> None:
            self._checkpoint()
            self._reserve_metadata(
                len(json.dumps(annotation).encode("utf-8")),
                f"HWPX {feature} metadata byte limit",
            )

        body_index = 0
        context_annotations: list[dict[str, object]] | None = None
        memo_annotations: list[dict[str, object]] = []
        document_comments: list[dict[str, object]] = []
        for sec_idx, section_path in enumerate(section_files):
            if section_indices is not None and sec_idx not in section_indices:
                continue
            include_formatting = context_annotations is None
            if context_annotations is None:
                context_annotations = self._extended_memo_annotations(zf, names)
                memo_annotations = context_annotations.copy()
                for annotation in header_index.revision_metadata.annotations:
                    self._checkpoint()
                    context_annotations.append(deepcopy(annotation))
                    if annotation.get("author_status") in {
                        "missing",
                        "invalid",
                        "ambiguous",
                    }:
                        self._unsupported(
                            "HWPX revision author reference is unresolved",
                            feature="revision_metadata",
                            source=str(annotation["source"]),
                            xml_path=str(annotation["source_ref"]),
                        )
                    if annotation.get("formatting_status") in {
                        "missing",
                        "invalid",
                        "ambiguous",
                    }:
                        self._unsupported(
                            "HWPX revision formatting reference is unresolved",
                            feature="revision_metadata",
                            source=str(annotation["source"]),
                            xml_path=str(annotation["source_ref"]),
                        )
            blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
            headers: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
            footers: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
            try:
                section_xml = self._read_xml(zf, section_path)
                self._chart_data.clear()
                self._source_locations.clear()
                self._source_part = section_path
                numbering_paragraphs: list[tuple[ET.Element, bool]] = []
                numbering_outlines: list[str | None] = []
                numbering_owners: dict[int, str | None] = {}
                revision_paragraphs: set[int] = set()
                paragraph_next: dict[int, str] = {}

                def mark_source(
                    element: ET.Element,
                    location: str,
                    paragraph: int | None = None,
                    numbering_owned: bool = True,
                    numbering_owner: str | None = "body",
                ) -> None:
                    self._checkpoint()
                    self._source_locations[id(element)] = location
                    tag = _strip_ns(element.tag)
                    numbering_owned, numbering_owner = numbering_scope(
                        tag, numbering_owned, numbering_owner, location
                    )
                    if tag == "p":
                        paragraph = id(element)
                        numbering_paragraphs.append((element, numbering_owned))
                        numbering_owners[id(element)] = (
                            numbering_owner if numbering_owned else None
                        )
                    elif tag == "secPr":
                        numbering_outlines.append(element.get("outlineShapeIDRef"))
                    elif tag in _REVISION_TAGS and paragraph is not None:
                        revision_paragraphs.add(paragraph)
                    for child_index, child in enumerate(element):
                        mark_source(
                            child,
                            f"{location}/{_strip_ns(child.tag)}[{child_index}]",
                            paragraph,
                            numbering_child_owned(
                                tag, _strip_ns(child.tag), numbering_owned
                            ),
                            numbering_owner,
                        )
                        if (
                            id(child) in revision_paragraphs
                            and child_index + 1 < len(element)
                            and _strip_ns(element[child_index + 1].tag) == "p"
                        ):
                            paragraph_next[id(child)] = (
                                f"{location}/p[{child_index + 1}]"
                            )

                mark_source(section_xml, f"/{_strip_ns(section_xml.tag)}")
                alternatives, inactive = select_chart_alternatives(
                    section_xml, self._source_locations, section_path, self._checkpoint
                )
                for alternative in alternatives:
                    reserve_annotation(alternative, "compatibility alternative")
                numbering_paragraphs = [
                    (element, owned)
                    for element, owned in numbering_paragraphs
                    if id(element) not in inactive
                ]
                revision_paragraphs.difference_update(inactive)
                numbering_annotations = numbering_state.section(
                    section_xml,
                    section_path,
                    self._source_locations,
                    self._checkpoint,
                    reserve=reserve_annotation,
                    paragraphs=numbering_paragraphs,
                    outline_ids=numbering_outlines,
                    has_revisions=bool(revision_paragraphs),
                    paragraph_owners=numbering_owners,
                    context_complete=(
                        section_indices is None
                        or all(
                            previous in section_indices for previous in range(sec_idx)
                        )
                    ),
                )
                self._index_charts(
                    section_xml,
                    zf,
                    names,
                    cast(Mapping[str, str], package["manifest"]),
                )
                self._revision_chunks.clear()
                self._paragraph_end_runs.clear()
                self._formatting_revisions.clear()
                annotations = self._check_content(
                    section_xml,
                    section_path,
                    revision_paragraphs,
                    paragraph_next,
                    header_index,
                    memo_annotations,
                )
                document_comments.extend(a for a in annotations if "comment_id" in a)
                annotations = (
                    context_annotations
                    + alternatives
                    + annotations
                    + numbering_annotations
                )
                if include_formatting:
                    annotations.extend(header_index.formatting_definitions)
                context_annotations = []
                body_index = self._walk(
                    section_xml,
                    blocks,
                    body_index,
                    bindata,
                    header_index,
                    headers,
                    footers,
                )
            except ET.ParseError as exc:
                raise CorruptedFileError(f"Parse error in {section_path}") from exc
            self._revision_chunks.clear()
            self._paragraph_end_runs.clear()
            self._chart_data.clear()
            self._formatting_revisions.clear()
            self._source_locations.clear()
            yield Section(
                blocks=blocks,
                headers=headers,
                footers=footers,
                index=sec_idx,
                source_path=section_path,
                annotations=annotations,
            )

        previously_resolved = [
            comment for comment in document_comments
            if comment["thread_status"] in {"root", "resolved"}
        ]
        self._resolve_memo_replies(document_comments, memo_annotations)
        for comment in previously_resolved:
            if comment["thread_status"] not in {"root", "resolved"}:
                self._unsupported(
                    "Unresolved document comment identity or reply relationship",
                    feature="comment",
                    source=str(comment["source"]),
                    xml_path=str(comment["source_ref"]),
                )
        all_sections = section_indices is None or all(
            index in section_indices for index in range(len(section_files))
        )
        if not all_sections or not memo_annotations:
            return
        comment_ids = {
            revision_key(cast(str | None, comment.get("comment_id")))
            for comment in document_comments
        }
        for annotation in memo_annotations:
            for relation in cast(
                list[dict[str, object]], annotation.get("relationships", [])
            ):
                self._checkpoint()
                child = revision_key(cast(str | None, relation.get("id")))
                if child is not None and child in comment_ids:
                    continue
                parent = revision_key(cast(str | None, relation.get("parent_id")))
                reason = "Unresolved extended memo relationship"
                if child is not None and parent is not None:
                    reason = (
                        "No matching memo for extended memo relationship"
                        if parent in comment_ids
                        else "Extended memo relationship lacks both memo and parent"
                    )
                self._unsupported(
                    reason,
                    feature="comment",
                    source=str(annotation["source"]),
                    xml_path=str(relation["source_ref"]),
                )

    def _extended_memo_annotations(
        self, zf: zipfile.ZipFile, names: list[str]
    ) -> list[dict[str, object]]:
        annotations: list[dict[str, object]] = []
        for name in names:
            if name.rsplit("/", 1)[-1] != "memoExtended.xml":
                continue
            self._check_cancelled()
            try:
                root = self._read_xml(zf, name)
            except ET.ParseError as exc:
                self.report.add(
                    "malformed_comment", "Could not parse extended memos", source=name
                )
                annotations.append(
                    {
                        "type": "comment",
                        "element_type": "unparsed_memos",
                        "source": name,
                        "source_ref": "/",
                        "relationship_status": "malformed",
                    }
                )
                if self.strict:
                    raise CorruptedFileError(f"Could not parse {name}") from exc
                continue
            if (
                _strip_ns(root.tag) == "memosEx"
                and not len(root)
                and not (root.text or "").strip()
            ):
                continue
            location = f"/{_strip_ns(root.tag)}"
            supported = (
                _strip_ns(root.tag) == "memosEx"
                and not (root.text or "").strip()
                and all(
                    _strip_ns(child.tag) == "memo"
                    and not len(child)
                    and not (child.text or "").strip()
                    and not (child.tail or "").strip()
                    for child in root
                )
            )
            annotations.append(
                {
                    "type": "comment",
                    "element_type": _strip_ns(root.tag),
                    "attributes": dict(root.attrib),
                    "xml": ET.canonicalize(ET.tostring(root, encoding="unicode")),
                    "source": name,
                    "source_ref": location,
                    "relationship_status": "decoded" if supported else "unsupported",
                    "relationships": [
                        {
                            "id": child.get("id"),
                            "parent_id": child.get("parentId"),
                            "source": name,
                            "source_ref": f"{location}/memo[{index}]",
                        }
                        for index, child in enumerate(root)
                        if _strip_ns(child.tag) == "memo" and not len(child)
                    ],
                }
            )
            self._reserve_metadata(
                len(json.dumps(annotations[-1]).encode("utf-8")),
                "HWPX comment metadata byte limit",
            )
            if not supported:
                self._unsupported(
                    "Unsupported extended memo structure; source XML retained",
                    feature="comment",
                    source=name,
                    xml_path=location,
                )
        return annotations

    def _parse_package(
        self,
        zf: zipfile.ZipFile,
        names: list[str],
    ) -> dict[str, object]:
        content_path = next((n for n in names if n.endswith("content.hpf")), None)
        package: dict[str, object] = {
            "content_path": content_path,
            "manifest": {},
            "spine": [],
        }
        if not content_path:
            return package

        try:
            package_xml = self._read_xml(zf, content_path)
        except ET.ParseError as exc:
            raise CorruptedFileError("Malformed HWPX package manifest") from exc

        manifest: dict[str, str] = {}
        for elem in package_xml.iter():
            self._checkpoint()
            if _strip_ns(elem.tag) != "item":
                continue
            item_id = elem.get("id")
            href = elem.get("href")
            if item_id and href:
                if item_id in manifest:
                    raise CorruptedFileError(
                        f"Duplicate manifest identifier: {item_id}"
                    )
                target = href if href in names else _resolve_part(content_path, href)
                if target.startswith(("/", "../")) or "\\" in target:
                    raise CorruptedFileError(f"Unsafe manifest target: {target}")
                manifest[item_id] = target
        package["manifest"] = manifest

        spine: list[str] = []
        for elem in package_xml.iter():
            self._checkpoint()
            if _strip_ns(elem.tag) != "itemref":
                continue
            idref = elem.get("idref")
            if not idref:
                continue
            spine_target = manifest.get(idref)
            if not spine_target:
                raise CorruptedFileError(f"Unresolved spine reference: {idref}")
            resolved = self._match_name(spine_target, names)
            if not resolved:
                raise CorruptedFileError(f"Missing spine part: {spine_target}")
            spine.append(resolved)
        package["spine"] = spine

        return package

    def _index_bindata(
        self,
        zf: zipfile.ZipFile,
        names: list[str],
        manifest: Mapping[str, str] | None = None,
    ) -> Mapping[str, tuple[bytes, str]]:
        """Index aliases without reading payloads; load referenced images on demand."""
        if not self.with_images:
            return {}
        return ResourceIndex(
            zf,
            names,
            manifest or {},
            max_bytes=self.max_part_bytes,
            report=self.report,
            strict=self.strict,
        )

    def _index_header(self, zf: zipfile.ZipFile, names: list[str]) -> HeaderIndex:
        index = HeaderIndex()
        header = next((n for n in names if n.endswith("header.xml")), None)
        if not header:
            return index
        index.source_path = header
        try:
            header_xml = self._read_xml(zf, header)
            index.numbering_source = NumberingIndex.from_header(
                header_xml, self._checkpoint
            )
            index.revision_metadata = RevisionMetadata.from_header(
                header_xml,
                header,
                self._checkpoint,
                max_metadata_bytes=self.max_document_bytes,
            )

            def header_elements(
                elem: ET.Element, location: str
            ) -> Iterator[tuple[ET.Element, str]]:
                yield elem, location
                for child_index, child in enumerate(elem):
                    yield from header_elements(
                        child, f"{location}/{_strip_ns(child.tag)}[{child_index}]"
                    )

            seen_style_ids: set[str] = set()
            for elem, location in header_elements(
                header_xml, f"/{_strip_ns(header_xml.tag)}"
            ):
                self._checkpoint()
                tag = _strip_ns(elem.tag)
                if tag in {"fontface", "charPr", "paraPr", "style"}:
                    definition: dict[str, object] = {
                        "type": "formatting_definition",
                        "element_type": tag,
                        "attributes": dict(elem.attrib),
                        "source": header,
                        "source_ref": location,
                        "xml": ET.tostring(elem, encoding="unicode"),
                    }
                    self._reserve_metadata(
                        len(json.dumps(definition).encode("utf-8")),
                        "HWPX formatting metadata byte limit",
                    )
                    index.formatting_definitions.append(definition)
                if tag == "fontface":
                    lang = (elem.get("lang") or "").upper()
                    if not lang:
                        continue
                    fonts = index.font_faces.setdefault(lang, {})
                    for font in elem:
                        if _strip_ns(font.tag) != "font":
                            continue
                        font_id = font.get("id")
                        face = font.get("face")
                        font_key = revision_key(font_id)
                        if font_key is not None:
                            key = str(font_key)
                            if key in fonts or (lang, key) in index.ambiguous_fonts:
                                fonts.pop(key, None)
                                index.ambiguous_fonts.add((lang, key))
                            else:
                                fonts[key] = face or ""
                elif tag == "charPr":
                    cid = elem.get("id")
                    cid_key = revision_key(cid)
                    if cid_key is None:
                        continue
                    cid = str(cid_key)
                    if cid in index.char_shapes or cid in index.ambiguous_char_shapes:
                        index.char_shapes.pop(cid, None)
                        index.ambiguous_char_shapes.add(cid)
                        continue
                    flags = {_strip_ns(child.tag) for child in elem}
                    bold = "bold" in flags or elem.get("bold", "0") == "1"
                    italic = "italic" in flags or elem.get("italic", "0") == "1"
                    ul_elem = elem.find(".//{*}underline")
                    underline = (
                        ul_elem is not None and ul_elem.get("type", "NONE") != "NONE"
                    )
                    raw_h = elem.get("height")
                    font_size: float | None = None
                    if raw_h is not None:
                        lexical_height = raw_h.strip()
                        negative = lexical_height.startswith("-")
                        if lexical_height[:1] in {"+", "-"}:
                            lexical_height = lexical_height[1:]
                        height = revision_key(lexical_height)
                        if (
                            height is None
                            or height > 0x7FFFFFFF
                            or (negative and height != 0)
                        ):
                            raise CorruptedFileError(f"{header}: invalid font height")
                        font_size = height / 100
                    raw_color = elem.get("textColor", "")
                    color: str | None = (
                        raw_color
                        if raw_color and raw_color.upper() != "#000000"
                        else None
                    )
                    font_ref = elem.find(".//{*}fontRef")
                    font_face: str | None = None
                    font_face_latin: str | None = None
                    if font_ref is not None:
                        h_ref = font_ref.get("hangul")
                        l_ref = font_ref.get("latin")
                        resolved_fonts: dict[str, str | None] = {}
                        for language, reference in (
                            ("HANGUL", h_ref),
                            ("LATIN", l_ref),
                        ):
                            if reference is None:
                                continue
                            face = index.font_faces.get(language, {}).get(
                                str(revision_key(reference))
                            )
                            resolved_fonts[language] = face
                            if face is None:
                                self._unsupported(
                                    f"Unresolved {language} font reference "
                                    f"{reference!r}",
                                    feature="formatting_reference",
                                    source=header,
                                    xml_path=location,
                                )
                        font_face = resolved_fonts.get("HANGUL") or None
                        font_face_latin = resolved_fonts.get("LATIN") or None
                        if font_face is None:
                            font_face = font_face_latin
                    index.char_shapes[cid] = CharShape(
                        reference=cid,
                        bold=bold,
                        italic=italic,
                        underline=underline,
                        font_size=font_size,
                        color=color,
                        font_face=font_face,
                        font_face_latin=font_face_latin,
                    )
                elif tag == "numbering":
                    nid = elem.get("id")
                    if nid is None:
                        continue
                    first_head = elem.find(".//{*}paraHead")
                    if first_head is not None:
                        nfmt = first_head.get("numFormat", "DIGIT")
                        index.numbering[nid] = (
                            "unordered" if nfmt in _BULLET_NUM_FORMATS else "ordered"
                        )
                elif tag == "paraPr":
                    pid = elem.get("id")
                    pid_key = revision_key(pid)
                    if pid_key is None:
                        continue
                    pid = str(pid_key)
                    if pid in index.para_shapes or pid in index.ambiguous_para_shapes:
                        index.para_shapes.pop(pid, None)
                        index.ambiguous_para_shapes.add(pid)
                        continue
                    list_kind = ""
                    native_level = None
                    heading_child = paragraph_heading(elem)
                    candidates = (
                        [heading_child]
                        if heading_child is not None
                        else [d for d in elem.iter() if _strip_ns(d.tag) != "heading"]
                    )
                    for desc in candidates:
                        dtag = _strip_ns(desc.tag)
                        if dtag == "heading":
                            htype = desc.get("type", "")
                            hidref = desc.get("idRef", "0")
                            if htype == "NUMBER" and hidref != "0":
                                list_kind = index.numbering.get(hidref, "ordered")
                            elif htype == "BULLET" and hidref != "0":
                                list_kind = "unordered"
                            if htype in {"OUTLINE", "NUMBER", "BULLET"}:
                                native_level = revision_key(desc.get("level", "0"))
                                if native_level is None or native_level > 9:
                                    self._unsupported(
                                        "Invalid paragraph heading level",
                                        feature="paragraph_structure",
                                        source=header,
                                    )
                                    native_level = None
                            break
                        if dtag in ("autoNumFormat", "numPr"):
                            list_kind = "ordered"
                            break
                        if dtag in ("bullet", "bulletPr"):
                            list_kind = "unordered"
                            break
                    align = ""
                    align_elem = elem.find(".//{*}align")
                    if align_elem is not None:
                        align = align_elem.get("horizontal", "")
                    outline_level = elem.get("outlineLevel", "")
                    if heading_child is not None:
                        if heading_child.get("type") == "OUTLINE":
                            outline_level = (
                                str(native_level + 1)
                                if native_level is not None
                                else ""
                            )
                    index.para_shapes[pid] = ParaShape(
                        outline_level=outline_level,
                        list_kind=list_kind,
                        align=align,
                        level=native_level,
                    )
                elif tag == "style":
                    sid = elem.get("id")
                    sid_key = revision_key(sid)
                    if sid_key is None:
                        continue
                    sid = str(sid_key)
                    if sid in seen_style_ids:
                        index.styles.pop(sid, None)
                        continue
                    seen_style_ids.add(sid)
                    name = (
                        elem.get("name")
                        or elem.get("engName")
                        or elem.get("localName")
                        or ""
                    ).strip()
                    if name:
                        index.styles[sid] = name
        except ET.ParseError as exc:
            self.report.add(
                "malformed_header", "Could not index header.xml", source=header
            )
            if self.strict:
                raise CorruptedFileError("Could not index header.xml") from exc
            logger.warning("Could not index header.xml: %s", exc)
        return index

    def _section_files(
        self,
        names: list[str],
        package: dict[str, object],
    ) -> list[str]:
        spine = package.get("spine")
        if isinstance(spine, list) and spine:
            return [
                name
                for name in spine
                if isinstance(name, str)
                and re.search(r"section\d*\.xml$", name, re.IGNORECASE)
            ]
        return sorted(
            [n for n in names if HWPX_SECTION.fullmatch(n)],
            key=self._section_order,
        )

    def _match_name(self, name: str, names: list[str]) -> str | None:
        if self._indexed_part_names is not names:
            self._indexed_part_names = names
            self._exact_part_names = set(names)
            self._part_aliases.clear()
            for entry in names:
                key = entry.lower()
                if key in self._part_aliases:
                    self._part_aliases[key] = None
                else:
                    self._part_aliases[key] = entry
        if name in self._exact_part_names:
            return name
        key = name.lower()
        resolved = self._part_aliases.get(key)
        if key in self._part_aliases and resolved is None:
            raise CorruptedFileError(f"Ambiguous HWPX part reference: {name}")
        return resolved

    def _section_order(self, name: str) -> int:
        m = re.search(r"section(\d+)", name, re.IGNORECASE)
        return int(m.group(1)) if m else 999

    def _walk(
        self,
        elem: ET.Element,
        body: list[Paragraph | Table | ImageRef | Drawing | Chart],
        index: int,
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
        headers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        footers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        fields: dict[str, str] | None = None,
    ) -> int:
        if fields is None:
            fields = {}
        for child in elem:
            self._checkpoint()
            tag = _strip_ns(child.tag)

            if tag in _SKIP_TAGS:
                continue
            elif tag == "ctrl":
                index = self._walk(
                    child, body, index, bindata, header_index, headers, footers, fields
                )
            elif tag == "header":
                self._parse_header_footer(
                    child, headers if headers is not None else [], bindata, header_index
                )
            elif tag == "footer":
                self._parse_header_footer(
                    child, footers if footers is not None else [], bindata, header_index
                )
            elif tag == "p":
                index = self._process_p(
                    child, body, index, bindata, header_index, headers, footers, fields
                )
            elif tag == "tbl":
                table = self._parse_table(
                    child, index, bindata, header_index,
                    headers=headers, footers=footers,
                )
                if table:
                    body.append(table)
                    index += 1
            elif tag in _DRAWING_TAGS:
                body.append(
                    self._parse_drawing(
                        child,
                        index,
                        bindata,
                        header_index,
                        headers=headers,
                        footers=footers,
                    )
                )
                index += 1
            elif tag in _INLINE_OBJECT_TAGS:
                image = self._parse_image(child, index, bindata, header_index)
                if image:
                    body.append(image)
                    index += 1
            else:
                index = self._walk(
                    child, body, index, bindata, header_index, headers, footers, fields
                )

        return index

    def _parse_header_footer(
        self,
        elem: ET.Element,
        target: list[Paragraph | Table | ImageRef | Drawing | Chart],
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
    ) -> None:
        """Extract all blocks from a header or footer element's subList children."""
        for child in elem:
            tag = _strip_ns(child.tag)
            if tag == "subList":
                index = len(target)
                fields: dict[str, str] = {}
                for sub_elem in child:
                    sub_tag = _strip_ns(sub_elem.tag)
                    if sub_tag == "p":
                        for block in self._parse_paragraph_blocks(
                            sub_elem, bindata, header_index, fields=fields
                        ):
                            block.index = index
                            target.append(block)
                            index += 1
                    elif sub_tag == "tbl":
                        table = self._parse_table(
                            sub_elem, index, bindata, header_index
                        )
                        if table:
                            target.append(table)
                            index += 1
                    elif sub_tag in _DRAWING_TAGS:
                        target.append(
                            self._parse_drawing(sub_elem, index, bindata, header_index)
                        )
                        index += 1

    def _process_p(
        self,
        p: ET.Element,
        body: list[Paragraph | Table | ImageRef | Drawing | Chart],
        index: int,
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
        headers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        footers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        fields: dict[str, str] | None = None,
    ) -> int:
        for block in self._parse_paragraph_blocks(
            p, bindata, header_index, headers=headers, footers=footers, fields=fields
        ):
            block.index = index
            body.append(block)
            if not _metadata_only(block):
                index += 1

        return index

    def _parse_paragraph_blocks(
        self,
        p: ET.Element,
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
        headers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        footers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        fields: dict[str, str] | None = None,
        *,
        in_cell: bool = False,
    ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
        blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        runs: list[Run] = []
        text_parts: list[str] = []
        paragraph_reference = p.get("paraPrIDRef", p.get("paraPrIdRef"))
        style_reference = p.get("styleIDRef", p.get("styleId"))
        if header_index is not None:
            for reference, kind, definitions in (
                (
                    paragraph_reference,
                    "paragraph shape",
                    header_index.para_shapes,
                ),
                (style_reference, "style", header_index.styles),
            ):
                if reference is None:
                    continue
                key = str(revision_key(reference))
                if key not in definitions:
                    ambiguous = (
                        kind == "paragraph shape"
                        and key in header_index.ambiguous_para_shapes
                    )
                    reason = "Ambiguous" if ambiguous else "Unresolved"
                    self._unsupported(
                        f"{reason} {kind} reference {reference!r}",
                        feature="formatting_reference",
                        source=self._source_part,
                        xml_path=self._source_locations.get(id(p)),
                    )
        style = self._detect_style(p, header_index)
        level = self._paragraph_level(p, header_index)
        align = self._paragraph_align(p, header_index)
        style_name = self._paragraph_style_name(p, header_index)
        char_shapes = header_index.char_shapes if header_index else None
        paragraph_shape = (
            header_index.para_shapes.get(str(revision_key(paragraph_reference)))
            if header_index
            else None
        )
        numbered_parent = bool(
            paragraph_shape
            and (
                paragraph_shape.outline_level or paragraph_shape.list_kind == "ordered"
            )
        )

        text_units = 0

        def flush_paragraph(*, preserve_empty: bool = False) -> None:
            nonlocal text_units
            text_units = 0
            text = "".join(text_parts)
            if (
                not text
                and not any(run.semantic for run in runs)
                and not preserve_empty
                and not (numbered_parent and not blocks)
            ):
                runs.clear()
                text_parts.clear()
                return
            blocks.append(
                Paragraph(
                    text=text,
                    style=style,
                    level=level,
                    runs=list(runs),
                    index=0,
                    align=align,
                    style_name=style_name,
                    formatting={
                        **(
                            {"source": header_index.source_path}
                            if header_index.source_path
                            else {}
                        ),
                        **(
                            {"paragraph_shape_id": paragraph_reference}
                            if paragraph_reference is not None
                            else {}
                        ),
                        **(
                            {"style_id": style_reference}
                            if style_reference is not None
                            else {}
                        ),
                    }
                    if header_index
                    and (paragraph_reference is not None or style_reference is not None)
                    else None,
                    source_ref=getattr(self, "_source_locations", {}).get(id(p)),
                )
            )
            runs.clear()
            text_parts.clear()

        active_hrefs = fields if fields is not None else {}

        def _current_href() -> str | None:
            return next(reversed(active_hrefs.values()), None) if active_hrefs else None

        def append_text(
            text: str,
            fmt: CharShape | None,
            revision: dict[str, object] | None = None,
            formatting_revision: dict[str, object] | None = None,
        ) -> None:
            nonlocal text_units
            if not text:
                return
            text_units += len(text.encode("utf-16le")) // 2
            if text_units > self.max_text_units:
                raise NotSupportedError("HWPX paragraph text unit limit")
            shape = fmt or CharShape()
            runs.append(
                Run(
                    text=text,
                    bold=shape.bold,
                    italic=shape.italic,
                    underline=shape.underline,
                    font_size=shape.font_size,
                    color=shape.color,
                    font_face=shape.font_face,
                    formatting={
                        **(
                            {"source": header_index.source_path}
                            if header_index and header_index.source_path
                            else {}
                        ),
                        "character_shape_id": shape.reference,
                    }
                    if shape.reference is not None
                    else None,
                    href=_current_href(),
                    revision=(
                        {
                            "ranges": [],
                            **(revision or {}),
                            "formatting": formatting_revision,
                        }
                        if formatting_revision is not None
                        else revision
                    ),
                )
            )
            text_parts.append(text)

        def append_note(elem: ET.Element) -> None:
            label = _strip_ns(elem.tag).lower()
            note_blocks = self._parse_cell_blocks(elem, bindata, header_index)
            runs.append(
                Run(
                    text="",
                    children=note_blocks,
                    semantic={"type": label, "number": elem.get("number")},
                )
            )

        def append_field(child: ET.Element) -> None:
            start = _strip_ns(child.tag) == "fieldBegin"
            parameters = [
                {
                    "type": _strip_ns(param.tag),
                    "name": param.get("name"),
                    "attributes": dict(param.attrib),
                    "value": "".join(param.itertext()),
                    "xml": ET.tostring(param, encoding="unicode"),
                }
                for container in child
                if _strip_ns(container.tag) == "parameters"
                for param in container
            ]
            semantic: dict[str, object] = {
                "type": "field_start" if start else "field_end",
                "field_id": child.get("id", "")
                if start
                else child.get("beginIDRef", ""),
                "field_type": child.get("type"),
                "name": child.get("name"),
                "instruction": child.get("instruction")
                or child.get("command")
                or next(
                    (
                        param["value"]
                        for param in parameters
                        if isinstance(param["name"], str)
                        and param["name"].lower()
                        in {"command", "instruction", "formula"}
                    ),
                    "",
                ),
                "parameters": parameters,
                "attributes": dict(child.attrib),
            }
            children: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
            if start and child.get("type") == "MEMO":
                for container in child:
                    if _strip_ns(container.tag) == "subList":
                        children.extend(
                            self._parse_cell_blocks(container, bindata, header_index)
                        )
            runs.append(Run(text="", semantic=semantic, children=children))
            if start and child.get("type") == "HYPERLINK":
                url = _extract_hyperlink_url(child)
                if url:
                    active_hrefs[child.get("id", "")] = url
            elif not start:
                active_hrefs.pop(child.get("beginIDRef", ""), None)

        def _handle_ctrl(ctrl_elem: ET.Element, fmt: CharShape | None) -> None:
            for child in ctrl_elem:
                ctag = _strip_ns(child.tag)
                if ctag in {"fieldBegin", "fieldEnd"}:
                    append_field(child)
                elif ctag in _NOTE_TAGS:
                    append_note(child)
                elif ctag == "autoNum":
                    append_text(self._automatic_number(child), fmt)
                elif ctag == "header" and not in_cell and headers is not None:
                    self._parse_header_footer(child, headers, bindata, header_index)
                elif ctag == "footer" and not in_cell and footers is not None:
                    self._parse_header_footer(child, footers, bindata, header_index)
                elif ctag in _DRAWING_TAGS:
                    flush_paragraph()
                    blocks.append(
                        self._parse_drawing(
                            child,
                            0,
                            bindata,
                            header_index,
                            headers=headers,
                            footers=footers,
                        )
                    )
                elif id(child) in self._chart_data:
                    flush_paragraph()
                    blocks.append(self._parse_chart(child, 0, bindata, header_index))
                elif ctag not in _SKIP_TAGS:
                    semantic = control_properties(child, in_cell=in_cell)
                    if semantic is None:
                        self._unsupported(f"Unsupported HWPX control: {ctag}")
                        semantic = {"type": "unknown_control"}
                    elif semantic["type"] != "layout_control":
                        semantic["source_ref"] = self._source_locations[id(child)]
                        self._reserve_metadata(
                            len(json.dumps(semantic)),
                            "HWPX control metadata byte limit",
                        )
                    semantic.update(
                        control_type=ctag,
                        attributes=dict(child.attrib),
                        xml=ET.tostring(child, encoding="unicode"),
                    )
                    runs.append(Run(text="", semantic=semantic))

        def walk(
            node: ET.Element,
            fmt: CharShape | None = None,
            formatting_revision: dict[str, object] | None = None,
        ) -> None:
            for child in node:
                self._checkpoint()
                tag = _strip_ns(child.tag)
                if tag in {"fieldBegin", "fieldEnd"}:
                    append_field(child)
                    continue
                if tag in _SKIP_TAGS:
                    continue
                if tag == "run":
                    ref = child.get("charPrIDRef")
                    next_fmt = fmt if ref is None else None
                    if ref is not None:
                        key = revision_key(ref)
                        next_fmt = (
                            char_shapes.get(str(key))
                            if char_shapes and key is not None
                            else None
                        )
                        if next_fmt is not None and next_fmt.reference != ref:
                            next_fmt = replace(next_fmt, reference=ref)
                        if next_fmt is None:
                            next_fmt = CharShape(reference=ref)
                            self._unsupported(
                                f"Unresolved character shape reference {ref!r}",
                                feature="formatting_reference",
                                source=self._source_part,
                                xml_path=self._source_locations.get(id(child)),
                            )
                    walk(child, next_fmt, self._formatting_revisions.get(id(child)))
                elif tag == "t":
                    chunks = self._revision_chunks.get(id(child))
                    if chunks is None:
                        append_text(
                            _t_text(child), fmt, formatting_revision=formatting_revision
                        )
                    else:
                        for text, revision in chunks:
                            append_text(text, fmt, revision, formatting_revision)
                elif tag == "autoNum":
                    append_text(self._automatic_number(child), fmt)
                elif tag == "lineBreak":
                    append_text("\n", fmt, formatting_revision=formatting_revision)
                elif tag in _SPACE_TAGS:
                    append_text(" ", fmt, formatting_revision=formatting_revision)
                elif tag in _DRAWING_TAGS:
                    flush_paragraph()
                    blocks.append(
                        self._parse_drawing(
                            child,
                            0,
                            bindata,
                            header_index,
                            headers=headers,
                            footers=footers,
                        )
                    )
                elif tag == "subList":
                    flush_paragraph()
                    blocks.extend(self._parse_cell_blocks(child, bindata, header_index))
                elif tag in _NOTE_TAGS:
                    append_note(child)
                elif tag in _EQUATION_TAGS:
                    display, expression = self._equation_text(child)
                    append_text(display, fmt)
                    runs[-1].semantic = {
                        "type": "equation",
                        "expression": expression,
                        "language": "hwp-script",
                    }
                elif id(child) in self._chart_data:
                    flush_paragraph()
                    blocks.append(self._parse_chart(child, 0, bindata, header_index))
                elif tag in {"ole", "chart", "video"}:
                    append_text(
                        "[embedded object]" if tag == "ole" else f"[{tag}]", fmt
                    )
                    walk(child, fmt, formatting_revision)
                elif tag == "ctrl":
                    _handle_ctrl(child, fmt)
                elif tag == "tbl":
                    flush_paragraph()
                    table = self._parse_table(
                        child, 0, bindata, header_index,
                        headers=headers, footers=footers,
                    )
                    if table:
                        blocks.append(table)
                elif tag in _INLINE_OBJECT_TAGS:
                    flush_paragraph()
                    image = self._parse_image(child, 0, bindata, header_index)
                    if image:
                        blocks.append(image)
                elif tag not in _SKIP_TAGS:
                    walk(child, fmt, formatting_revision)

        walk(p)
        end_run = self._paragraph_end_runs.get(id(p))
        if end_run is not None:
            runs.append(end_run)
        flush_paragraph(preserve_empty=not blocks)
        return blocks

    def _automatic_number(self, elem: ET.Element) -> str:
        number = elem.get("num", "")
        if not number.isdecimal():
            raise CorruptedFileError("Automatic number has an invalid decimal value")
        fmt = next((c for c in elem if _strip_ns(c.tag) == "autoNumFormat"), None)
        if fmt is None:
            return number
        prefix, suffix = fmt.get("prefixChar", ""), fmt.get("suffixChar", "")
        budget = self.max_text_units - len((prefix + suffix).encode("utf-16le")) // 2
        if fmt.get("type", "DIGIT") != "DIGIT":
            try:
                value = int(number)
            except ValueError as exc:
                raise CorruptedFileError("Automatic number value is too large") from exc
            label = format_auto_number(
                value,
                fmt.get("type", "DIGIT"),
                fmt.get("userChar", ""),
                max_text_units=budget,
            )
            if label is None:
                self._unsupported(
                    "Automatic number format is unsupported; decimal retained"
                )
            else:
                number = label
        if len(number.encode("utf-16le")) // 2 > budget:
            raise NotSupportedError("Automatic number label text unit limit")
        return prefix + number + suffix

    @staticmethod
    def _equation_text(elem: ET.Element) -> tuple[str, str]:
        scripts = [
            "".join(desc.itertext())
            for desc in elem.iter()
            if _strip_ns(desc.tag) == "script"
        ]
        display = "".join(script.strip() for script in scripts)
        if not display:
            display = "".join(
                _t_text(desc) for desc in elem.iter() if _strip_ns(desc.tag) == "t"
            ).strip()
        return (f"[수식: {display}]" if display else "[수식]"), "".join(scripts)

    def _paragraph_level(
        self, p: ET.Element, header_index: HeaderIndex | None = None
    ) -> int:
        outline = p.get("outlineLevel") or p.get("OutlineLevel")
        if not outline and header_index:
            pref = p.get("paraPrIDRef") or p.get("paraPrIdRef")
            if pref:
                shape = header_index.para_shapes.get(
                    str(revision_key(pref)), ParaShape()
                )
                if shape.level is not None:
                    return shape.level
                outline = shape.outline_level
        return int(outline or "0")

    def _paragraph_align(
        self, p: ET.Element, header_index: HeaderIndex | None = None
    ) -> str | None:
        if not header_index:
            return None
        pref = p.get("paraPrIDRef") or p.get("paraPrIdRef")
        if not pref:
            return None
        align = header_index.para_shapes.get(str(revision_key(pref)), ParaShape()).align
        return align or None

    def _paragraph_style_name(
        self, p: ET.Element, header_index: HeaderIndex | None = None
    ) -> str | None:
        if not header_index:
            return None
        style_id = p.get("styleIDRef", "") or p.get("styleId", "")
        if not style_id:
            return None
        return header_index.styles.get(str(revision_key(style_id)))

    def _detect_style(
        self,
        p: ET.Element,
        header_index: HeaderIndex | None = None,
    ) -> ParagraphStyle:
        """Return the ParagraphStyle for a paragraph element."""
        if self.heading_detection != "none":
            outline = p.get("outlineLevel") or p.get("OutlineLevel")
            if not outline and header_index:
                pref = p.get("paraPrIDRef") or p.get("paraPrIdRef")
                if pref:
                    outline = header_index.para_shapes.get(
                        str(revision_key(pref)), ParaShape()
                    ).outline_level
            if outline and outline in _HEADING_STYLES:
                return _HEADING_STYLES[outline]
        if header_index:
            pref = p.get("paraPrIDRef") or p.get("paraPrIdRef")
            list_kind = header_index.para_shapes.get(
                str(revision_key(pref)), ParaShape()
            ).list_kind
            if list_kind == "ordered":
                return ParagraphStyle.LIST_ORDERED
            if list_kind == "unordered":
                return ParagraphStyle.LIST_UNORDERED
        return ParagraphStyle.BODY

    def _caption_blocks(
        self,
        elem: ET.Element,
        bindata: Mapping[str, tuple[bytes, str]] | None,
        header_index: HeaderIndex | None,
    ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
        blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        for child in elem:
            if _strip_ns(child.tag) == "caption":
                blocks.extend(self._parse_cell_blocks(child, bindata, header_index))
        return blocks

    def _parse_table(
        self,
        tbl: ET.Element,
        index: int,
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
        *,
        headers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        footers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
    ) -> Table | None:
        rows: list[Row] = []

        for tr in tbl:
            self._checkpoint()
            if _strip_ns(tr.tag) != "tr":
                continue
            cells: list[Cell] = []
            for tc in tr:
                self._checkpoint()
                if _strip_ns(tc.tag) != "tc":
                    continue
                # Cell spans live on a child <cellSpan>, not on <tc> itself.
                col_span = 1
                row_span = 1
                for child in tc:
                    if _strip_ns(child.tag) == "cellSpan":
                        col_span = int(child.get("colSpan", "1") or "1")
                        row_span = int(child.get("rowSpan", "1") or "1")
                        if col_span < 1 or row_span < 1:
                            raise CorruptedFileError(
                                "Table cell spans must be positive"
                            )
                        break
                address = next(
                    (child for child in tc if _strip_ns(child.tag) == "cellAddr"), None
                )
                row_address = (
                    int(address.get("rowAddr", "0")) if address is not None else None
                )
                col_address = (
                    int(address.get("colAddr", "0")) if address is not None else None
                )
                if (row_address is not None and row_address < 0) or (
                    col_address is not None and col_address < 0
                ):
                    raise CorruptedFileError("Negative table cell address")
                blocks = self._parse_cell_blocks(
                    tc, bindata, header_index, headers=headers, footers=footers
                )
                cells.append(
                    Cell(
                        col_span=col_span,
                        row_span=row_span,
                        blocks=blocks,
                        row=row_address,
                        column=col_address,
                        is_header=tc.get("header") in {"1", "true"},
                    )
                )
            if cells:
                rows.append(Row(cells=cells))

        if not rows:
            return None

        captions = self._caption_blocks(tbl, bindata, header_index)
        return Table(
            rows=rows,
            index=index,
            source_ref=getattr(self, "_source_locations", {}).get(id(tbl)),
            header_rows=tuple(
                ri
                for ri, row in enumerate(rows)
                if row.cells and all(cell.is_header for cell in row.cells)
            ),
            repeat_header=tbl.get("repeatHeader") in {"1", "true"},
            caption=Cell(blocks=captions).text.strip()
            or tbl.get("caption")
            or tbl.get("title"),
            caption_blocks=captions,
        )

    def _parse_cell_blocks(
        self,
        elem: ET.Element,
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
        *,
        exclude_caption: bool = False,
        headers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        footers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
    ) -> list[Paragraph | Table | ImageRef | Drawing | Chart]:
        blocks: list[Paragraph | Table | ImageRef | Drawing | Chart] = []
        fields: dict[str, str] = {}

        def append_block(block: Paragraph | Table | ImageRef | Drawing | Chart) -> None:
            block.index = len(blocks)
            blocks.append(block)

        def walk(node: ET.Element) -> None:
            for child in node:
                self._checkpoint()
                tag = _strip_ns(child.tag)
                if exclude_caption and node is elem and tag == "caption":
                    continue
                if (
                    exclude_caption
                    and node is elem
                    and tag == "drawText"
                    and _strip_ns(elem.tag) != "container"
                ):
                    walk(child)
                    continue
                if tag in _SKIP_TAGS:
                    continue
                if tag == "p":
                    for block in self._parse_paragraph_blocks(
                        child, bindata, header_index, fields=fields,
                        headers=headers, footers=footers,
                        in_cell=_strip_ns(elem.tag) == "tc",
                    ):
                        append_block(block)
                elif id(child) in self._chart_data:
                    append_block(
                        self._parse_chart(child, len(blocks), bindata, header_index)
                    )
                elif tag == "tbl":
                    table = self._parse_table(
                        child, len(blocks), bindata, header_index,
                        headers=headers, footers=footers,
                    )
                    if table:
                        append_block(table)
                elif tag in _DRAWING_TAGS:
                    append_block(
                        self._parse_drawing(
                            child,
                            len(blocks),
                            bindata,
                            header_index,
                            headers=headers,
                            footers=footers,
                        )
                    )
                elif tag in _INLINE_OBJECT_TAGS:
                    image = self._parse_image(child, len(blocks), bindata, header_index)
                    if image:
                        append_block(image)
                else:
                    walk(child)

        walk(elem)
        return blocks

    def _parse_drawing(
        self,
        elem: ET.Element,
        index: int,
        bindata: Mapping[str, tuple[bytes, str]] | None,
        header_index: HeaderIndex | None,
        *,
        headers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
        footers: list[Paragraph | Table | ImageRef | Drawing | Chart] | None = None,
    ) -> Drawing:
        """Retain source ownership and properties without rendering geometry."""
        self._checkpoint()
        # Each property belongs to its nearest drawing only. Copying canonical
        # XML for the entire drawing would duplicate body text and every nested
        # drawing once per ancestor (quadratic space for nested groups).
        content_tags = _DRAWING_TAGS | {
            "p",
            "subList",
            "caption",
            "tbl",
            "pic",
            "header",
            "footer",
        }
        properties = local_properties(elem, content_tags, self._checkpoint)
        size = next((child for child in elem if _strip_ns(child.tag) == "sz"), None)

        def dimension(name: str) -> int | None:
            value = size.get(name) if size is not None else None
            if value is None or not value.isascii() or not value.isdecimal():
                return None
            # Keep nonstandard or unreasonable source values opaque.
            normalized = value.lstrip("0") or "0"
            if len(normalized) > 10 or int(normalized) > 0xFFFFFFFF:
                return None
            return int(normalized)

        native_type = _strip_ns(elem.tag)
        kind = (
            "group"
            if native_type == "container"
            else "textbox"
            if native_type in {"gso", "drawText"}
            or any(_strip_ns(child.tag) == "drawText" for child in elem)
            else "shape"
        )
        geometry, issues = geometry_properties(
            elem, self._checkpoint, self._reserve_metadata
        )
        for issue in issues:
            self._unsupported(f"Unsupported HWPX drawing geometry: {issue}")
        return Drawing(
            geometry=geometry,
            kind=kind,
            index=index,
            children=self._parse_cell_blocks(
                elem,
                bindata,
                header_index,
                exclude_caption=True, headers=headers, footers=footers,
            ),
            caption_blocks=self._caption_blocks(elem, bindata, header_index),
            width=dimension("width"),
            height=dimension("height"),
            source_ref=getattr(self, "_source_locations", {}).get(id(elem)),
            source_properties={
                "native_type": native_type,
                "attributes": dict(elem.attrib),
                "properties": properties,
            },
        )

    def _parse_image(
        self,
        elem: ET.Element,
        index: int,
        bindata: Mapping[str, tuple[bytes, str]] | None = None,
        header_index: HeaderIndex | None = None,
    ) -> ImageRef | None:
        geometry, issues = geometry_properties(
            elem, self._checkpoint, self._reserve_metadata
        )
        for issue in issues:
            self._unsupported(f"Unsupported HWPX image geometry: {issue}")
        captions = self._caption_blocks(elem, bindata, header_index)
        caption = (
            Cell(blocks=captions).text.strip()
            or elem.get("caption")
            or elem.get("title")
        )
        dimensions = geometry.get("size", geometry.get("current_size", {}))
        width = height = None
        if isinstance(dimensions, dict):
            if isinstance(dimensions.get("width"), int):
                width = dimensions["width"]
            if isinstance(dimensions.get("height"), int):
                height = dimensions["height"]
        image_references: list[str] = []
        pending = list(reversed(elem))
        while pending:
            child = pending.pop()
            self._checkpoint()
            tag = _strip_ns(child.tag)
            if tag in _DRAWING_TAGS | {"pic", "caption", "subList", "p", "tbl"}:
                continue
            if tag == "img":
                image_references.append((child.get("binaryItemIDRef") or "").strip())
            pending.extend(reversed(child))
        unique_references = set(image_references)
        source_resource = (
            image_references[0] or None if len(unique_references) == 1 else None
        )
        data: bytes | None = None
        fmt: str | None = None
        if len(unique_references) > 1:
            self._unsupported("HWPX picture has ambiguous image references")
        elif image_references and self.with_images:
            ref_id = image_references[0]
            resource = bindata.get(ref_id) if bindata is not None else None
            numeric = revision_key(ref_id)
            if resource is None and numeric is not None and bindata is not None:
                resource = bindata.get(str(numeric))
            if resource is not None:
                data, fmt = resource
            else:
                message = f"Unresolved image reference: {ref_id or '(empty)'}"
                self.report.add("missing_image_resource", message)
                if self.strict:
                    raise CorruptedFileError(message)

        return ImageRef(
            geometry=geometry,
            index=index,
            caption=caption,
            source_ref=getattr(self, "_source_locations", {}).get(id(elem)),
            width=width,
            height=height,
            data=data,
            format=fmt,
            caption_blocks=captions,
            source_resource=source_resource,
        )

"""BaseParser ABC, all format parsers implement parse(path) -> Document."""

from __future__ import annotations

import abc
import pathlib
import warnings
from typing import Literal

from openhanji.diagnostics import ExtractionReport
from openhanji.document import Document

HeadingDetection = Literal["auto", "structural", "none"]


class BaseParser(abc.ABC):
    def __init__(
        self,
        strict: bool = False,
        with_images: bool = False,
        heading_detection: HeadingDetection = "structural",
    ) -> None:
        if heading_detection == "auto":
            warnings.warn(
                "heading_detection='auto' is deprecated and now aliases 'structural'; "
                "font, size and style-name inference is no longer applied.",
                DeprecationWarning,
                stacklevel=2,
            )
            heading_detection = "structural"
        self.max_diagnostics = 10_000
        self.report = ExtractionReport(max_diagnostics=self.max_diagnostics)
        self.strict = strict
        self.with_images = with_images
        self.heading_detection: HeadingDetection = heading_detection

    @abc.abstractmethod
    def parse(self, path: pathlib.Path) -> Document: ...

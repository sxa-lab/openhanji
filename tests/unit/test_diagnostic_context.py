from openhanji.diagnostics import Diagnostic, ExtractionReport, SourceLocation


def test_legacy_positional_arguments_and_serialized_keys_unchanged():
    item = Diagnostic("code", "message", "part", "error", "kept text")
    report = ExtractionReport()
    report.add("code", "message", "part", "error", "kept text")
    assert report.diagnostics == [item]
    assert report.to_dict() == {
        "status": "partial",
        "diagnostics": [
            {
                "code": "code",
                "message": "message",
                "source": "part",
                "severity": "error",
                "recovery": "kept text",
            }
        ],
    }


def test_structured_context_deduplicates_only_same_location():
    report = ExtractionReport()
    location: SourceLocation = {
        "source_path": "BodyText/Section0",
        "record_offset": 42,
        "record_tag": 71,
        "section_index": 0,
    }
    for _ in range(2):
        report.add(
            "unsupported",
            "not interpreted",
            feature="revisions",
            affected_node="node-7",
            source_location=location,
        )
    location["record_offset"] = 64
    report.add(
        "unsupported",
        "not interpreted",
        feature="revisions",
        affected_node="node-8",
        source_location=location,
    )
    assert len(report.diagnostics) == 2
    assert report.diagnostics[0].source_location["record_offset"] == 42
    data = report.diagnostics[0].to_dict()
    assert data["feature"] == "revisions"
    assert data["affected_node"] == "node-7"
    assert data["source_location"]["record_offset"] == 42


def test_xml_location_does_not_invent_binary_offsets_or_node_ids():
    report = ExtractionReport()
    report.add(
        "unsupported",
        "not interpreted",
        feature="chart",
        source_location={
            "source_path": "Contents/section1.xml",
            "xml_path": "/sec/p[0]",
        },
    )
    data = report.diagnostics[0].to_dict()
    assert "affected_node" not in data
    assert data["source_location"] == {
        "source_path": "Contents/section1.xml",
        "xml_path": "/sec/p[0]",
    }
    data["source_location"]["xml_path"] = "/changed"
    assert report.diagnostics[0].source_location["xml_path"] == "/sec/p[0]"

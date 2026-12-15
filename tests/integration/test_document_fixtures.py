import hashlib
import json
from pathlib import Path

import pytest

import openhanji
from tests.unit.test_rich_document import VALIDATOR

FIXTURES = Path(__file__).parents[1] / "test_files" / "documents"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
COMMENT_CASES = MANIFEST["files"]


@pytest.mark.parametrize("entry", COMMENT_CASES, ids=lambda entry: entry["path"])
def test_vendor_comments_preserve_authors_anchors_and_owned_bodies(entry):
    path = FIXTURES / entry["path"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == entry["sha256"]
    doc = openhanji.open(path)
    for name, value in entry.get("metadata_expected", {}).items():
        assert getattr(doc.metadata, name) == value
    before = doc.to_json(schema_version=2)
    VALIDATOR.validate(json.loads(before))
    records = list(doc.iter_comments())
    assert len(records) == len(entry["comments_expected"])
    comments = {comment["comment_id"]: comment for comment in records}
    fields = {
        field["field_id"]: field
        for field in doc.iter_fields()
        if field.get("field_type") == "MEMO"
    }
    visits = {visit.node_id: visit for visit in doc.walk()}
    assert comments.keys() == {
        expected["id"] for expected in entry["comments_expected"]
    }
    exports = [
        render(revision_view=view)
        for view in ("final", "original", "all")
        for render in (doc.to_text, doc.to_markdown)
    ]
    for expected in entry["comments_expected"]:
        comment = comments[expected["id"]]
        assert comment["author"] == expected["author"]
        assert comment["text"] == expected["text"]
        assert comment["body_status"] == comment["anchor_status"] == "resolved"
        assert comment.get("parent_id") == expected["parent"]
        assert comment["thread_status"] == expected["thread_status"]
        for name, value in expected["source"].items():
            assert comment[name] == value
        owner_id = fields[expected["id"]]["owner_id"]
        assert owner_id == expected["owner_path"]
        assert visits[owner_id].node.text == expected["paragraph"]
        assert all(comment["text"] not in output for output in exports)
    assert doc.to_json(schema_version=2) == before
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest

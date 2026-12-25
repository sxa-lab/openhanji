"""Synthetic fixtures for Hancom's verified TrackChangeTag XML subset."""

import xml.etree.ElementTree as ET

import pytest

from openhanji.exceptions import NotSupportedError
from openhanji.revisions import split_revision_text


def split(content):
    return split_revision_text(ET.fromstring(f"<t>{content}</t>"))


def marker(kind, *, field_id="1", change_id="8", attributes=""):
    return f'<{kind} Id="{field_id}" TcId="{change_id}" {attributes}/>'


def test_plain_unicode_and_literal_whitespace_are_exact():
    text = "  e\u0301 한😀\n\t \u00a0\u3000"
    assert split(text) == [(text, None)]


def test_balanced_insert_and_delete_preserve_order_and_ids():
    result = split(
        "before "
        + marker("insertBegin")
        + "new"
        + marker("insertEnd")
        + "/"
        + marker("deleteBegin", field_id="2")
        + "old"
        + marker("deleteEnd", field_id="2", attributes='paraend="false"')
        + " after"
    )
    assert result == [
        ("before ", None),
        ("new", {"ranges": [{"kind": "insert", "id": "1", "change_id": "8"}]}),
        ("/", None),
        ("old", {"ranges": [{"kind": "delete", "id": "2", "change_id": "8"}]}),
        (" after", None),
    ]


def test_nested_mixed_ranges_preserve_every_active_operation():
    result = split(
        marker("insertBegin")
        + "outer"
        + marker("deleteBegin", field_id="2")
        + "inner"
        + marker("deleteEnd", field_id="2")
        + "tail"
        + marker("insertEnd")
    )
    assert [text for text, _ in result] == ["outer", "inner", "tail"]
    assert [[r["kind"] for r in revision["ranges"]] for _, revision in result] == [
        ["insert"],
        ["insert", "delete"],
        ["insert"],
    ]
    result[0][1]["ranges"][0]["id"] = "changed"
    assert result[1][1]["ranges"][0]["id"] == "1"


def test_empty_ranges_produce_no_invented_text():
    assert split(marker("insertBegin") + marker("insertEnd")) == []


def test_namespace_and_uint_lexical_identity():
    element = ET.fromstring(
        '<hp:t xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
        '<hp:insertBegin Id="01" TcId="08"/>value'
        '<hp:insertEnd Id="1" TcId="8" paraend="0"/></hp:t>'
    )
    assert split_revision_text(element) == [
        ("value", {"ranges": [{"kind": "insert", "id": "01", "change_id": "08"}]})
    ]


def test_inline_separators_and_tails_keep_revision_ownership():
    result = split(
        marker("insertBegin")
        + "a<tab/>b<lineBreak/>c<nbSpace/>d<fwSpace/>e"
        + marker("insertEnd")
        + "z"
    )
    assert "".join(text for text, _ in result) == "a\tb\nc\u00a0d\u3000ez"
    assert all(revision is not None for _, revision in result[:-1])
    assert result[-1] == ("z", None)


@pytest.mark.parametrize(
    "content",
    [
        marker("insertBegin") + "unclosed",
        marker("insertEnd"),
        marker("insertBegin") + "x" + marker("deleteEnd"),
        marker("insertBegin") + "x" + marker("insertEnd", field_id="2"),
        marker("insertBegin") + "x" + marker("insertEnd", change_id="9"),
        marker("insertBegin")
        + marker("deleteBegin", field_id="2")
        + marker("insertEnd"),
        marker("insertBegin") + marker("insertBegin"),
    ],
)
def test_unbalanced_crossing_and_ambiguous_ranges_fail(content):
    with pytest.raises(NotSupportedError):
        split(content)


@pytest.mark.parametrize("attribute", ["true", "1", "FALSE", "yes", "2", ""])
def test_paragraph_end_or_invalid_boolean_rejected(attribute):
    with pytest.raises(NotSupportedError):
        split(
            marker("insertBegin")
            + "x"
            + marker("insertEnd", attributes=f'paraend="{attribute}"')
        )


@pytest.mark.parametrize(
    "content",
    [
        '<insertBegin id="1" TcId="8"/>',
        '<insertBegin Id="1" tcId="8"/>',
        '<insertBegin Id="-1" TcId="8"/>',
        '<insertBegin Id="4294967296" TcId="8"/>',
        '<insertBegin Id="١" TcId="8"/>',
        '<insertBegin Id="1" TcId="8"><child/></insertBegin>',
        '<insertBegin Id="1" TcId="8">unexpected</insertBegin>',
        marker("insertBegin", attributes='paraend="false"'),
        "<unknown/>",
        "<tab>unexpected</tab>",
    ],
)
def test_unsupported_marker_and_text_child_shapes_rejected(content):
    with pytest.raises(NotSupportedError):
        split(content)


def test_other_element_is_not_silently_interpreted_as_text():
    with pytest.raises(NotSupportedError, match="single t"):
        split_revision_text(ET.fromstring("<p>text</p>"))

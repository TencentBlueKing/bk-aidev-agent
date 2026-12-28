"""模型结果中混合文本和 JSON 的边界回归。"""

import json
from unittest.mock import patch

import pytest

from aidev_agent.packages.security.redaction import RedactionPurpose, json_parser, redact_text
from aidev_agent.packages.security.redaction.findings import Finding
from aidev_agent.packages.security.redaction.operations import _Scan, _text_parts, redact_derived_result
from aidev_agent.pydantic_models import SecurityRedactionSettings


@pytest.mark.parametrize("scalar", ["1", "-2.5", "true", "false", "null"])
def test_json_lines_accept_scalar_first_record(scalar):
    assert not json_parser.is_json_text(scalar)
    text = scalar + '\r\n  {"password":123,"n":1.00}\r\n'
    assert json_parser.is_json_text(text)
    assert redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT) == text.replace("123", '"[REDACTED:credential]"')


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [("report: ", " ok"), ("report summary\n", "\n"), ("```json\r\n", "\r\n```")],
)
def test_embedded_document_keeps_key_layout_and_escapes(prefix, suffix):
    doc = r'{"demo-id":1.00, "note":"[ } \"", "password":123, "password":456, "v":"demo-id"}'
    settings = SecurityRedactionSettings(known_sensitive_values="demo-id")
    text = prefix + doc + suffix
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT, settings=settings)
    expected = doc.replace("123", '"[REDACTED:credential]"').replace("456", '"[REDACTED:credential]"')
    assert output == prefix + expected.replace('"v":"demo-id"', '"v":"[REDACTED:registered_secret]"') + suffix
    assert redact_text(output, purpose=RedactionPurpose.MODEL_OUTPUT, settings=settings) == output


def test_multiple_fragments_and_surrounding_text_are_all_masked():
    text = 'password=first [INFO] [{"pwd":123}] then {"password":456} password=last'
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT)
    assert "first" not in output and "last" not in output
    docs = [json.loads(output[a:b]) for a, b in json_parser.iter_json_fragments(output)]
    assert docs == [[{"pwd": "[REDACTED:credential]"}], {"password": "[REDACTED:credential]"}]


def test_derived_value_from_mixed_text_keeps_destination_json_parseable():
    sources = [{"text": 'report: {"password":"temporary-ticket"}'}]
    data = {"stdout": 'summary\n{"ref":"temporary-ticket","ok":true}\n'}
    result = redact_derived_result(data, sources, settings=SecurityRedactionSettings())
    payload = json.loads(result["stdout"].splitlines()[1])
    assert payload["ref"].startswith("[REDACTED:") and payload["ok"] is True


def test_cross_fragment_secret_is_not_split_by_brackets():
    settings = SecurityRedactionSettings(known_sensitive_values="grant-[42]-issued")
    text = 'value=grant-[42]-issued status={"ok":true}'
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT, settings=settings)
    assert output == 'value=[REDACTED:registered_secret] status={"ok":true}'


def test_invalid_nested_container_does_not_rescan_each_opener():
    text = "report " + "[" * 2048 + "x" + "]" * 2048 + " end {}"
    with patch.object(json_parser, "_valid_json", wraps=json_parser._valid_json) as valid:
        assert list(json_parser.iter_json_fragments(text)) == [(len(text) - 2, len(text))]
        assert valid.call_count == 2


def test_pem_span_precedes_json_fragments_inside_it_without_losing_lines():
    pem = "-----BEGIN PRIVATE KEY-----\nA\n[42]\nB\n-----END PRIVATE KEY-----"
    text = pem + '\nreport: {"password":123}'
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT, preserve_line_breaks=True)
    assert output == '[REDACTED:private_key]\n\n\n\n\nreport: {"password":"[REDACTED:credential]"}'


def test_whole_registered_document_in_mixed_text_is_not_reinterpreted_as_a_container():
    settings = SecurityRedactionSettings(known_sensitive_values='["SampleOpaqueDoc"]')
    text = 'report: ["SampleOpaqueDoc"] next {"ok":true}'
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT, settings=settings)
    assert "SampleOpaqueDoc" not in output
    assert output == 'report: ["[REDACTED:registered_secret]"] next {"ok":true}'


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [("report [12 task: ", "]"), ("[the report: ", "]"), ("batch [1/3\nreport: ", ""), ("[2026-12-30 item: ", "]")],
)
def test_invalid_outer_text_retains_valid_embedded_documents(prefix, suffix):
    obj = r'{"pa\u0073sword":123,"ok":true,"label":"[ ] \" }"}'
    array = '[{"password":456}]'
    text = prefix + obj + " and " + array + suffix
    assert [text[a:b] for a, b in json_parser.iter_json_fragments(text)] == [obj, array]
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT)
    assert output == text.replace("123", '"[REDACTED:credential]"').replace("456", '"[REDACTED:credential]"')


def test_json_values_keep_original_spans_paths_and_sibling_scope():
    text = r'{"rows":[{"val\u0075e":"s\u00e9","name":"DB_PASSWORD"},{"pwd":"/srv/path","email":"a@b"}],"id":7,"id":8}'
    values = list(json_parser.iter_json_values(text))
    assert [(text[a:b], path, value) for a, b, path, value, _ in values] == [
        (r'"s\u00e9"', ("rows", "value"), "sé"),
        ('"DB_PASSWORD"', ("rows", "name"), "DB_PASSWORD"),
        ('"/srv/path"', ("rows", "pwd"), "/srv/path"),
        ('"a@b"', ("rows", "email"), "a@b"),
        ("7", ("id",), 7),
        ("8", ("id",), 8),
    ]
    assert values[0][-1] == {"value": "sé", "name": "DB_PASSWORD"}
    assert values[2][-1] == {"pwd": "/srv/path", "email": "a@b"}
    assert values[-1][-1] == {"rows": None, "id": 8}


def test_jsonl_paths_do_not_cross_arrays_or_lines():
    text = '1\r\n{"list":[[null],true,{"ID":7}]}\n{"ID":8,"extra":false}\n'
    assert [(path, value, fields) for _, _, path, value, fields in json_parser.iter_json_values(text)] == [
        ((), 1, {}),
        (("list",), None, {"list": None}),
        (("list",), True, {"list": None}),
        (("list", "ID"), 7, {"ID": 7}),
        (("ID",), 8, {"ID": 8, "extra": False}),
        (("extra",), False, {"ID": 8, "extra": False}),
    ]


def test_valid_nested_container_validation_work_is_bounded():
    doc = "[" * 400 + '{"ok":true}' + "]" * 400
    text = "report [12 task: " + doc + "]"
    with patch.object(json_parser, "_valid_json", wraps=json_parser._valid_json) as valid:
        assert [text[a:b] for a, b in json_parser.iter_json_fragments(text)] == [doc]
        assert sum(len(call.args[0]) for call in valid.call_args_list) < 4 * len(text)


@pytest.mark.parametrize("auth", ["demo-pass-42", {"token": "demo-pass-42"}, '{"token":"demo-pass-42"}'])
def test_inline_header_does_not_consume_document_or_following_header(auth):
    doc = json.dumps({"X-Bkapi-Authorization": auth, "rows": 7})
    text = f"report: {doc} done X-Bkapi-Authorization: demo-pass-19"
    output = redact_text(text, purpose=RedactionPurpose.MODEL_OUTPUT)
    assert "demo-pass" not in output
    assert " done X-Bkapi-Authorization: [REDACTED:" in output
    payload = json.loads(output.removeprefix("report: ").split(" done ")[0])
    assert payload["rows"] == 7 and "X-Bkapi-Authorization" in payload
    result = redact_derived_result({"ref": "demo-pass-42"}, [{"text": text}], settings=SecurityRedactionSettings())
    assert result["ref"] == "[REDACTED:credential]"


@pytest.mark.parametrize("header,value", [("Authorization", "Bearer demo-42"), ("X-API-Key", "demo-42")])
def test_json_authentication_header_switch_is_independent(header, value):
    doc = json.dumps({"headers": {header: value}, "password": "demo-73", "api_key": "demo-98"})
    settings = SecurityRedactionSettings(enable_redact_structured_fields=False)
    out = json.loads(redact_text(doc, settings=settings, purpose=RedactionPurpose.MODEL_OUTPUT))
    assert out == {"headers": {header: "[REDACTED:credential]"}, "password": "demo-73", "api_key": "demo-98"}
    settings.enable_redact_authorization_headers = False
    assert redact_text(doc, settings=settings, purpose=RedactionPurpose.MODEL_OUTPUT) == doc


@pytest.mark.parametrize("apply_masks,collect,count", [(True, False, 1), (False, True, 0), (True, True, 2)])
def test_serialized_secret_tracks_outer_and_inner_values_independently(apply_masks, collect, count):
    doc = '{"value":"demo-ticket-742","id":"account-842","limit":17,"nullable":null}'
    scan = _Scan(
        SecurityRedactionSettings(known_sensitive_values=""),
        apply_masks=apply_masks,
        collect=set() if collect else None,
    )
    assert scan.payload({"password": doc}) == {"password": "[REDACTED:credential]" if apply_masks else doc}
    assert scan.collect == ({doc, "demo-ticket-742"} if collect else None)
    assert scan.count == count
    assert scan.hits == ({"assignment.password": count} if count else {})
    assert scan.changed is apply_masks


def test_whole_field_match_wins_over_exact_match_and_later_offsets_are_local():
    text = "ab [1] cd [2] ef"
    left = Finding(0, 2, "left", "credential", "medium", 1)
    exact = Finding(3, 6, "registered", "registered_secret", "exact", 2)
    field = Finding(3, 6, "field", "credential", "medium", 1)
    right = Finding(14, 16, "right", "credential", "medium", 1)
    raw = [right, exact, left, field]
    assert list(_text_parts(text, raw)) == [
        ("ab [1] cd ", [left, exact, field], ""),
        ("[2]", None, ""),
        (" ef", [Finding(1, 3, "right", "credential", "medium", 1)], ""),
    ]
    assert raw == [right, exact, left, field]
    assert list(_text_parts(text[:6], [exact, left, field])) == [(text[:6], [exact, left, field], "")]


def test_left_overlap_keeps_following_header_in_plain_text():
    text = "a [1] [2] [3]"
    left = Finding(1, 3, "left", "credential", "medium", 70)
    header = Finding(3, 7, "headers", "authorization_header", "high", 90)
    # 第一个片段已经被左侧命中阻断，内部的行头仍属于正文，并跨进第二个片段。
    assert list(_text_parts(text, [header, left])) == [
        ("a [1] [2] ", [left, header], ""),
        ("[3]", None, ""),
    ]


def test_right_overlap_keeps_header_rescan_across_next_fragment():
    text = "a [1] [2] done X-API-Key: demo"
    header = Finding(3, len(text), "headers", "authorization_header", "high", 90)
    right = Finding(3, 6, "right", "credential", "medium", 70)
    prefix, doc, tail = _text_parts(text, [right, header])
    assert prefix == ("a [1] ", [right, header], "")
    assert doc == ("[2]", None, "")
    part, hits, _ = tail
    assert [(hit.kind, part[hit.start : hit.end]) for hit in hits] == [("authorization_header", "demo")]


@pytest.mark.parametrize("registered", [True, False])
def test_exact_document_match_overrides_metadata_only_for_registered_value(registered):
    doc = '{"id":1.00}'
    settings = SecurityRedactionSettings(known_sensitive_values=doc if registered else "")
    scan = _Scan(settings, collect=set())
    output = scan.payload({"password": doc})
    assert scan.collect == ({doc, "1.00"} if registered else {doc})
    assert output["password"] == ("[REDACTED:registered_secret]" if registered else "[REDACTED:credential]")

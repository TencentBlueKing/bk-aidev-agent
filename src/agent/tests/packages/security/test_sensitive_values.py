"""PTC 保持子调用原值，模型侧应识别常见的数值变换及中英文回显。"""

import json

import pytest

from aidev_agent.packages.security.redaction.operations import RedactionScope
from aidev_agent.pydantic_models import SecurityRedactionSettings


@pytest.mark.parametrize(("password", "converted"), [("9038", 9038), ("013078", 13078), ("913078", 913078.0)])
def test_numeric_password_survives_conversion_but_unrelated_counts_keep_type(password, converted):
    scope = RedactionScope(SecurityRedactionSettings())
    source = {"password": password}
    count = converted if converted < 100000 else 42
    metadata = {"count": count, "rows": [count], "page_size": count}
    data = {"alias": converted, "stdout": f"凭据{converted}已使用。", **metadata}
    result = scope({"result": data, "serialized": json.dumps(data)}, [source])
    masked = result["result"]
    assert json.loads(result["serialized"]) == masked
    assert masked.pop("alias").startswith("[REDACTED:")
    assert str(converted) not in masked.pop("stdout")
    assert masked == metadata and source == {"password": password}


@pytest.mark.parametrize("value", ["9038", "abc42", "Pass!", "Production"])
def test_short_credentials_use_sentence_boundaries(value):
    scope = RedactionScope(SecurityRedactionSettings())
    result = {"stdout": f"值为{value}请核对。 Response {value}. Next: {value}."}
    out = scope(result, [{"password": value}])
    assert value not in out["stdout"] and out["stdout"].count("[REDACTED:") == 3
    assert out["stdout"].endswith("].")


def test_filenames_identifiers_and_versions_keep_their_original_values():
    scope = RedactionScope(SecurityRedactionSettings())
    files = ["ProductionReport.csv", "Production.csv", "Report.csv", "prod-orders.csv", "v1.0", "190380"]
    source = {"password": ["Production", "Report", "prod", "1", "9038", "Grant42"]}
    out = scope({"files": files, "summary": "prefixGrant42Suffix", "rows": [1]}, [source])
    assert out["files"] == files and out["rows"] == [1]
    assert "Grant42" not in out["summary"]


def test_short_string_password_does_not_promote_ordinary_numbers():
    scope = RedactionScope(SecurityRedactionSettings())
    result = {"numbers": [0, 1, 12, 123], "files": ["v1.0", "prod-123", "report_12.csv"]}
    assert scope(result, [{"password": ["0", "1", "12", "123"]}]) == result


@pytest.mark.parametrize(("password", "alias"), [("913078", 913078), ("913078", 913078.0), ("000001", "000001")])
def test_full_length_pin_remains_protected_in_metadata(password, alias):
    scope = RedactionScope(SecurityRedactionSettings())
    out = scope({"id": alias, "stdout": f"count={alias}", "limit": 1}, [{"password": password}])
    assert out["id"].startswith("[REDACTED:")
    assert out["stdout"] == "count=[REDACTED:registered_secret]"
    assert out["limit"] == 1

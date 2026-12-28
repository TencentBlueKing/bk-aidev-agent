"""凭据对象的值、元数据、分页游标和工作目录应在不同输入格式下一致。"""

import ast
import inspect
import json

import pytest

from aidev_agent.packages.security.redaction import detectors, fields, values
from aidev_agent.packages.security.redaction.operations import redact_derived_result, redact_payload, redact_text
from aidev_agent.packages.security.redaction.policy import RedactionPurpose
from aidev_agent.pydantic_models import SecurityRedactionSettings

_MASK = "[REDACTED:credential]"


def _model_output(obj, settings=None):
    payload = redact_payload(obj, purpose=RedactionPurpose.MODEL_OUTPUT, settings=settings)
    text = redact_text(json.dumps(obj), purpose=RedactionPurpose.MODEL_OUTPUT, settings=settings)
    assert json.loads(text) == payload
    return payload


@pytest.mark.parametrize("key", ["access_token", "apiKey", "download_key", "downloadTicket", "secret", "credentials"])
def test_nested_credential_protects_values_only(key):
    meta = {"user": "alice", "scope": "read", "expires_in": 3600, "retry_count": 0, "enabled": True}
    wrapped = {**meta, "value": "ticket-42", "v": "ticket-47"}
    obj = {key: [wrapped], "report": wrapped}
    expected = {**meta, "value": _MASK, "v": _MASK}
    assert _model_output(obj) == {key: [expected], "report": wrapped}
    assert _model_output(obj, SecurityRedactionSettings(enable_redact_structured_fields=False)) == obj


def test_password_metadata_retains_types_and_unknown_entries_remain_protected():
    meta = {
        "last_rotated": "yesterday",
        "expiresIn": 400,
        "retry_count": 3,
        "has_password": False,
        "rotation_interval": 30,
        "rotation_days": 90,
        "history_limit": 12,
        "min_age": 1,
        "max_age": 30,
        "must_change_password": True,
        "must_change": True,
        "historyEnabled": False,
        "lastchangedat": "yesterday",
    }
    obj = {"user_password": {**meta, "value": "demo", "region_a": "demo2", "policy": {"min_length": 12}}}
    assert _model_output(obj)["user_password"] == {
        **meta,
        "value": _MASK,
        "region_a": _MASK,
        "policy": {"min_length": 12},
    }


@pytest.mark.parametrize(
    "name", ["account", "accountId", "account_name", "login_name", "username", "USER", "email", "phone"]
)
def test_pwd_in_account_context_is_a_password(name):
    login = {name: "alice", "pwd": "/demo/Ab9X"}
    assert _model_output([login, {"pwd": "/srv/work"}]) == [{name: "alice", "pwd": _MASK}, {"pwd": "/srv/work"}]
    assert "/demo/Ab9X" not in redact_text(f"{name}=alice pwd=/demo/Ab9X")
    assert "/demo/Ab9X" not in redact_text(f"pwd=/demo/Ab9X {name}=alice")


def test_shell_working_directory_and_login_are_distinct():
    env = {"USER": "alice", "PWD": "/srv/work"}
    text = "USER=alice PWD=/srv/work"
    assert _model_output(env) == env
    assert redact_text(text) == text
    assert _model_output({"account": {"PWD": "/srv/key"}})["account"]["PWD"] == _MASK


@pytest.mark.parametrize(
    "key",
    [
        "NextToken",
        "prev_token",
        "pagination_token",
        "cursorToken",
        "previousPageToken",
        "paging_token",
        "next_cursor_token",
    ],
)
def test_cursor_field_still_checks_registered_values(key):
    value = "ticket-42"
    settings = SecurityRedactionSettings(known_sensitive_values=value)
    obj = {key: value, "next_access_token": value}
    assert _model_output(obj) == {key: value, "next_access_token": _MASK}
    assert redact_text(f"{key}={value}") == f"{key}={value}"
    assert value not in redact_text(json.dumps(obj), settings=settings)
    assert value not in redact_payload(obj, settings=settings)[key]


@pytest.mark.parametrize("name", ["has_download_key", "dbHasDownloadTicket", "hasPrivateKey", "has_api_token"])
def test_state_field_recognized_by_name_and_value(name):
    sample = {name: False}
    assert _model_output(sample) == sample
    assert redact_text(f"{name}=1") == f"{name}=1"
    assert _model_output({name: "demo-42"}) == {name: _MASK}


def test_wrapped_ticket_and_environment_values_keep_business_metadata():
    env = [{"name": "DB_PASSWORD", "value": "abc-123"}, {"name": "PORT", "value": "8080"}]
    obj = {"download_key": {"data": {"payload": {"value": "ticket-42", "expires_in": 60}}}, "env": env}
    assert _model_output(obj) == {
        "download_key": {"data": {"payload": {"value": _MASK, "expires_in": 60}}},
        "env": [{"name": "DB_PASSWORD", "value": _MASK}, env[1]],
    }


def test_authorization_business_object_and_header_have_different_semantics():
    auth = {"roles": ["reader"], "enabled": True, "token": "demo-42"}
    obj = {"authorization": auth, "headers": {"Authorization": {"custom": "demo-47"}}}
    assert _model_output(obj) == {
        "authorization": {**auth, "token": _MASK},
        "headers": {"Authorization": {"custom": _MASK}},
    }


def test_cookie_names_identify_values_in_mapping_and_pair():
    obj = [
        {"cookies": {"sessionid": "demo-42", "language": "en"}},
        {"cookies": [{"name": "sessionid", "value": "demo-42"}]},
    ]
    assert _model_output(obj) == [
        {"cookies": {"sessionid": "[REDACTED:cookie]", "language": "en"}},
        {"cookies": [{"name": "sessionid", "value": "[REDACTED:cookie]"}]},
    ]
    assert _model_output(obj, SecurityRedactionSettings(enable_redact_cookies=False)) == obj


def test_download_ticket_keeps_unrelated_issue_number():
    obj = {"download": {"ticket": "grant-42", "expires_in": 30}, "ticket": "issue-42"}
    assert _model_output(obj) == {"download": {"ticket": _MASK, "expires_in": 30}, "ticket": "issue-42"}


def test_password_rules_keep_types_and_arbitrary_region_secrets_stay_private():
    policy = {"is_valid": False, "disabled": True, "min_length": 8, "maxLength": 32}
    sample = {"password": {**policy, "policy": policy, "region_a": "unit-password-42"}}
    assert _model_output(sample) == {"password": {**policy, "policy": policy, "region_a": _MASK}}


def _assert_model_and_ptc_output(obj, expected, secret):
    """同一来源由模型直接读取或经 PTC 提取后返回，均须保持无关业务值及结构。"""
    encoded = json.dumps(obj)
    assert _model_output(obj) == expected
    for prefix, suffix in [("1\n", "\nfalse"), ("report: ", " done")]:
        output = redact_text(prefix + encoded + suffix, purpose=RedactionPurpose.MODEL_OUTPUT)
        assert output.startswith(prefix) and output.endswith(suffix)
        assert json.loads(output[len(prefix) : -len(suffix)]) == expected
    for source in (obj, encoded):
        result = {"ref": secret, "report": {"rows": 1, "enabled": True}}
        masked = redact_derived_result(result, [{"value": source}], settings=SecurityRedactionSettings())
        assert _model_output(masked) == {**result, "ref": _MASK}
    assert json.dumps(obj) == encoded


@pytest.mark.parametrize("label", ["account", "user"])
@pytest.mark.parametrize("array", [False, True])
def test_login_object_protects_pwd_even_when_password_looks_like_a_directory(label, array):
    secret = "/demo/Pass9"
    login = {"pwd": [secret] if array else secret, label: {"id": "alice"}}
    workdir = {"pwd": "/srv/work"}
    expected = {**login, "pwd": [_MASK] if array else _MASK}
    _assert_model_and_ptc_output([login, workdir], [expected, workdir], secret)


@pytest.mark.parametrize("label", ["name", "key"])
@pytest.mark.parametrize("label_first", [False, True])
@pytest.mark.parametrize(
    "value,expected",
    [
        (["demo-pass-42"], [_MASK]),
        ({"data": "demo-pass-42", "expires_in": 60}, {"data": _MASK, "expires_in": 60}),
    ],
)
def test_environment_label_protects_value_containers_in_either_order(label, label_first, value, expected):
    control = {label: "REPORT", "value": {"data": "summary", "enabled": True}}
    pair = {label: "DB_PASSWORD", "value": value} if label_first else {"value": value, label: "DB_PASSWORD"}
    _assert_model_and_ptc_output([pair, control], [{**pair, "value": expected}, control], "demo-pass-42")


def test_ptc_integer_credential_keeps_pagination_and_item_identifiers():
    page = {"limit": 1, "offset": 1, "count": 1, "items": [{"id": 1}]}
    for source in ({"password": 1}, '{"password":1}'):
        result = {"ref": 1, "page": page}
        masked = redact_derived_result(result, [{"value": source}], settings=SecurityRedactionSettings())
        assert _model_output(masked) == {"ref": _MASK, "page": page}


@pytest.mark.parametrize("alias", ["password1", "password2", "pwd_2", "passwordConfirm", "passwd_confirmation"])
def test_password_confirmation_is_a_credential_but_policy_fields_remain_visible(alias):
    obj = {alias: "Example-42", "password_policy": "strong", "password_length": 10}
    _assert_model_and_ptc_output(obj, {**obj, alias: _MASK}, obj[alias])
    assert "Example-42" not in redact_text(f"{alias}=Example-42", purpose=RedactionPurpose.MODEL_OUTPUT)


@pytest.mark.parametrize(("module", "allowed"), [(fields, {"utils"}), (values, {"fields", "findings"})])
def test_field_and_value_dependencies(module, allowed):
    """字段语义与已知值匹配可以独立于检测器和安全配置使用。"""
    imports = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "").startswith("aidev_agent"):
                if node.module:
                    imports.add(node.module.rsplit(".", 1)[-1])
                else:
                    imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            imports.update(
                alias.name.rsplit(".", 1)[-1] for alias in node.names if alias.name.startswith("aidev_agent")
            )
    assert imports <= allowed


def test_assignment_detector_shares_field_rules():
    """旧调用入口与结构化路径共用同一份字段规则。"""
    detector = detectors.AssignmentDetector
    assert detector._STRICT_FIELD_NAMES is fields.STRICT_FIELD_NAMES
    assert detector._NORMALIZED_STRICT is fields.NORMALIZED_STRICT
    assert detector._AMBIGUOUS_SUFFIXES is fields.AMBIGUOUS_SUFFIXES
    assert detector.is_login_field is fields.is_login_field
    assert detector.is_password_field is fields.is_password_field
    assert detector.is_credential_container is fields.is_credential_container
    assert detector.is_state_field is fields.is_state_field


@pytest.mark.parametrize("cookies", [True, False])
def test_structured_field_switches_are_independent(cookies):
    settings = SecurityRedactionSettings(
        enable_redact_structured_fields=False,
        enable_redact_cookies=cookies,
        enable_redact_authorization_headers=not cookies,
        known_sensitive_values="",
    )
    data = {
        "cookies": [{"name": "sessionid", "value": "sample-cookie-473"}],
        "headers": {"Authorization": "Bearer sample-header-731"},
        "password": "sample-pass-953",
    }
    result = _model_output(data, settings)
    assert result["cookies"][0]["value"] == ("[REDACTED:cookie]" if cookies else "sample-cookie-473")
    assert result["headers"]["Authorization"] == ("Bearer sample-header-731" if cookies else _MASK)
    assert result["password"] == data["password"]


@pytest.mark.parametrize("cookies", [True, False])
def test_cookie_fields_take_precedence_over_structured_fields(cookies):
    settings = SecurityRedactionSettings(enable_redact_cookies=cookies, enable_redact_structured_fields=True)
    data = {
        "cookies": [{"name": [], "key": "sessionid", "value": "demo-cookie-42"}, {"token": "demo-43"}],
        "token": "demo-44",
    }
    result = _model_output(data, settings)
    assert result["cookies"][0]["value"] == ("[REDACTED:cookie]" if cookies else "demo-cookie-42")
    assert result["cookies"][1]["token"] == ("[REDACTED:cookie]" if cookies else "demo-43")
    assert result["token"] == _MASK


@pytest.mark.parametrize("headers", [True, False])
def test_header_and_structured_rules_agree_on_variable_references(headers):
    settings = SecurityRedactionSettings(
        enable_redact_authorization_headers=headers,
        enable_redact_structured_fields=True,
    )
    data = {"X-API-Key": "$DB_KEY", "x-api-key": "$1bad"}
    assert _model_output(data, settings) == {"X-API-Key": "$DB_KEY", "x-api-key": _MASK}

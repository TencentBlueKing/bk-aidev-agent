# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema>=4.18,<5"]
# ///
"""用助手部署的目录验证模型输出，将界面作为 Markdown 文本发送或持久化。"""

import argparse
import json
import math
import re
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError, validators


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def utf16_length(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# Zod 与浏览器按 UTF-16 码元检查字符串长度，Python 的 len 按 Unicode 码点计数。
def check_max_length(validator, limit, value, schema):
    if isinstance(value, str) and utf16_length(value) > limit:
        yield ValidationError(f"字符串超过 {limit} 个 UTF-16 码元")


def check_min_length(validator, limit, value, schema):
    if isinstance(value, str) and utf16_length(value) < limit:
        yield ValidationError(f"字符串少于 {limit} 个 UTF-16 码元")


SpecValidator = validators.extend(Draft202012Validator, {"maxLength": check_max_length, "minLength": check_min_length})


def check_budget(value):
    count = size = 0
    stack = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        count += 1
        if isinstance(node, dict):
            size += sum(utf16_length(key) for key in node)
            stack.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)
        elif isinstance(node, str):
            size += utf16_length(node)
        elif isinstance(node, (float, int)) and not math.isfinite(node):
            raise ValueError("JSON 数值必须有限")
        if count + len(stack) > 16384 or size > 131072 or depth > 32:
            raise ValueError("spec 超出数据量或嵌套深度上限")


def resolved_fields(fields, state):
    values = {}
    for key, value in fields.items():
        path = value.get("$state", value.get("$bindState")) if isinstance(value, dict) else None
        if path is not None:
            value = state
            # Schema 已检查指针语法、表达式位置与保留键。
            for token in path[1:].split("/"):
                token = token.replace("~1", "/").replace("~0", "~")
                if isinstance(value, dict) and token in value:
                    value = value[token]
                elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", token) and int(token) < len(value):
                    value = value[int(token)]
                else:
                    raise ValueError(f"状态引用未指向已初始化字段：{path}")
        values[key] = value
    return values


def validate_output(spec, schema, catalog):
    check_budget(spec)
    SpecValidator(schema).validate(spec)
    state = spec.get("state", {})
    elements = spec["elements"]
    if len(elements) > 128:
        raise ValueError("界面超过 128 个元素")
    seen = set()
    todo = [(spec["root"], 1)]
    while todo:
        node_id, depth = todo.pop()
        if node_id in seen or node_id not in elements or depth > 24:
            raise ValueError(f"无效的子节点引用或树深度：{node_id}")
        seen.add(node_id)
        node = elements[node_id]
        props = resolved_fields(node["props"], state)
        check_budget(props)
        SpecValidator(catalog["components"][node["type"]]["props"]).validate(props)
        for binding in node.get("on", {}).values():
            params = binding["params"]
            resolved_fields(params, state)  # 动态参数可以是尚未完成的输入，只在用户执行动作时验证其值。
            if not any(isinstance(v, dict) and "$state" in v for v in params.values()):
                SpecValidator(catalog["actions"][binding["action"]]["params"]).validate(params)
        children = list(node["children"])
        for slot in node.get("slots", {}).values():
            children.extend(slot)
        todo.extend((child, depth + 1) for child in children)
    if len(seen) != len(elements):
        raise ValueError("界面包含游离元素")


def assistant_markdown(spec):
    return "\n".join(["```generative_ui", json.dumps(spec, ensure_ascii=False), "```"])


if __name__ == "__main__":
    sample = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", choices=["prompt", "markdown", "history"])
    parser.add_argument("--spec", type=Path, default=sample / "alarm-spec.json", help="模型输出的界面 JSON 文件")
    parser.add_argument("--text", default="", help="写入消息的业务说明，复制和引用保留这段正文")
    parser.add_argument("--contract-dir", type=Path, default=sample.parent.parent / "dist/monitor-agent", help="当前助手部署的契约目录")
    parser.add_argument("--message-id", default="reply-1", help="历史记录中的 Assistant 消息 ID")
    args = parser.parse_args()
    try:
        if args.output == "prompt":
            print((args.contract_dir / "prompt.md").read_text(encoding="utf-8"))
            raise SystemExit(0)
        spec = load_json(args.spec)
        validate_output(spec, load_json(args.contract_dir / "spec.schema.json"), load_json(args.contract_dir / "catalog.json"))
    except ValidationError as error:
        parser.exit(1, f"{error.json_path}: {error.message}\n")
    except (OSError, ValueError, OverflowError, RecursionError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    content = "\n\n".join(part for part in (args.text, assistant_markdown(spec)) if part)
    if args.output == "markdown":
        print(content)
    else:
        print(json.dumps({
            "id": args.message_id, "message_id": args.message_id, "role": "assistant",
            "content": content, "status": "complete",
        }, ensure_ascii=False, indent=2))

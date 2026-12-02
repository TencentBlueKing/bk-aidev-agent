# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema>=4.18,<5"]
# ///
"""选择本轮 Agent 契约，验证模型输出，并生成 SSE 或历史记录。"""

import argparse
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def select_contract(request, directories):
    capability = request.get("execute_kwargs", {}).get("generative_ui", {})
    for directory in directories:
        catalog = load_json(directory / "catalog.json")
        if (catalog["id"], catalog["version"]) == (capability.get("catalog_id"), capability.get("catalog_version")):
            return directory
    raise ValueError("当前请求没有匹配的目录，业务 Agent 应返回文字回答")


def validate_output(card, schema):
    Draft202012Validator(schema).validate(card)
    elements = card["spec"]["elements"]
    if len(elements) > 128:
        raise ValueError("卡片超过 128 个元素")
    seen = set()
    todo = [(card["spec"]["root"], 1)]
    while todo:
        node_id, depth = todo.pop()
        if node_id in seen or node_id not in elements or depth > 24:
            raise ValueError(f"无效的子节点引用或树深度：{node_id}")
        seen.add(node_id)
        node = elements[node_id]
        children = list(node["children"])
        for slot in node.get("slots", {}).values():
            children.extend(slot)
        todo.extend((child, depth + 1) for child in children)
    if len(seen) != len(elements):
        raise ValueError("卡片包含游离元素")

def snapshot(card, message_id):
    return {
        "type": "ACTIVITY_SNAPSHOT",
        "messageId": message_id,
        "activityType": "generative_ui",
        "content": card,
        "replace": True,
    }


def history(card, message_id):
    return {
        "id": message_id,
        "message_id": message_id,
        "role": "activity",
        "activity_type": "generative_ui",
        "status": "complete",
        "content": card,
    }


if __name__ == "__main__":
    sample = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", choices=["prompt", "sse", "history"])
    parser.add_argument("--request", type=Path, help="含 execute_kwargs 的实际 chat_completion 请求 JSON")
    parser.add_argument("--card", type=Path, default=sample / "alarm-card.json", help="模型输出的 envelope 文件")
    parser.add_argument("--contract-dir", action="append", type=Path, help="可信的契约产物目录，可重复指定")
    parser.add_argument("--message-id", default="alarm-view-1", help="服务端为本卡片分配的稳定消息 ID")
    args = parser.parse_args()
    try:
        request = load_json(args.request) if args.request else {
            "execute_kwargs": {"generative_ui": {"catalog_id": "monitor", "catalog_version": "1.0.0"}}
        }
        directory = select_contract(request, args.contract_dir or [sample.parent.parent / "dist/monitor-agent/ag-ui"])
        if args.output == "prompt":
            print((directory / "prompt.md").read_text(encoding="utf-8"))
            raise SystemExit(0)
        card = load_json(args.card)
        validate_output(card, load_json(directory / "card.schema.json"))
    except ValidationError as error:
        parser.exit(1, f"{error.json_path}: {error.message}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    if args.output == "sse":
        print("data: " + json.dumps(snapshot(card, args.message_id), ensure_ascii=False) + "\n")
    else:
        print(json.dumps(history(card, args.message_id), ensure_ascii=False, indent=2))

# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema>=4.18,<5"]
# ///
"""用助手部署的目录验证模型输出，将卡片作为 Markdown 文本发送或持久化。"""

import argparse
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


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


def assistant_markdown(card):
    return "\n".join(["```generative_ui", json.dumps(card, ensure_ascii=False), "```"])


if __name__ == "__main__":
    sample = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", choices=["prompt", "markdown", "history"])
    parser.add_argument("--card", type=Path, default=sample / "alarm-card.json", help="模型输出的卡片 JSON 文件")
    parser.add_argument("--contract-dir", type=Path, default=sample.parent.parent / "dist/monitor-agent", help="当前助手部署的契约目录")
    parser.add_argument("--message-id", default="reply-1", help="历史记录中的 Assistant 消息 ID")
    args = parser.parse_args()
    try:
        if args.output == "prompt":
            print((args.contract_dir / "prompt.md").read_text(encoding="utf-8"))
            raise SystemExit(0)
        card = load_json(args.card)
        validate_output(card, load_json(args.contract_dir / "card.schema.json"))
    except ValidationError as error:
        parser.exit(1, f"{error.json_path}: {error.message}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    content = assistant_markdown(card)
    if args.output == "markdown":
        print(content)
    else:
        print(json.dumps({
            "id": args.message_id, "message_id": args.message_id, "role": "assistant",
            "content": content, "status": "complete",
        }, ensure_ascii=False, indent=2))

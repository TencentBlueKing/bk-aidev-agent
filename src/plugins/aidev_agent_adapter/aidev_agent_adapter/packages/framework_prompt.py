"""只在本地活跃轮次上下文中传递框架提示词，不写入共享配置或历史。"""

from pathlib import Path

from opentelemetry import context

FRAMEWORK_PROMPT = context.create_key("aidev.framework_prompt")
DEFAULT_PROMPT = "当前会话文件目录为 {session_dir}。"


def prompt_context(settings, snapshot, directory: Path) -> context.Context:
    template = snapshot.framework_system_prompt or DEFAULT_PROMPT
    prompt = ""
    if settings.include_prompt:
        if settings.mounted_storage:
            prompt = template.replace("{session_dir}", str(directory))
        else:
            prompt = "\n".join(line for line in template.splitlines() if "{session_dir}" not in line)
    return context.set_value(FRAMEWORK_PROMPT, prompt.strip())


def apply_framework_prompt(messages: object, parent: context.Context) -> None:
    prompt = context.get_value(FRAMEWORK_PROMPT, parent)
    if not prompt or not isinstance(messages, list) or not messages:
        return
    first = messages[0]
    if isinstance(first, dict) and first.get("role") in ("system", "developer"):
        content = first.get("content")
        if isinstance(content, str):
            messages[0] = {**first, "content": prompt + "\n\n" + content}
            return
        if isinstance(content, list):
            messages[0] = {**first, "content": [{"type": "text", "text": prompt}, *content]}
            return
    messages.insert(0, {"role": "system", "content": prompt})

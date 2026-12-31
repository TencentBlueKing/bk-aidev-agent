"""在框架计算资源哈希之前，将 remote 的 OpenAPI 通配入口替换为精确资源。"""

from copy import deepcopy
from pathlib import Path

import yaml
from bk_plugin_framework.services.bpf_service.management.commands.sync_apigateway_if_changed import (
    Command as FrameworkCommand,
)
from django.conf import settings
from django.template import Context, Engine


class Command(FrameworkCommand):
    def _copy_support_files_resources(self):
        super()._copy_support_files_resources()
        target = Path(settings.BASE_DIR) / "resources.yaml"
        template = Engine().from_string(target.read_text(encoding="utf-8"))
        resources = yaml.safe_load(template.render(Context({"settings": settings}, autoescape=False)))
        paths = resources["paths"]
        prefix = "/bk_plugin/openapi/"
        default = paths.pop(prefix)["x-bk-apigateway-method-any"]
        for name, method, operation_id, summary in (
            ("chat_completion", "post", "openapi_chat_completion", "智能体对话"),
            ("llms", "get", "openapi_llms", "模型列表"),
            ("session/{code}/pv_files/upload", "post", "openapi_pv_upload", "上传会话文件"),
            ("session/{code}/pv_files", "get", "openapi_pv_list", "列出会话文件"),
            ("session/{code}/pv_files", "delete", "openapi_pv_delete", "删除会话文件"),
            ("user_operation", "post", "openapi_user_operation", "用户操作"),
            ("abilities", "get", "openapi_abilities", "版本探测"),
            ("abilities/flush", "get", "openapi_abilities_flush_get", "刷新缓存"),
            ("abilities/flush", "post", "openapi_abilities_flush_post", "刷新缓存"),
        ):
            suffix = f"agent/{name}/"
            operation = deepcopy(default)
            operation.update(operationId=operation_id, summary=summary, description=summary)
            if "{code}" in name:
                operation["parameters"] = [
                    {"in": "path", "name": "code", "required": True, "schema": {"type": "string"}}
                ]
            if name.endswith("/upload"):
                operation["requestBody"] = {
                    "required": True,
                    "content": {
                        "multipart/form-data": {
                            "schema": {
                                "type": "object",
                                "required": ["files"],
                                "properties": {
                                    "files": {"type": "array", "items": {"type": "string", "format": "binary"}}
                                },
                            }
                        }
                    },
                }
            config = operation["x-bk-apigateway-resource"]
            config["matchSubpath"] = False
            config["authConfig"].update(appVerifiedRequired=True, userVerifiedRequired=False)
            backend = config["backend"]
            backend.update(method=method, path=backend["path"] + suffix, matchSubpath=False)
            paths.setdefault(prefix + suffix, {})[method] = operation
        target.write_text(yaml.safe_dump(resources, allow_unicode=True, sort_keys=False), encoding="utf-8")

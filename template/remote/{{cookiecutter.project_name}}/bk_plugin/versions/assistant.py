# -*- coding: utf-8 -*-
"""第三方框架智能体蓝鲸插件入口：同步调用 Channel Gateway APIGW 正式会话接口。"""

import re
import uuid
from typing import Any

from aidev_bkplugin.services.agent_config import AgentConfigFetcher
from bk_plugin_framework.kit import Context, ContextRequire, Field, FormModel, InputsModel, OutputsModel, Plugin
from bkoauth.client import oauth_client
from django.conf import settings

from bk_plugin.services.channel_gateway import ChannelGatewayServingClient

_SAFE_SESSION_CODE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class AssistantInputs(InputsModel):
    input: str | None = Field(default=None, title="input")
    session_code: str | None = Field(default=None, title="session_code")
    execute_kwargs: dict[str, Any] | None = Field(default=None, title="execute_kwargs")


class AssistantOutputs(OutputsModel):
    output: str = Field(default="", title="output")
    input: str = Field(default="", title="input")
    session_code: str = Field(default="", title="session_code")


class AssistantContextInputs(ContextRequire):
    executor: str = Field(title="任务执行人")


class Assistant(Plugin):
    class Meta:
        version = "1.0.0assistant"
        desc = "第三方框架智能体薄壳插件入口（直连 Channel Gateway）"

    class Inputs(AssistantInputs):
        pass

    class ContextInputs(AssistantContextInputs):
        pass

    class InputsForm(FormModel):
        input = {
            "ui:component": {
                "name": "bk-input",
                "props": {"type": "string", "placeholder": "本轮提问内容"},
            }
        }
        session_code = {
            "ui:component": {
                "name": "bk-input",
                "props": {"type": "string", "placeholder": "会话 ID，多轮续聊时填写"},
            }
        }

    class Outputs(AssistantOutputs):
        pass

    def execute(self, inputs: Inputs, context: Context):
        text = (inputs.input or "").strip()
        if not text:
            raise ValueError("input 不能为空")
        executor = str(context.get("executor") or "").strip()
        if not executor:
            raise PermissionError("执行人不能为空")
        agent_info = AgentConfigFetcher.get_info(username=executor)
        if not isinstance(agent_info, dict) or not agent_info.get("allowed_access", False):
            raise PermissionError(f"用户 {executor} 没有使用此智能体的权限")
        token_obj = oauth_client.get_access_token_by_user(executor)
        access_token = getattr(token_obj, "access_token", "") if token_obj else ""
        if not access_token:
            raise PermissionError(f"无法获取执行人 {executor} 的 access_token")

        raw_session_code = (inputs.session_code or "").strip()
        if raw_session_code and (not _SAFE_SESSION_CODE_RE.fullmatch(raw_session_code) or ".." in raw_session_code):
            raise ValueError("session_code 格式非法")
        session_code = raw_session_code or f"session_{uuid.uuid4().hex}"
        execute_kwargs = inputs.execute_kwargs or {}
        version = str(execute_kwargs.get("version") or "").strip()

        tenant_id = str(context.get("tenant_id") or getattr(settings, "DEFAULT_TENANT_ID", "") or "").strip()

        client = ChannelGatewayServingClient()
        result = client.invoke_serving(
            session_code=session_code,
            run_id=uuid.uuid4().hex,
            text=text,
            access_token=access_token,
            version=version,
            tenant_id=tenant_id,
            username=executor,
        )
        context.outputs["output"] = result["output"]
        context.outputs["input"] = text
        context.outputs["session_code"] = session_code

"""Deliver input to the active session producer without creating a Chat task."""

from aidev_agent.enums import ReasoningEffort
from aidev_agent.services.messages_handler.control import MAX_CONTENT, ControlInputError
from aidev_agent.services.messages_handler.factory import message_handler_factory
from rest_framework import serializers
from rest_framework.views import Response

from aidev_bkplugin.services.llm import LLMService
from aidev_bkplugin.views.base import PluginViewSet, logger


class SteerExecutionSerializer(serializers.Serializer):
    stream = serializers.BooleanField(default=True)
    stream_mode = serializers.ChoiceField(choices=["steer", "start"], default="steer")
    persist_input = serializers.BooleanField(default=True)

    def validate(self, data):
        if not data["stream"] or not data["persist_input"]:
            raise serializers.ValidationError("chat_steer requires stream=true and persist_input=true")
        return data


class ChatSteerSerializer(serializers.Serializer):
    session_code = serializers.CharField(max_length=255)
    message_id = serializers.CharField(max_length=128)
    input = serializers.CharField(max_length=MAX_CONTENT, trim_whitespace=False)
    model = serializers.CharField(required=False, allow_blank=True, max_length=255)
    reasoning_effort = serializers.ChoiceField(
        choices=[effort.value for effort in ReasoningEffort], required=False, allow_null=True
    )
    execute_kwargs = SteerExecutionSerializer(required=False, default=dict)

    def validate_input(self, value):
        if not value.strip():
            raise serializers.ValidationError("input must not be blank")
        return value


class ChatSteerViewSet(PluginViewSet):
    def create(self, request):
        serializer = ChatSteerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        session_code = data["session_code"]
        # Use request-scoped credentials before accessing any shared control channel.
        self.client.api.retrieve_chat_session(
            path_params={"session_code": session_code}, headers={"X-BKAIDEV-USER": self.get_username()}
        )
        configuration = {}
        if data.get("model"):
            model = LLMService.get_llm(
                username=self.get_username(), llm_code=data["model"], resource_manager=self.get_resource_manager()
            )
            if model is None:
                raise serializers.ValidationError({"model": "模型不在当前空间可用模型列表内"})
            configuration.update(
                model=data["model"], support_vision=bool((model.get("property") or {}).get("support_vision", False))
            )
        if "reasoning_effort" in data:
            configuration["reasoning_effort"] = data["reasoning_effort"]
        publish = getattr(message_handler_factory.get(), "publish_current_control", None)
        if not callable(publish):
            return Response({"code": "STEER_UNSUPPORTED", "message": "当前运行不支持引导"}, status=409)
        try:
            kwargs = {"configuration": configuration} if configuration else {}
            status = publish(session_code, data["message_id"], data["input"], **kwargs)
        except ControlInputError:
            return Response({"code": "STEER_RUN_ENDED", "message": "当前运行无法接收引导消息"}, status=409)
        except Exception:
            logger.exception("Failed to publish steer input")
            return Response(
                {"code": "STEER_UNCONFIRMED", "message": "未能确认引导消息，请使用相同消息 ID 重试"}, status=503
            )
        return Response({"session_code": session_code, "message_id": data["message_id"], "status": status}, status=202)

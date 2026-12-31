"""使用生成项目的真实设置检查命令发现，不连接外部服务。"""

import sys

import django
from django.conf import settings
from django.core.management import get_commands
from django.urls import resolve


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        raise OSError("offline")


if __name__ == "__main__":
    sys.addaudithook(offline)
    django.setup()
    assert "platform-test" in settings.BK_APIGW_GRANT_PERMISSION_DIMENSION_GATEWAY_APP_CODES
    assert "platform-test" in settings.BK_APIGW_GRANTED_APPS
    assert "apigw_manager.apigw.authentication.ApiGatewayJWTAppMiddleware" in settings.MIDDLEWARE
    assert "apigw_manager.apigw.authentication.ApiGatewayJWTUserMiddleware" not in settings.MIDDLEWARE
    assert "bk_plugin.patch.middleware.RemoteJWTUserMiddleware" in settings.MIDDLEWARE
    assert resolve("/bk_plugin/openapi/agent/llms/").func.login_exempt is True
    apps = settings.INSTALLED_APPS
    assert apps.index("bk_plugin.patch") < apps.index("bk_plugin_framework.services.bpf_service")
    assert get_commands()["sync_apigateway_if_changed"] == "bk_plugin.patch"
    assert resolve("/healthz/").url_name == "healthz"
    assert resolve("/bk_plugin/private/agent/llms/").func.login_exempt is True
    meta = resolve("/bk_plugin/meta/")
    assert "1.0.0assistant" not in meta.func.cls().get(None).data["data"]["versions"]

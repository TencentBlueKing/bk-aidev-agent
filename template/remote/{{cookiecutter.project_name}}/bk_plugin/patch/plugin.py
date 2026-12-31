# -*- coding: utf-8 -*-
import base64
import os

import pymysql


def _configure_session_queue_url():
    """在插件运行时加载 SDK 前，将平台下发的 Base64 地址还原为 Redis URL。"""
    if os.getenv("MESSAGE_HANDLER_TYPE", "").strip().lower() not in {"", "auto", "redis"}:
        return
    value = os.getenv("MESSAGE_REDIS_URL", "")
    schemes = ("redis://", "rediss://", "unix://")
    if not value or value.startswith(schemes):
        return
    try:
        url = base64.b64decode(value, validate=True).decode("utf-8")
    except ValueError:
        raise ValueError("Invalid MESSAGE_REDIS_URL: expected a Redis URL or its Base64 encoding") from None
    if not url.startswith(schemes) or "\x00" in url:
        raise ValueError("Invalid Redis URL in Base64-encoded MESSAGE_REDIS_URL")
    os.environ["MESSAGE_REDIS_URL"] = url


_configure_session_queue_url()
pymysql.install_as_MySQLdb()

if "BKPAAS_ENVIRONMENT" in os.environ:
    ENVIRONMENT = os.getenv("BKPAAS_ENVIRONMENT", "dev")
else:
    PAAS_V2_ENVIRONMENT = os.getenv("BK_ENV", "development")
    ENVIRONMENT = {
        "development": "dev",
        "testing": "stag",
        "production": "prod",
    }.get(PAAS_V2_ENVIRONMENT)

DJANGO_CONF_MODULE = "bk_plugin_runtime.config.{env}".format(env=ENVIRONMENT)

try:
    _module = __import__(DJANGO_CONF_MODULE, globals(), locals(), ["*"])
except ImportError as e:
    raise ImportError("Could not import config '%s' (Is it on sys.path?): %s" % (DJANGO_CONF_MODULE, e))

for _setting in dir(_module):
    if _setting == _setting.upper():
        locals()[_setting] = getattr(_module, _setting)

if locals().get("LOGGING"):
    locals()["LOGGING"]["loggers"]["bkapi_client_core"] = {
        "handlers": ["root"],
        "level": "DEBUG" if ENVIRONMENT == "dev" else "INFO",
        "propagate": True,
    }

ROOT_URLCONF = "bk_plugin.patch.urls"

# Django 优先发现 remote 的网关同步命令。
INSTALLED_APPS = ("bk_plugin.patch", *INSTALLED_APPS)  # noqa: F821
MIDDLEWARE = tuple(
    "bk_plugin.patch.middleware.RemoteJWTUserMiddleware"
    if middleware == "apigw_manager.apigw.authentication.ApiGatewayJWTUserMiddleware"
    else middleware
    for middleware in MIDDLEWARE  # noqa: F821
)

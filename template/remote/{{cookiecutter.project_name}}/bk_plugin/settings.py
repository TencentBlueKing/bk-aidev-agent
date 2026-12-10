# -*- coding: utf-8 -*-
"""第三方框架智能体薄壳 SaaS 配置：仅加载 AI 小鲸前端与插件框架配置，不加载企微与本地 Agent 执行图。"""

import os
from warnings import warn

from blueapps.patch.settings_paas_services import CACHES, INSTALLED_APPS  # noqa: F401

DEFAULT_CACHE_TIMEOUT = 60

CACHES["default"] = {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    "LOCATION": "aidev-remote-plugin-cache",
}

RUN_VER = "ieod" if os.environ.get("BKPAAS_ENGINE_REGION", "default") == "ieod" else "open"
VERSION_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "VERSION")

SETTINGS_FOR_MERGE = ["INSTALLED_APPS", "MIDDLEWARE", "AUTHENTICATION_BACKENDS"]
SETTINGS_FOR_UPDATE = ["DATABASES"]


def load_settings(module_path: str, raise_exception: bool = True):
    try:
        module = __import__(module_path, globals(), locals(), ["*"])
    except ImportError as err:
        msg = "Could not import config '{}' (Is it on sys.path?): {}".format(module_path, err)
        if raise_exception:
            raise ImportError(msg)
        warn(msg)
        return
    for setting in dir(module):
        if setting == setting.upper():
            if setting in SETTINGS_FOR_MERGE and setting in globals():
                globals()[setting] = (
                    *globals()[setting],
                    *(_s for _s in getattr(module, setting) if _s not in globals()[setting]),
                )
            elif setting in SETTINGS_FOR_UPDATE and setting in globals():
                globals()[setting].update(getattr(module, setting))
            else:
                globals()[setting] = getattr(module, setting)


load_settings("aidev_bkplugin.settings")
load_settings("aidev_ai_blueking.settings")

BK_ADMIN_USERNAME = os.getenv("BKPAAS_ADMIN_USERNAME") or "bk_admin"
_init_superusers = os.getenv("BK_INIT_SUPERUSER") or BK_ADMIN_USERNAME
INIT_SUPERUSER = [name.strip() for name in _init_superusers.split(",") if name.strip()]
_apigw_maintainers = os.getenv("BK_APIGW_MAINTAINERS") or os.getenv("BK_APIGW_MANAGER_MAINTAINERS") or BK_ADMIN_USERNAME
BK_APIGW_MAINTAINERS = [name.strip() for name in _apigw_maintainers.split(",") if name.strip()]

REST_FRAMEWORK = {
    "DATETIME_FORMAT": "%Y-%m-%d %H:%M:%S",
    "EXCEPTION_HANDLER": "aidev_bkplugin.packages.drf.exception.custom_exception_handler",
    "DEFAULT_RENDERER_CLASSES": ("aidev_bkplugin.packages.drf.renderers.APIRenderer",),
}

BK_APIGW_GRANTED_APPS = os.getenv("BKAPP_APIGW_GRANTED_APPS") or os.getenv("BK_APIGW_GRANTED_APPS")
BK_APIGW_GRANTED_APPS = BK_APIGW_GRANTED_APPS.split(",") if BK_APIGW_GRANTED_APPS else []
BK_APIGW_GRANTED_APPS.append(locals().get("BKPAAS_APP_CODE"))

# Channel Gateway APIGW 直连配置
AIDEV_GATEWAY_NAME = os.getenv("AIDEV_GATEWAY_NAME", {{cookiecutter.aidev_gateway_name | tojson}})  # noqa: F821
BK_APIGW_STAGE = os.getenv("BK_APIGW_STAGE", {{cookiecutter.bk_apigw_stage | tojson}})  # noqa: F821
BK_APIGW_MANAGER_URL_TMPL = os.getenv(
    "BK_APIGW_MANAGER_URL_TMPL",
    {{cookiecutter.apigw_manager_url_tmpl | tojson}},  # noqa: F821
)
CHANNEL_GATEWAY_SERVING_TIMEOUT = int(os.getenv("BK_APIGW_DEFAULT_TIMEOUT", "300"))

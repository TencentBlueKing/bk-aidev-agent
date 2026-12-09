# -*- coding: utf-8 -*-
import os

import pymysql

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
    locals()["LOGGING"]["loggers"]["bkapi_client_core"] = {"handlers": ["root"], "level": "DEBUG", "propagate": True}

ROOT_URLCONF = "bk_plugin.patch.urls"

# -*- coding: utf-8 -*-

from django.conf import settings

if not settings.configured:
    settings.configure(
        APP_CODE="demo-agent",
        BKAPP_SAAS_PATH="/demo-agent",
        REST_FRAMEWORK={},
        TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates"}],
    )

# -*- coding: utf-8 -*-
from aidev_ai_blueking.views import IndexView
from blueapps.account.decorators import login_exempt
from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.views.decorators.http import require_safe
from drf_yasg import openapi
from drf_yasg.views import get_schema_view
from rest_framework import permissions

schema_view = get_schema_view(
    openapi.Info(
        title="PluginService API",
        default_version="v1",
    ),
    public=True,
    permission_classes=(permissions.AllowAny,),
)


@login_exempt
@require_safe
def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    re_path(r"^admin/", admin.site.urls),
    re_path(r"^account/", include("blueapps.account.urls")),
    re_path(r"^i18n/", include("django.conf.urls.i18n")),
    re_path(r"^bk_plugin/", include("bk_plugin_framework.services.bpf_service.urls")),
    re_path(r"^chat-window/?$", IndexView.as_view(), name="chat-window"),
    re_path(r"", include("aidev_ai_blueking.urls")),
]

if settings.ENVIRONMENT == "dev":
    from bk_plugin_framework.services.debug_panel.views import debug_panel

    urlpatterns.extend(
        [
            re_path(r"^debug/$", debug_panel, name="debug-panel"),
            re_path(
                r"^swagger(?P<format>\.json|\.yaml)$",
                schema_view.without_ui(cache_timeout=0),
                name="schema-json",
            ),
            re_path(r"^redoc/$", schema_view.with_ui("redoc", cache_timeout=0), name="schema-redoc"),
            re_path(r"^swagger/$", schema_view.with_ui("swagger", cache_timeout=0), name="schema-swagger-ui"),
        ]
    )

# -*- coding: utf-8 -*-
from django.urls import include, path

urlpatterns = (path("", include("aidev_bkplugin.private.urls")),)

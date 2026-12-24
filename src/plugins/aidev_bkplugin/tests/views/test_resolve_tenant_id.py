# -*- coding: utf-8 -*-
"""resolve_tenant_id 的用户态、应用态和 JWT 回退顺序。"""

from types import SimpleNamespace

from aidev_bkplugin.views.base import resolve_tenant_id


class TestPriority:
    def test_user_tenant_wins(self):
        """user.tenant_id 优先于 app.tenant_id 与 jwt。"""
        request = SimpleNamespace(
            user=SimpleNamespace(tenant_id="from-user"),
            app=SimpleNamespace(tenant_id="from-app"),
            jwt=SimpleNamespace(payload={"user": {"tenant_id": "from-jwt-user"}}),
        )
        assert resolve_tenant_id(request) == "from-user"

    def test_app_tenant_when_user_empty(self):
        """user 为空时回落 app.tenant_id（系统租户智能体应用态场景）。"""
        request = SimpleNamespace(
            user=SimpleNamespace(tenant_id=""),
            app=SimpleNamespace(tenant_id="from-app"),
            jwt=SimpleNamespace(payload={"app": {"tenant_id": "from-jwt-app"}}),
        )
        assert resolve_tenant_id(request) == "from-app"

    def test_jwt_user_when_user_and_app_empty(self):
        """user/app 都取不到时，回落 jwt.payload['user'].tenant_id。"""
        request = SimpleNamespace(
            user=SimpleNamespace(tenant_id=""),
            app=SimpleNamespace(tenant_id=""),
            jwt=SimpleNamespace(payload={"user": {"tenant_id": "from-jwt-user"}}),
        )
        assert resolve_tenant_id(request) == "from-jwt-user"

    def test_jwt_app_when_jwt_user_missing(self):
        """jwt.payload 无 user.tenant_id 时取 app.tenant_id。"""
        request = SimpleNamespace(
            user=None,
            app=None,
            jwt=SimpleNamespace(payload={"user": {}, "app": {"tenant_id": "from-jwt-app"}}),
        )
        assert resolve_tenant_id(request) == "from-jwt-app"


class TestEmptyFallback:
    def test_all_empty_returns_empty(self):
        """全部取不到 → 空串（单租户现状，不带头）。"""
        request = SimpleNamespace(
            user=SimpleNamespace(tenant_id=""),
            app=SimpleNamespace(tenant_id=""),
            jwt=SimpleNamespace(payload={}),
        )
        assert resolve_tenant_id(request) == ""

    def test_no_attrs_returns_empty(self):
        """request 无 user/app/jwt 属性 → 空串，getattr 防御不抛异常。"""
        request = SimpleNamespace()
        assert resolve_tenant_id(request) == ""

    def test_missing_user_tenant_attr(self):
        """user 存在但无 tenant_id 属性 → 不报错，继续回落。"""
        request = SimpleNamespace(user=object(), app=SimpleNamespace(tenant_id="from-app"))
        assert resolve_tenant_id(request) == "from-app"

    def test_non_dict_payload_safe(self):
        """jwt.payload 非 dict → 安全退化为空串。"""
        request = SimpleNamespace(user=None, app=None, jwt=SimpleNamespace(payload="not-a-dict"))
        assert resolve_tenant_id(request) == ""

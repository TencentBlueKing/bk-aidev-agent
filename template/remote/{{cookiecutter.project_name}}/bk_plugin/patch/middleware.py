"""保留网关验签和应用注入，仅对平台 OpenAPI 跳过用户认证。"""

from apigw_manager.apigw.authentication import ApiGatewayJWTUserMiddleware


class RemoteJWTUserMiddleware(ApiGatewayJWTUserMiddleware):
    def __call__(self, request):
        if request.path_info.startswith("/bk_plugin/openapi/"):
            return self.get_response(request)
        return super().__call__(request)

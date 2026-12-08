import os
from logging import getLogger

logger = getLogger(__name__)


def set_user_access_token(request):
    try:
        import bkoauth

        bkoauth.get_access_token(request)
    except Exception as err:
        logger.warning(f"failed to import bkoauth, error: {err}")


def is_local_dev():
    return os.getenv("BKPAAS_ENVIRONMENT", "dev").lower() in {"dev", "development"}


def get_paas_environment() -> str:
    """返回归一化后的 PaaS 运行环境（prod / stag / dev），未知值回退 prod。"""
    env = os.getenv("BKPAAS_ENVIRONMENT", "dev").strip().lower()
    if env in {"dev", "development"}:
        return "dev"
    if env == "stag":
        return "stag"
    return "prod"

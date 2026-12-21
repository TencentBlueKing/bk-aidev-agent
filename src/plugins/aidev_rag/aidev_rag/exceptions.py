"""aidev-rag 领域异常。"""


class AIDevRAGError(Exception):
    """aidev-rag 异常基类。"""


class InvalidOptionsError(AIDevRAGError):
    """配置参数或输入场景不合法。"""


class LLMCallError(AIDevRAGError):
    """模型调用或结果格式校验重试耗尽。"""

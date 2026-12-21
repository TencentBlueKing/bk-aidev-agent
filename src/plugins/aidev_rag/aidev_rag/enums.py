"""aidev-rag 领域枚举。"""

from enum import StrEnum


class LLMStage(StrEnum):
    """模型调用所处的算法阶段。"""

    COARSE = "coarse"
    REFINE = "refine"
    DESCRIBE = "describe"


class LLMAttemptStatus(StrEnum):
    """单次模型调用尝试的结果状态。"""

    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ImageScene(StrEnum):
    """图片信息提取的业务场景。"""

    INGEST = "ingest"
    QUERY = "query"

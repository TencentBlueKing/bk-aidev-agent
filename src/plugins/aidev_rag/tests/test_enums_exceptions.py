"""领域枚举字符串兼容性与统一单继承异常树单测。"""

import pytest
from aidev_rag.enums import ImageScene, LLMAttemptStatus, LLMStage
from aidev_rag.exceptions import AIDevRAGError, InvalidOptionsError, LLMCallError


@pytest.mark.parametrize(
    ("member", "raw"),
    [
        (LLMStage.COARSE, "coarse"),
        (LLMStage.REFINE, "refine"),
        (LLMStage.DESCRIBE, "describe"),
        (LLMAttemptStatus.SUCCEEDED, "succeeded"),
        (LLMAttemptStatus.FAILED, "failed"),
        (ImageScene.INGEST, "ingest"),
        (ImageScene.QUERY, "query"),
    ],
)
def test_strenum_matches_plain_string(member, raw):
    assert isinstance(member, str)
    assert member == raw
    assert f"{member}" == raw


def test_single_inheritance_exception_hierarchy():
    assert AIDevRAGError.__bases__ == (Exception,)
    assert InvalidOptionsError.__bases__ == (AIDevRAGError,)
    assert LLMCallError.__bases__ == (AIDevRAGError,)
    with pytest.raises(AIDevRAGError):
        raise InvalidOptionsError("bad option")
    with pytest.raises(AIDevRAGError):
        raise LLMCallError("call failed")

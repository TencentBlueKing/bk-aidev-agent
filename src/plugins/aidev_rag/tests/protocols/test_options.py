"""协议配置参数校验与只读属性单测。"""

import pytest
from aidev_rag.exceptions import InvalidOptionsError
from aidev_rag.protocols import AutoChunkOptions, ImageTextOptions


def test_autochunk_options_derived_properties():
    options = AutoChunkOptions()
    assert options.limit == 2200
    assert options.budget == 32000


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_chunk_length": 10},
        {"min_chunk_length": -1},
        {"overflow_ratio": 0.5},
        {"max_retries": -1},
        {"max_concurrency": 0},
        {"model_context_tokens": 8960},
        {"max_chunk_path_entry_chars": 2},
        {"max_retries": True},
    ],
)
def test_invalid_autochunk_options(kwargs):
    with pytest.raises(InvalidOptionsError):
        AutoChunkOptions(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_context_chars": 0},
        {"max_tokens": -1},
        {"max_retries": -2},
        {"retry_backoff_seconds": -1},
        {"max_tokens": True},
    ],
)
def test_invalid_image_text_options(kwargs):
    with pytest.raises(InvalidOptionsError):
        ImageTextOptions(**kwargs)

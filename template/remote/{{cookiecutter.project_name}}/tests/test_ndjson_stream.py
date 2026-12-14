from io import BytesIO
from unittest.mock import Mock

import pytest
from bk_plugin.services.channel_gateway import _iter_ndjson
from requests import Response
from urllib3.response import HTTPResponse


def test_short_frame_is_visible_before_next_read_and_utf8_survives_chunk_split():
    raw = Mock()
    raw.read1.side_effect = [b"{}\n\xe4", b"\xb8\xad\n\nx", b""]
    frames = _iter_ndjson(Mock(raw=raw))
    assert next(frames) == b"{}"
    assert raw.read1.call_count == 1
    assert list(frames) == ["中".encode(), b"", b"x"]


def test_long_frame_and_heartbeat_in_same_read():
    data = b"x" * 65536
    response = Response()
    response.raw = HTTPResponse(body=BytesIO(data + b"\n{}\r\n"), preload_content=False)
    assert list(_iter_ndjson(response)) == [data, b"{}"]


def test_reject_unterminated_oversized_frame_without_waiting_for_eof():
    raw = Mock()
    raw.read1.side_effect = [b"x" * 8192] * 129 + [AssertionError("read past limit")]
    with pytest.raises(ValueError, match="NDJSON"):
        list(_iter_ndjson(Mock(raw=raw)))

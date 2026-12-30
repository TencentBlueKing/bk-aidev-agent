"""Verify Go's HTTP/2 framing against a generated OTLP service, with no external network."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import grpc
import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import (
    TraceServiceServicer,
    add_TraceServiceServicer_to_server,
)


@pytest.mark.parametrize("rejected", [0, 1])
def test_native_grpc_interop(rejected):
    received = []

    class Collector(TraceServiceServicer):
        def Export(self, request, context):
            received.append((dict(context.invocation_metadata()), request))
            response = ExportTraceServiceResponse()
            response.partial_success.rejected_spans = rejected
            return response

    with ThreadPoolExecutor(max_workers=1) as executor:
        server = grpc.server(executor)
        add_TraceServiceServicer_to_server(Collector(), server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            subprocess.run(
                [
                    "go",
                    "test",
                    "-mod=readonly",
                    "-tags=grpcinterop",
                    "-count=1",
                    "-run",
                    "^TestGRPCInterop$",
                    "./internal/telemetry",
                ],
                cwd=Path(__file__).parent,
                env={
                    **os.environ,
                    "GOPROXY": "off",
                    "TEST_GRPC_PORT": str(port),
                    "TEST_GRPC_STATUS": "fallback" if rejected else "direct_transport_ok",
                },
                timeout=90,
                check=True,
            )
        finally:
            server.stop(0).wait()

    ((metadata, request),) = received
    assert metadata["x-bk-token"] == "interop"
    ((span,),) = [scope.spans for resource in request.resource_spans for scope in resource.scope_spans]
    assert span.name == "tool.execution"
    assert span.trace_state == "vendor=ok"
    assert span.trace_id == bytes.fromhex("11" * 16)
    assert span.span_id == bytes.fromhex("22" * 8)
    attrs = {entry.key: entry.value for entry in span.attributes}
    assert attrs["flag"].bool_value
    assert attrs["large"].int_value == 2**54 + 1
    assert attrs["temperature"].double_value == 0.125
    assert [value.string_value for value in attrs["reasons"].array_value.values] == ["stop", "length"]


@pytest.mark.parametrize("mode,temporality", [("CUMULATIVE", 2), ("DELTA", 1), ("lowmemory", 1)])
def test_metric_wire_interop(tmp_path, mode, temporality):
    files = [tmp_path / "first.pb", tmp_path / "next.pb"]
    subprocess.run(
        [
            "go",
            "test",
            "-mod=readonly",
            "-tags=grpcinterop",
            "-count=1",
            "-run",
            "^TestMetricWireInterop$",
            "./internal/telemetry",
        ],
        cwd=Path(__file__).parent,
        env={
            **os.environ,
            "GOPROXY": "off",
            "TEST_FIRST_METRICS": str(files[0]),
            "TEST_NEXT_METRICS": str(files[1]),
            "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": mode,
            "AIDEV_TRACE_IDENTITY": '{"aidev.engine.version":"v1","aidev.sandbox.id":123,"extra":"ignore"}',
        },
        timeout=90,
        check=True,
    )
    for index, path in enumerate(files):
        request = ExportMetricsServiceRequest.FromString(path.read_bytes())
        (resource,) = request.resource_metrics
        (scope,) = resource.scope_metrics
        runs, duration = scope.metrics
        assert runs.name == "aidev_adapter_acp_runs" and runs.sum.is_monotonic
        assert duration.name == "aidev_adapter_acp_run_duration"
        assert runs.sum.aggregation_temporality == duration.histogram.aggregation_temporality == temporality
        (counter,) = runs.sum.data_points
        (histogram,) = duration.histogram.data_points
        count = index + 1 if temporality == 2 else 1
        assert counter.as_int == histogram.count == sum(histogram.bucket_counts) == count
        assert histogram.sum == count * 0.25
        for point in (counter, histogram):
            assert point.start_time_unix_nano == (100 if temporality == 2 else 100 + index * 100)
            assert point.time_unix_nano == 200 + index * 100
            labels = {item.key: item.value for item in point.attributes}
            assert labels["aidev.engine_code"].string_value == "hermes"
            assert labels["aidev.engine_version"].string_value == "v1"
            assert labels["aidev.sandbox.id"].int_value == 123
            assert "extra" not in labels


def test_acp_turn_wire_and_replay(tmp_path):
    subprocess.run(
        [
            "go",
            "test",
            "-mod=readonly",
            "-tags=grpcinterop",
            "-count=1",
            "-run",
            "^TestACPWireInterop$",
            "./internal/acp",
        ],
        cwd=Path(__file__).parent,
        env={**os.environ, "GOPROXY": "off", "TEST_ACP_WIRE_DIR": str(tmp_path)},
        timeout=90,
        check=True,
    )
    trace = ExportTraceServiceRequest.FromString((tmp_path / "traces.pb").read_bytes())
    (resource,) = trace.resource_spans
    assert {a.key: a.value.string_value for a in resource.resource.attributes}["service.name"] == "opencode"
    (scope,) = resource.scope_spans
    root, invoke = scope.spans
    assert (root.name, invoke.name) == ("agent.execution", "invoke_agent")
    assert len(root.trace_id) == 16 and root.trace_id == invoke.trace_id
    assert len(root.span_id) == 8 and root.span_id == invoke.parent_span_id
    assert root.span_id != invoke.span_id and not root.parent_span_id
    assert (
        root.start_time_unix_nano <= invoke.start_time_unix_nano <= invoke.end_time_unix_nano <= root.end_time_unix_nano
    )
    for span in scope.spans:
        attrs = {a.key: a.value.string_value for a in span.attributes}
        assert attrs["aidev.run.id"] == "run"
        assert attrs["gen_ai.conversation.id"] == "thread"
        assert not {"agent.session.input", "gen_ai.input.messages", "gen_ai.output.messages"}.intersection(attrs)
    metrics = ExportMetricsServiceRequest.FromString((tmp_path / "metrics.pb").read_bytes())
    (resource_metrics,) = metrics.resource_metrics
    (scope_metrics,) = resource_metrics.scope_metrics
    runs, duration = scope_metrics.metrics
    assert runs.name == "aidev_adapter_acp_runs" and duration.name == "aidev_adapter_acp_run_duration"
    (counter,) = runs.sum.data_points
    (histogram,) = duration.histogram.data_points
    assert counter.as_int == histogram.count == sum(histogram.bucket_counts) == 1
    assert {a.key: a.value.string_value for a in counter.attributes}["aidev.engine_code"] == "opencode"
    assert "sensitive prompt" not in str(trace) + str(metrics)

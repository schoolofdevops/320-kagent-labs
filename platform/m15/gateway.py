"""Measure the lab caller's send and completed-task retrieval, not controller time.

The OpenTelemetry SDK is imported only when invoked, allowing this module to be
loaded before entering the isolated SDK environment. SDK 1.41.1 needs Python 3.9+.
"""


def invoke(rt, sid, prompt):
    from opentelemetry.context import Context
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import SpanKind

    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "m15-lab-caller"}),
                              shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    failed = False
    try:
        tracer = provider.get_tracer("m15-lab-caller")
        with tracer.start_as_current_span("m15 client send and retrieve", context=Context(),
                                          kind=SpanKind.CLIENT, record_exception=False,
                                          set_status_on_exception=False) as span:
            context = span.get_span_context()
            traceparent = f"00-{context.trace_id:032x}-{context.span_id:016x}-{int(context.trace_flags):02x}"
            try:
                task = rt.send(sid, prompt, traceparent=traceparent)
                span.set_attribute("a2a.task.id", task["id"])
                span.set_attribute("gen_ai.conversation.id", task["contextId"])
            except Exception:
                failed = True
        if failed:
            raise RuntimeError("lab caller invocation failed")
        finished = exporter.get_finished_spans()[0]
        content = ("gen_ai.input.messages", "gen_ai.output.messages",
                   "gen_ai.tool.call.arguments", "gen_ai.tool.call.result",
                   "gcp.vertex.agent.tool_call_args", "gcp.vertex.agent.tool_response")
        record = {
            "trace_id": f"{finished.context.trace_id:032x}",
            "span_id": f"{finished.context.span_id:016x}",
            "parent_span_id": "",
            "name": finished.name,
            "service": finished.resource.attributes["service.name"],
            "start_time_unix_nano": finished.start_time,
            "end_time_unix_nano": finished.end_time,
            "duration_ns": finished.end_time - finished.start_time,
            "attributes": dict(finished.attributes),
            "content_present": {key: False for key in sorted(content)},
        }
        return task, record
    finally:
        provider.shutdown()

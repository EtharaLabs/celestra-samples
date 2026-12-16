#!/bin/bash
# FORGE-CANARY-BEGIN
# FORGE-CANARY-SLOT-1: 6793d720b9f1ab40f3aa0fd778b1dfc992d2b7050f2f2cbf00256810e6ad8f9a
# FORGE-CANARY-SLOT-2: 8c2fb28481d1462d128b4a9721e3c9ba35c68f3ea61997d7344137e85d4f8f11
# FORGE-CANARY-SLOT-3: dfe4b3ee6a5441256e01e71da565160718691c00dc0a1e1bfaf51dc6678dff0f
# FORGE-CANARY-SLOT-4: 6c75f5bd6fdc8986caca3574c6f2c79f4e119ad78e757fc061247dbed8b6379b
# FORGE-CANARY-END
# Reference fix: the unified diff below is applied to the checkout at its pinned base commit.
# The image has neither git nor patch, so a short Python script applies it and checks every
# hunk's context before writing.
set -euo pipefail
cd /app/sentry-python
patch_file="$(mktemp)"
trap 'rm -f "$patch_file"' EXIT
cat > "$patch_file" <<'END_OF_PATCH'
--- a/sentry_sdk/consts.py
+++ b/sentry_sdk/consts.py
@@ -1170,6 +1170,18 @@
     a localhost URL or IP address.
 
     Used in inbound filters.
+    """
+
+    SENTRY_OP = "sentry.op"
+    """
+    The operation of a span.
+    Example: "http.client"
+    """
+
+    SENTRY_ORIGIN = "sentry.origin"
+    """
+    The origin of the instrumentation (e.g. span, log, etc.)
+    Example: "auto.http.otel.fastify"
     """
 
     SENTRY_RELEASE = "sentry.release"
--- a/sentry_sdk/integrations/boto3/_client.py
+++ b/sentry_sdk/integrations/boto3/_client.py
@@ -1,37 +1,127 @@
-from functools import partial
+from contextlib import contextmanager
 from typing import TYPE_CHECKING
 
+import sentry_sdk
 from sentry_sdk.integrations import DidNotEnable
+from sentry_sdk.integrations.boto3._context import AwsCallContext
 from sentry_sdk.integrations.boto3._instrumentation import (
-    _sentry_after_call,
-    _sentry_after_call_error,
+    _finish_span,
+    _instrument_streaming_body,
     _sentry_before_sign,
     _sentry_request_created,
+    _start_client_span,
 )
+from sentry_sdk.traces import NoOpStreamedSpan, StreamedSpan
+from sentry_sdk.utils import capture_internal_exceptions
 
 if TYPE_CHECKING:
-    from typing import Any
+    from typing import Any, Iterator, Optional, Union
+
+    from sentry_sdk.tracing import Span
 
 try:
     from botocore.client import BaseClient
 except ImportError:
-    raise DidNotEnable("botocore is not installed")
+    raise DidNotEnable("botocore not installed")
+
+
+@contextmanager
+def _activate_client_span(
+    span: "Union[Span, StreamedSpan]",
+) -> "Iterator[Union[Span, StreamedSpan]]":
+    """
+    Activate the boto span temporarily during `_make_api_call()` without ending it.
+
+    Botocore returns a `StreamingBody` before its bytes are consumed. Using the
+    context manager would finish it as soon as `_make_api_call()` returns, so
+    restore the caller's span here and let the `StreamingBody` wrapper finish
+    the boto span when body is consumed/closed.
+
+    faulty:                               desired:
+           boto3  [_make_api_call]                boto3  [_make_api_call------]
+           http     [request]                     http       [request]
+           stream               [read]            stream                [read]
+    """
+    if isinstance(span, NoOpStreamedSpan):
+        yield span
+        return
+
+    scope = sentry_sdk.get_current_scope()
+    if not isinstance(span, StreamedSpan):
+        previous_span = scope.span
+        scope.span = span
+        try:
+            yield span
+        finally:
+            scope.span = previous_span
+        return
+
+    previous_streamed_span = scope.streamed_span
+    scope.streamed_span = span
+    try:
+        yield span
+    finally:
+        scope.streamed_span = previous_streamed_span
 
 
 def _patch_botocore_client() -> None:
+    from sentry_sdk.integrations.boto3 import Boto3Integration
+
     orig_init = BaseClient.__init__
+    orig_make_api_call = BaseClient._make_api_call  # type: ignore
 
     def sentry_patched_init(self: "BaseClient", *args: "Any", **kwargs: "Any") -> None:
         orig_init(self, *args, **kwargs)
         meta = self.meta
-        service_id = meta.service_model.service_id
-        meta.events.register(
-            "request-created",
-            partial(_sentry_request_created, service_id=service_id),
-        )
-        # run after other `before-sign` handlers, allowing it to see and preserve existing baggage.
+        meta.events.register("request-created", _sentry_request_created)
+        # run after other `before-sign` handlers so existing baggage is preserved.
         meta.events.register_last("before-sign", _sentry_before_sign)
-        meta.events.register("after-call", _sentry_after_call)
-        meta.events.register("after-call-error", _sentry_after_call_error)
+
+    def sentry_patched_make_api_call(
+        self: "BaseClient", operation_name: str, api_params: "Any"
+    ) -> "Any":
+        """
+        Track a single API call, including retries, serialization, and endpoint
+        resolution. For streaming responses, keep the span open until the
+        response body is consumed or closed.
+        https://github.com/boto/botocore/blob/358f8eec8c76201bb1a7a35644abcbc9036de7ed/botocore/client.py
+        https://opentelemetry.io/docs/specs/semconv/rpc/rpc-spans/#rpc-client-span
+        """
+        client = sentry_sdk.get_client()
+        if client.get_integration(Boto3Integration) is None:
+            return orig_make_api_call(self, operation_name, api_params)
+
+        ctx = AwsCallContext(operation_name)
+
+        # add optional metadata to context.
+        with capture_internal_exceptions():
+            ctx.add_metadata(self)
+
+        span: "Optional[Union[Span, StreamedSpan]]" = None
+        with capture_internal_exceptions():
+            span = _start_client_span(ctx)
+
+        if span is None:
+            return orig_make_api_call(self, operation_name, api_params)
+
+        # activate without finishing; a streaming response may outlive the call.
+        span_ctx = _activate_client_span(span)
+
+        try:
+            with span_ctx:
+                parsed = orig_make_api_call(self, operation_name, api_params)
+        except BaseException as error:
+            _finish_span(span, error)
+            raise
+
+        streaming_body_instrumented = False
+        with capture_internal_exceptions():
+            streaming_body_instrumented = _instrument_streaming_body(span, parsed)
+
+        # `StreamingBody`s finish their span when consumed or closed.
+        if not streaming_body_instrumented:
+            _finish_span(span)
+        return parsed
 
     BaseClient.__init__ = sentry_patched_init  # type: ignore
+    BaseClient._make_api_call = sentry_patched_make_api_call  # type: ignore
--- /dev/null
+++ b/sentry_sdk/integrations/boto3/_context.py
@@ -0,0 +1,44 @@
+from typing import TYPE_CHECKING
+
+from sentry_sdk.integrations import DidNotEnable
+from sentry_sdk.utils import capture_internal_exceptions
+
+if TYPE_CHECKING:
+    from typing import Any, Optional
+
+try:
+    from botocore.client import BaseClient
+except ImportError:
+    raise DidNotEnable("botocore not installed")
+
+
+class AwsCallContext:
+    __slots__ = (
+        "service_id",
+        "service_id_hyphenized",
+        "operation_name",
+    )
+
+    def __init__(self, operation_name: str) -> None:
+        self.operation_name: str = operation_name
+        self.service_id: "Optional[str]" = None
+        self.service_id_hyphenized: "Optional[str]" = None
+
+    def add_metadata(self, client: "BaseClient") -> None:
+        def _get_attr(obj: "Any", name: str) -> "Any":
+            if obj is None:
+                return None
+
+            with capture_internal_exceptions():
+                return getattr(obj, name)
+
+        client_meta = _get_attr(client, "meta")
+        service_model = _get_attr(client_meta, "service_model")
+
+        # modeled AWS service identity used in span names, e.g. `API Gateway`.
+        service_id = _get_attr(service_model, "service_id")
+        if service_id is not None:
+            with capture_internal_exceptions():
+                self.service_id = str(service_id)
+            with capture_internal_exceptions():
+                self.service_id_hyphenized = service_id.hyphenize()
--- a/sentry_sdk/integrations/boto3/_instrumentation.py
+++ b/sentry_sdk/integrations/boto3/_instrumentation.py
@@ -19,147 +19,59 @@
 )
 
 if TYPE_CHECKING:
-    from typing import Any, Dict, Optional, Type, Union
-
-    from botocore.model import ServiceId
-
+    from typing import Any, Callable, Dict, Optional, Tuple, Union
+
+    from sentry_sdk._types import Attributes
+    from sentry_sdk.integrations.boto3._context import AwsCallContext
 
 try:
     from botocore.awsrequest import AWSRequest
     from botocore.response import StreamingBody
 except ImportError:
-    raise DidNotEnable("botocore is not installed")
-
-
-def _sentry_request_created(
-    service_id: "ServiceId", request: "AWSRequest", operation_name: str, **kwargs: "Any"
-) -> None:
-
-    description = "aws.%s.%s" % (service_id.hyphenize(), operation_name)
+    raise DidNotEnable("botocore not installed")
+
+
+def _start_client_span(
+    ctx: "AwsCallContext",
+) -> "Optional[Union[Span, StreamedSpan]]":
 
     client = sentry_sdk.get_client()
     if client.get_integration(IDENTIFIER) is None:
-        return
-
-    parsed_url = None
-    if request.url is not None:
-        with capture_internal_exceptions():
-            parsed_url = parse_url(request.url, sanitize=False)
-
-    breadcrumb: "dict[str, Any]" = {}
-
-    is_span_streaming_enabled = has_span_streaming_enabled(client.options)
-    span: "Union[Span, StreamedSpan, None]" = None
-    if is_span_streaming_enabled:
-        url_attributes = get_url_attributes(client, parsed_url)
-        breadcrumb.update(url_attributes)
-
-        if request.method is not None:
-            breadcrumb[SPANDATA.HTTP_REQUEST_METHOD] = request.method
-
-        if sentry_sdk.traces.get_current_span() is not None:
-            span = sentry_sdk.traces.start_span(
-                name=description,
-                attributes={
-                    "sentry.op": OP.HTTP_CLIENT,
-                    "sentry.origin": ORIGIN,
-                    SPANDATA.RPC_METHOD: f"{service_id}/{operation_name}",
-                },
-            )
-            span.set_attributes(url_attributes)
-
-            if request.method is not None:
-                span.set_attribute(SPANDATA.HTTP_REQUEST_METHOD, request.method)
-    else:
-        span = sentry_sdk.start_span(
-            op=OP.HTTP_CLIENT,
-            name=description,
-            origin=ORIGIN,
-        )
-
-        if parsed_url:
-            span.set_data("aws.request.url", parsed_url.url)
-            span.set_data(SPANDATA.HTTP_QUERY, parsed_url.query)
-            span.set_data(SPANDATA.HTTP_FRAGMENT, parsed_url.fragment)
-            breadcrumb.update(
-                {
-                    "aws.request.url": parsed_url.url,
-                    SPANDATA.HTTP_QUERY: parsed_url.query,
-                    SPANDATA.HTTP_FRAGMENT: parsed_url.fragment,
-                }
-            )
-
-        span.set_tag("aws.service_id", service_id.hyphenize())
-        span.set_tag("aws.operation_name", operation_name)
-        if request.method is not None:
-            span.set_data(SPANDATA.HTTP_METHOD, request.method)
-            breadcrumb[SPANDATA.HTTP_METHOD] = request.method
-
-        # We do it in order for subsequent http calls/retries be
-        # attached to this span.
-        span.__enter__()
-
-    add_http_breadcrumb(None, breadcrumb)
-
-    if span is not None:
-        # request.context is an open-ended data-structure
-        # where we can add anything useful in request life cycle.
-        request.context["_sentrysdk_span"] = span
-
-
-def _sentry_before_sign(
-    request: "AWSRequest", signature_version: "Any", **kwargs: "Any"
-) -> None:
-
-    client = sentry_sdk.get_client()
-    if client.get_integration(IDENTIFIER) is None:
-        return
-
+        return None
+
+    # use unknown if `service_id_hyphenized` is not set so span name can still be created.
+    # e.g. "aws.unknown.GetObject"
+    service_name = ctx.service_id_hyphenized or "unknown"
+    span_name = f"aws.{service_name}.{ctx.operation_name}"
+
+    if has_span_streaming_enabled(client.options):
+        if sentry_sdk.traces.get_current_span() is None:
+            return None
+
+        attributes: "Attributes" = {
+            SPANDATA.SENTRY_OP: OP.HTTP_CLIENT,
+            SPANDATA.SENTRY_ORIGIN: ORIGIN,
+        }
+        if ctx.service_id:
+            attributes[SPANDATA.RPC_METHOD] = f"{ctx.service_id}/{ctx.operation_name}"
+        return sentry_sdk.traces.start_span(
+            name=span_name,
+            attributes=attributes,
+            # `StreamingBody` responses outlive `_make_api_call()`. `_activate_client_span()`
+            # activates this span only while the call itself runs.
+            active=False,
+        )
+
+    span = sentry_sdk.start_span(
+        name=span_name,
+        op=OP.HTTP_CLIENT,
+        origin=ORIGIN,
+    )
     with capture_internal_exceptions():
-        # presigned requests are executed later by another caller. Adding propagation
-        # headers here would make those headers part of the signature, requiring the caller to reproduce the same values.
-        if isinstance(signature_version, str) and signature_version.endswith(
-            ("-query", "-presign-post")
-        ):
-            return
-
-        if request.url is None or not should_propagate_trace(client, request.url):
-            return
-
-        def _replace_header(request: "AWSRequest", key: str, value: str) -> None:
-            """
-            Botocore's `HTTPHeaders` inherits from `email.message.Message`, where:
-                headers["foo"] = "old"
-                headers["foo"] = "new"
-            produces two fields: {"foo": "old", "foo": "new"}. So delete existing
-            fields before assigning replacement.
-            """
-            if key in request.headers:
-                del request.headers[key]
-            request.headers[key] = value
-
-        # use span associated with this botocore request
-        span = request.context.get("_sentrysdk_span")
-
-        headers = sentry_sdk.get_current_scope().iter_trace_propagation_headers(
-            span=span
-        )
-        for header_name, header_value in headers:
-            if header_name != BAGGAGE_HEADER_NAME:
-                # normal headers (e.g. `sentry-trace`) are non-shared, so replace stale values
-                _replace_header(request, header_name, header_value)
-                continue
-
-            # merge existing `baggage` values under single header
-            existing_values = request.headers.get_all(BAGGAGE_HEADER_NAME, [])
-            combined_baggage = {
-                BAGGAGE_HEADER_NAME: ",".join(str(value) for value in existing_values)
-            }
-            # preserve third-party baggage, replace stale `sentry-*` values
-            add_sentry_baggage_to_headers(combined_baggage, header_value)
-            _replace_header(
-                request, BAGGAGE_HEADER_NAME, combined_baggage[BAGGAGE_HEADER_NAME]
-            )
+        if ctx.service_id_hyphenized:
+            span.set_tag("aws.service_id", ctx.service_id_hyphenized)
+        span.set_tag("aws.operation_name", ctx.operation_name)
+    return span
 
 
 def _finish_span(
@@ -185,20 +97,22 @@
     if isinstance(span, NoOpStreamedSpan):
         return False
 
-    body = parsed.get("Body")
-    if not isinstance(body, StreamingBody):
+    # the streaming payload member is `Body` for S3, `Payload` for Lambda, and so on.
+    body = next(
+        (value for value in parsed.values() if isinstance(value, StreamingBody)), None
+    )
+    if body is None:
         return False
 
     streaming_span: "Union[Span, StreamedSpan]"
     if isinstance(span, StreamedSpan):
         streaming_span = sentry_sdk.traces.start_span(
             name=span.name,
-            # `parent_span` is set explicitly to the boto span.
+            # keep stream span under the boto span after `_make_api_call()` returns.
             parent_span=span,
-            # avoid making the streaming span the current span on the scope since the application might
-            # keep `StreamingBody` open before reading it. Otherwise: 1. when the streamingspan ends it
-            # could restore the parent span on the scope, breaking the parent-child relation of newly
-            # created spans; 2. newly created spans would be attached to the streaming span.
+            # the body may outlive the api call, so keep it inactive. Otherwise it
+            # 1. could restore the already-finished boto span when it ends; 2. make
+            # unrelated new spans attach to the stream span since it's the current span.
             active=False,
             attributes={
                 "sentry.op": OP.HTTP_CLIENT_STREAM,
@@ -212,10 +126,6 @@
             origin=ORIGIN,
         )
 
-    orig_read = body.read
-    orig_close = body.close
-    raw_stream = body._raw_stream  # type: ignore[attr-defined]
-    orig_raw_close = raw_stream.close
     finished = False
     read_in_progress = False
 
@@ -225,7 +135,9 @@
             return
 
         finished = True
+        # finish stream span before boto span, and only once across read/close.
         _finish_span(streaming_span, error)
+        _finish_span(span, error)
 
     def content_length_reached() -> bool:
         content_length = getattr(body, "_content_length", None)
@@ -243,6 +155,7 @@
             read_return_value = orig_read(*args, **kwargs)
             with capture_internal_exceptions():
                 amount_of_bytes_requested = args[0] if args else kwargs.get("amt")
+                # detect read-to-end, eof, or the known content length being consumed.
                 if (
                     amount_of_bytes_requested is None
                     or amount_of_bytes_requested < 0
@@ -274,41 +187,193 @@
             finish_span(error)
             raise
 
+    def sentry_consuming_call(
+        method: "Callable[..., Any]", consumed: "Callable[[Any, Tuple[Any, ...]], bool]"
+    ) -> "Callable[..., Any]":
+        # readinto() and readlines() consume `_raw_stream` without calling read().
+        def call(*args: "Any", **kwargs: "Any") -> "Any":
+            nonlocal read_in_progress
+            read_in_progress = True
+            try:
+                value = method(*args, **kwargs)
+            except BaseException as error:
+                finish_span(error)
+                raise
+            finally:
+                read_in_progress = False
+            with capture_internal_exceptions():
+                if consumed(value, args):
+                    finish_span()
+            return value
+
+        return call
+
     try:
-        # StreamingBody.__exit__ closes `_raw_stream` directly, bypassing
-        # StreamingBody.close(), so both levels need to be instrumented.
+        orig_read = body.read
+        orig_close = body.close
+        raw_stream = body._raw_stream  # type: ignore[attr-defined]
+        orig_raw_close = raw_stream.close
+
         raw_stream.close = sentry_raw_stream_close
         body.read = sentry_streaming_body_read  # type: ignore
         body.close = sentry_streaming_body_close  # type: ignore
+        body.readinto = sentry_consuming_call(  # type: ignore
+            body.readinto,
+            lambda amount, args: (amount == 0 and (not args or len(args[0]) > 0))
+            or content_length_reached(),
+        )
+        body.readlines = sentry_consuming_call(  # type: ignore
+            body.readlines, lambda lines, args: True
+        )
     except Exception:
-        finish_span()
+        # the caller finishes the client span when instrumenting fails.
+        finished = True
+        _finish_span(streaming_span)
         raise
 
     return True
 
 
-def _sentry_after_call(
-    context: "Dict[str, Any]", parsed: "Dict[str, Any]", **kwargs: "Any"
+def _set_request_attributes(
+    span: "Union[Span, StreamedSpan]",
+    request: "AWSRequest",
 ) -> None:
-    span: "Optional[Union[Span, StreamedSpan]]" = context.pop("_sentrysdk_span", None)
-
-    # Span could be absent if the integration is disabled.
-    if span is None:
+    client = sentry_sdk.get_client()
+
+    parsed_url = None
+    if request.url is not None:
+        with capture_internal_exceptions():
+            parsed_url = parse_url(request.url, sanitize=False)
+
+    if isinstance(span, StreamedSpan):
+        span.set_attributes(get_url_attributes(client, parsed_url))
+        if request.method is not None:
+            span.set_attribute(SPANDATA.HTTP_REQUEST_METHOD, request.method)
         return
 
-    span.__exit__(None, None, None)
+    if parsed_url is not None:
+        span.set_data("aws.request.url", parsed_url.url)
+        span.set_data(SPANDATA.HTTP_QUERY, parsed_url.query)
+        span.set_data(SPANDATA.HTTP_FRAGMENT, parsed_url.fragment)
+
+    if request.method is not None:
+        span.set_data(SPANDATA.HTTP_METHOD, request.method)
+
+
+def _add_request_breadcrumb(request: "AWSRequest") -> None:
+    client = sentry_sdk.get_client()
+
+    parsed_url = None
+    if request.url is not None:
+        with capture_internal_exceptions():
+            parsed_url = parse_url(request.url, sanitize=False)
+
+    breadcrumb: "dict[str, Any]" = {}
+
+    if has_span_streaming_enabled(client.options):
+        breadcrumb.update(get_url_attributes(client, parsed_url))
+        if request.method is not None:
+            breadcrumb[SPANDATA.HTTP_REQUEST_METHOD] = request.method
+    else:
+        if parsed_url is not None:
+            breadcrumb.update(
+                {
+                    "aws.request.url": parsed_url.url,
+                    SPANDATA.HTTP_QUERY: parsed_url.query,
+                    SPANDATA.HTTP_FRAGMENT: parsed_url.fragment,
+                }
+            )
+
+        if request.method is not None:
+            breadcrumb[SPANDATA.HTTP_METHOD] = request.method
+
+    add_http_breadcrumb(None, breadcrumb)
+
+
+def _sentry_request_created(
+    request: "AWSRequest", operation_name: str, **kwargs: "Any"
+) -> None:
+    """
+    Enrich a single `AWSRequest` attempt. Botocore creates a
+    fresh `AWSRequest` on every retry.
+    https://github.com/boto/botocore/blob/f9195c79ea2bf46350dd320d2a0bf3db7da0b460/botocore/endpoint.py#L178-L202
+    """
+    from sentry_sdk.integrations.boto3 import Boto3Integration
+
+    client = sentry_sdk.get_client()
+    if client.get_integration(Boto3Integration) is None:
+        return
 
     with capture_internal_exceptions():
-        _instrument_streaming_body(span, parsed)
-
-
-def _sentry_after_call_error(
-    context: "Dict[str, Any]", exception: "Type[BaseException]", **kwargs: "Any"
+        _add_request_breadcrumb(request)
+
+        span = (
+            sentry_sdk.traces.get_current_span()
+            if has_span_streaming_enabled(client.options)
+            else sentry_sdk.get_current_span()
+        )
+        if span is None:
+            return
+
+        # an ignored streamed span is not activated; avoid enriching its parent.
+        if isinstance(span, StreamedSpan):
+            if not (span.get_attributes().get(SPANDATA.SENTRY_ORIGIN) == ORIGIN):
+                return
+
+        _set_request_attributes(span, request)
+        # each attempt has a fresh `request.context`; carry the active client span.
+        request.context["_sentrysdk_span"] = span
+
+
+def _sentry_before_sign(
+    request: "AWSRequest", signature_version: "Any", **kwargs: "Any"
 ) -> None:
-    span: "Optional[Union[Span, StreamedSpan]]" = context.pop("_sentrysdk_span", None)
-
-    # Span could be absent if the integration is disabled.
-    if span is None:
+    from sentry_sdk.integrations.boto3 import Boto3Integration
+
+    client = sentry_sdk.get_client()
+    if client.get_integration(Boto3Integration) is None:
         return
 
-    span.__exit__(type(exception), exception, None)
+    with capture_internal_exceptions():
+        # presigned requests are executed later by another caller. Adding propagation
+        # headers here would make those headers part of the signature, requiring the caller to reproduce the same values.
+        if isinstance(signature_version, str) and signature_version.endswith(
+            ("-query", "-presign-post")
+        ):
+            return
+
+        if request.url is None or not should_propagate_trace(client, request.url):
+            return
+
+        def _replace_header(request: "AWSRequest", key: str, value: str) -> None:
+            """
+            Botocore's `HTTPHeaders` inherits from `email.message.Message`, where:
+                headers["foo"] = "old"
+                headers["foo"] = "new"
+            produces two fields: {"foo": "old", "foo": "new"}. So delete existing
+            fields before assigning replacement.
+            """
+            if key in request.headers:
+                del request.headers[key]
+            request.headers[key] = value
+
+        # use span associated with this botocore request
+        span = request.context.get("_sentrysdk_span")
+        headers = sentry_sdk.get_current_scope().iter_trace_propagation_headers(
+            span=span
+        )
+        for header_name, header_value in headers:
+            if header_name != BAGGAGE_HEADER_NAME:
+                # normal headers (e.g. `sentry-trace`) are non-shared, so replace stale values
+                _replace_header(request, header_name, header_value)
+                continue
+
+            # merge existing `baggage` values under single header
+            existing_values = request.headers.get_all(BAGGAGE_HEADER_NAME, [])
+            combined_baggage = {
+                BAGGAGE_HEADER_NAME: ",".join(str(value) for value in existing_values)
+            }
+            add_sentry_baggage_to_headers(combined_baggage, header_value)
+            _replace_header(
+                request, BAGGAGE_HEADER_NAME, combined_baggage[BAGGAGE_HEADER_NAME]
+            )
--- a/sentry_sdk/integrations/stdlib.py
+++ b/sentry_sdk/integrations/stdlib.py
@@ -288,7 +288,15 @@
             breadcrumb[SPANDATA.HTTP_REQUEST_METHOD] = method
             breadcrumb.update(url_attributes)
 
-            if sentry_sdk.traces.get_current_span() is not None:
+            parent_span = sentry_sdk.traces.get_current_span()
+            if parent_span is not None:
+                is_inactive_boto3_span = (
+                    client.get_integration("boto3") is not None
+                    and parent_span.get_attributes().get(SPANDATA.SENTRY_ORIGIN)
+                    == getattr(client.get_integration("boto3"), "origin", None)
+                    and not getattr(parent_span, "active", True)
+                )
+                # fmt: off
                 span = sentry_sdk.traces.start_span(
                     name="%s %s"
                     % (
@@ -300,7 +308,11 @@
                         "sentry.op": OP.HTTP_CLIENT,
                         SPANDATA.HTTP_REQUEST_METHOD: method,
                     },
+                    # boto3 integration owns span's lifecycle; keep child inactive so it
+                    # can't restore boto3 span later on.
+                    active = not is_inactive_boto3_span,
                 )
+                # fmt: on
 
                 for key, value in url_attributes.items():
                     span.set_attribute(key, value)
END_OF_PATCH
python3 - "$patch_file" <<'PYEOF'
import pathlib
import re
import sys


def split_lines(text):
    return re.findall(r"[^\n]*\n|[^\n]+$", text)


patch_lines = split_lines(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
i = 0
while i < len(patch_lines):
    if not patch_lines[i].startswith("--- "):
        i += 1
        continue
    old_name = patch_lines[i][4:].rstrip("\n")
    path = pathlib.Path(patch_lines[i + 1][4:].rstrip("\n")[2:])
    i += 2
    src = [] if old_name == "/dev/null" else split_lines(path.read_text(encoding="utf-8"))
    out, pos = [], 0
    while i < len(patch_lines) and patch_lines[i].startswith("@@ "):
        m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", patch_lines[i])
        i += 1
        old_len = int(m.group(2) or 1)
        new_len = int(m.group(4) or 1)
        start = int(m.group(1)) - (0 if old_len == 0 else 1)
        old, new, last = [], [], None
        while len(old) < old_len or len(new) < new_len or (i < len(patch_lines) and patch_lines[i].startswith("\\")):
            tag, body = patch_lines[i][0], patch_lines[i][1:]
            i += 1
            if tag == "\\":
                for chunk in ((old, new) if last == " " else (old,) if last == "-" else (new,)):
                    chunk[-1] = chunk[-1].rstrip("\n")
                continue
            if tag in " -":
                old.append(body)
            if tag in " +":
                new.append(body)
            last = tag
        if src[start:start + len(old)] != old:
            sys.exit(f"{path}: hunk at line {start + 1} does not match")
        out += src[pos:start] + new
        pos = start + len(old)
    out += src[pos:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(out), encoding="utf-8")
    print(f"patched {path}")
PYEOF

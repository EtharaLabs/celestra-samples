from typing import TYPE_CHECKING

import sentry_sdk
from sentry_sdk.consts import OP, SPANDATA, SPANSTATUS
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.integrations.boto3.consts import IDENTIFIER, ORIGIN
from sentry_sdk.traces import NoOpStreamedSpan, StreamedSpan
from sentry_sdk.tracing import BAGGAGE_HEADER_NAME, Span
from sentry_sdk.tracing_utils import (
    add_http_breadcrumb,
    add_sentry_baggage_to_headers,
    get_url_attributes,
    has_span_streaming_enabled,
    should_propagate_trace,
)
from sentry_sdk.utils import (
    ContextVar,
    capture_internal_exceptions,
    parse_url,
)

if TYPE_CHECKING:
    from typing import Any, Callable, Dict, List, Optional, Union

    from botocore.model import ServiceId

    ClientSpan = Union[Span, StreamedSpan]


try:
    from botocore.awsrequest import AWSRequest
    from botocore.response import StreamingBody
except ImportError:
    raise DidNotEnable("botocore is not installed")


# The span of the client method call currently in progress, so that every request
# botocore creates for that call (one per attempt) can be associated with it.
_current_client_span = ContextVar("sentry_boto3_client_span", default=None)


def _start_client_span(
    client: "sentry_sdk.client.BaseClient",
    service_id: "ServiceId",
    operation_name: str,
) -> "Optional[ClientSpan]":
    name = "aws.%s.%s" % (service_id.hyphenize(), operation_name)

    span: "ClientSpan"
    if has_span_streaming_enabled(client.options):
        if sentry_sdk.traces.get_current_span() is None:
            return None

        span = sentry_sdk.traces.start_span(
            name=name,
            attributes={
                "sentry.op": OP.HTTP_CLIENT,
                "sentry.origin": ORIGIN,
                SPANDATA.RPC_METHOD: f"{service_id}/{operation_name}",
            },
            # the span is attached to and detached from the scope explicitly since it
            # outlives the call when the response holds a `StreamingBody`.
            active=False,
        )
    else:
        span = sentry_sdk.start_span(
            op=OP.HTTP_CLIENT,
            name=name,
            origin=ORIGIN,
        )
        span.set_tag("aws.service_id", service_id.hyphenize())
        span.set_tag("aws.operation_name", operation_name)

    return span


def _activate_span(span: "ClientSpan") -> "Callable[[], None]":
    """
    Make `span` the current span on the scope, so that spans started while the client
    call runs (e.g. the request span of the stdlib integration) become its children.

    Returns a callable restoring the previously current span.
    """
    if isinstance(span, NoOpStreamedSpan):
        # no-op spans attach to and detach from the scope on their own.
        return lambda: None

    scope = sentry_sdk.get_current_scope()

    if isinstance(span, StreamedSpan):
        previous_streamed_span = scope.streamed_span
        scope.streamed_span = span

        def restore_streamed_span() -> None:
            scope.streamed_span = previous_streamed_span

        return restore_streamed_span

    previous_span = scope.span
    scope.span = span

    def restore_span() -> None:
        scope.span = previous_span

    return restore_span


def _request_data(
    client: "sentry_sdk.client.BaseClient", request: "AWSRequest"
) -> "Dict[str, Any]":
    parsed_url = None
    if request.url is not None:
        with capture_internal_exceptions():
            parsed_url = parse_url(request.url, sanitize=False)

    data: "Dict[str, Any]" = {}

    if has_span_streaming_enabled(client.options):
        data.update(get_url_attributes(client, parsed_url))
        if request.method is not None:
            data[SPANDATA.HTTP_REQUEST_METHOD] = request.method

        return data

    if parsed_url:
        data["aws.request.url"] = parsed_url.url
        data[SPANDATA.HTTP_QUERY] = parsed_url.query
        data[SPANDATA.HTTP_FRAGMENT] = parsed_url.fragment

    if request.method is not None:
        data[SPANDATA.HTTP_METHOD] = request.method

    return data


def _sentry_request_created(request: "AWSRequest", **kwargs: "Any") -> None:

    client = sentry_sdk.get_client()
    if client.get_integration(IDENTIFIER) is None:
        return

    span: "Optional[ClientSpan]" = _current_client_span.get(None)
    data = _request_data(client, request)

    if span is not None:
        if isinstance(span, StreamedSpan):
            span.set_attributes(data)
        else:
            span.update_data(data)

        # request.context is an open-ended data-structure
        # where we can add anything useful in request life cycle.
        request.context["_sentrysdk_span"] = span

    add_http_breadcrumb(None, data)


def _sentry_before_sign(
    request: "AWSRequest", signature_version: "Any", **kwargs: "Any"
) -> None:

    client = sentry_sdk.get_client()
    if client.get_integration(IDENTIFIER) is None:
        return

    with capture_internal_exceptions():
        # presigned requests are executed later by another caller. Adding propagation
        # headers here would make those headers part of the signature, requiring the caller to reproduce the same values.
        if isinstance(signature_version, str) and signature_version.endswith(
            ("-query", "-presign-post")
        ):
            return

        if request.url is None or not should_propagate_trace(client, request.url):
            return

        def _replace_header(request: "AWSRequest", key: str, value: str) -> None:
            """
            Botocore's `HTTPHeaders` inherits from `email.message.Message`, where:
                headers["foo"] = "old"
                headers["foo"] = "new"
            produces two fields: {"foo": "old", "foo": "new"}. So delete existing
            fields before assigning replacement.
            """
            if key in request.headers:
                del request.headers[key]
            request.headers[key] = value

        # use span associated with this botocore request
        span = request.context.get("_sentrysdk_span")

        headers = sentry_sdk.get_current_scope().iter_trace_propagation_headers(
            span=span
        )
        for header_name, header_value in headers:
            if header_name != BAGGAGE_HEADER_NAME:
                # normal headers (e.g. `sentry-trace`) are non-shared, so replace stale values
                _replace_header(request, header_name, header_value)
                continue

            # merge existing `baggage` values under single header
            existing_values = request.headers.get_all(BAGGAGE_HEADER_NAME, [])
            combined_baggage = {
                BAGGAGE_HEADER_NAME: ",".join(str(value) for value in existing_values)
            }
            # preserve third-party baggage, replace stale `sentry-*` values
            add_sentry_baggage_to_headers(combined_baggage, header_value)
            _replace_header(
                request, BAGGAGE_HEADER_NAME, combined_baggage[BAGGAGE_HEADER_NAME]
            )


def _finish_span(
    span: "ClientSpan",
    error: "Optional[BaseException]" = None,
) -> None:
    with capture_internal_exceptions():
        if not isinstance(span, StreamedSpan):
            if error is not None:
                span.set_status(SPANSTATUS.INTERNAL_ERROR)
            span.finish()
            return

        if error is None:
            span.end()
        else:
            span.__exit__(type(error), error, error.__traceback__)


def _get_streaming_body(parsed: "Dict[str, Any]") -> "Optional[StreamingBody]":
    """Return the response member holding the streamed payload, if there is one."""
    for value in parsed.values():
        if isinstance(value, StreamingBody):
            return value

    return None


def _instrument_streaming_body(span: "ClientSpan", parsed: "Dict[str, Any]") -> bool:
    """
    Track the consumption of a streamed response body in a child span of the client
    call's `span`, finishing both once the body is consumed.

    Returns whether the response holds a streamed body.
    """
    if isinstance(span, NoOpStreamedSpan):
        return False

    body = _get_streaming_body(parsed)
    if body is None:
        return False

    streaming_span: "ClientSpan"
    if isinstance(span, StreamedSpan):
        streaming_span = sentry_sdk.traces.start_span(
            name=span.name,
            # `parent_span` is set explicitly to the boto span.
            parent_span=span,
            # avoid making the streaming span the current span on the scope since the application might
            # keep `StreamingBody` open before reading it. Otherwise: 1. when the streamingspan ends it
            # could restore the parent span on the scope, breaking the parent-child relation of newly
            # created spans; 2. newly created spans would be attached to the streaming span.
            active=False,
            attributes={
                "sentry.op": OP.HTTP_CLIENT_STREAM,
                "sentry.origin": ORIGIN,
            },
        )
    else:
        streaming_span = span.start_child(
            op=OP.HTTP_CLIENT_STREAM,
            name=span.description,
            origin=ORIGIN,
        )

    orig_close = body.close
    raw_stream = body._raw_stream  # type: ignore[attr-defined]
    orig_raw_close = raw_stream.close
    finished = False
    read_in_progress = False

    def finish_span(error: "Optional[BaseException]" = None) -> None:
        nonlocal finished
        if finished:
            return

        finished = True
        _finish_span(streaming_span, error)
        _finish_span(span, error)

    def content_length_reached() -> bool:
        content_length = getattr(body, "_content_length", None)
        amount_read = getattr(body, "_amount_read", None)
        return (
            content_length is not None
            and amount_read is not None
            and amount_read >= int(content_length)
        )

    def instrument_read_method(
        orig_read: "Callable[..., Any]", stream_consumed: "Callable[..., bool]"
    ) -> "Callable[..., Any]":
        """
        Wrap a reading method of the body, finishing the spans once the method's
        return value tells that the whole body has been read.
        """

        def sentry_streaming_body_read(*args: "Any", **kwargs: "Any") -> "Any":
            nonlocal read_in_progress
            read_in_progress = True
            try:
                read_return_value = orig_read(*args, **kwargs)
                with capture_internal_exceptions():
                    if (
                        stream_consumed(read_return_value, *args, **kwargs)
                        or content_length_reached()
                    ):
                        finish_span()
                return read_return_value
            except BaseException as error:
                finish_span(error)
                raise
            finally:
                read_in_progress = False

        return sentry_streaming_body_read

    def read_consumed_stream(chunk: bytes, amt: "Optional[int]" = None) -> bool:
        return amt is None or amt < 0 or (amt > 0 and not chunk)

    def readinto_consumed_stream(amount_read: int, b: "Any") -> bool:
        return len(b) > 0 and not amount_read

    def readlines_consumed_stream(lines: "List[bytes]") -> bool:
        return True

    stream_consumed_checks: "Dict[str, Callable[..., bool]]" = {
        "read": read_consumed_stream,
        "readinto": readinto_consumed_stream,
        "readlines": readlines_consumed_stream,
    }

    def sentry_streaming_body_close(*args: "Any", **kwargs: "Any") -> None:
        try:
            orig_close(*args, **kwargs)
            finish_span()
        except BaseException as error:
            finish_span(error)
            raise

    def sentry_raw_stream_close(*args: "Any", **kwargs: "Any") -> None:
        try:
            orig_raw_close(*args, **kwargs)
            if not read_in_progress:
                finish_span()
        except BaseException as error:
            finish_span(error)
            raise

    try:
        # StreamingBody.__exit__ closes `_raw_stream` directly, bypassing
        # StreamingBody.close(), so both levels need to be instrumented.
        raw_stream.close = sentry_raw_stream_close
        for method_name, stream_consumed in stream_consumed_checks.items():
            orig_read = getattr(body, method_name)
            setattr(
                body, method_name, instrument_read_method(orig_read, stream_consumed)
            )
        body.close = sentry_streaming_body_close  # type: ignore
    except Exception:
        finish_span()
        raise

    return True


def _instrumented_api_call(
    service_id: "ServiceId",
    operation_name: str,
    make_api_call: "Callable[[], Any]",
) -> "Any":
    """
    Record one client method call in a single span, covering every request botocore
    makes for it and, if the response holds a streamed body, its consumption.
    """
    client = sentry_sdk.get_client()
    if client.get_integration(IDENTIFIER) is None:
        return make_api_call()

    span = _start_client_span(client, service_id, operation_name)
    if span is None:
        return make_api_call()

    deactivate_span = _activate_span(span)
    token = _current_client_span.set(span)
    try:
        parsed = make_api_call()
    except BaseException as error:
        deactivate_span()
        _finish_span(span, error)
        raise
    finally:
        _current_client_span.reset(token)

    deactivate_span()

    body_is_streamed = False
    with capture_internal_exceptions():
        body_is_streamed = _instrument_streaming_body(span, parsed)

    if not body_is_streamed:
        _finish_span(span)

    return parsed

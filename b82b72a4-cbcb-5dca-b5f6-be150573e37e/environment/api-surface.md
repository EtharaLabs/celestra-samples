# Public API surface of the pinned checkout

This reference lists public identifiers the pinned checkout exposes, so the behaviour they name
is visible without reading the package's sources. The pin is the one `Dockerfile` declares:
sentry-python at `500f10e79e783754b0dae92119139d2db212602e`. Everything below is public surface
of that package at that commit; the existing behaviour it names must keep working.

## Trace propagation headers

- `sentry-trace` is the distributed-tracing header name, exported as
  `SENTRY_TRACE_HEADER_NAME` in `sentry_sdk/tracing.py`.
- `baggage` is the W3C baggage header the SDK reads and writes alongside it, exported as
  `BAGGAGE_HEADER_NAME`.

## Span fields

- `description` is the span description.
- `origin` records which integration created the span, and `sentry.origin` is the same value as
  it appears among a span's attributes.
- `sentry.op` is the span operation as it appears among a span's attributes; the operation
  constants themselves are exported on `sentry_sdk.consts.OP`.
- `attributes` is the mapping of span attributes.
- `auto.http.boto3` is the span origin the boto3 integration sets, in the SDK's
  `auto.<category>.<integration>` origin form.

## HTTP and URL attributes

- `url.query` carries a request URL's query component.
- `url.fragment` carries a request URL's fragment component.
- `aws.request.url` carries the request URL recorded for an AWS call.
- `localhost` is the default host the SDK's own transports and tests address.

## Client hooks and events

- `before-send` is the hyphenated name of the `before_send` client hook, which sees an event
  before it is sent and may drop or alter it.
- `message` is the event field carrying a captured message.

## Context managers

- `__enter__` is the context-manager protocol method the SDK's span and scope helpers implement.

## Top-level SDK functions

- `capture_message` is the top-level `sentry_sdk.capture_message` entry point that records a
  message event.
- `start_transaction` is the top-level `sentry_sdk.start_transaction` entry point that opens a
  tracing transaction; `transaction` is the event type string such a root span reports.
- `continue_trace` is the top-level `sentry_sdk.continue_trace` helper that resumes an incoming
  distributed trace from headers.
- `flush` is the client/`Hub` method that drains buffered events to the transport.

## Integrations

- `StdlibIntegration` is the `sentry_sdk.integrations.stdlib.StdlibIntegration` that instruments
  the standard-library HTTP client; `auto.http.stdlib.httplib` is the span origin it records for an
  instrumented `http.client` request.
- `Boto3Integration` is the `sentry_sdk.integrations.boto3.Boto3Integration` that instruments
  botocore/boto3 calls.
- `aws.s3.ListObjects` is a representative span name the boto3 integration produces for an S3
  `ListObjects` operation (`aws.<service>.<Operation>` form).

## boto3/botocore public symbols

- `Session` is `boto3.session.Session`, the entry point that creates service clients.
- `Config` is `botocore.config.Config`, the client configuration object.
- `AWSResponse` is `botocore.awsrequest.AWSResponse`, the response object botocore returns.
- `AWSHTTPConnection` is the botocore HTTP connection class the stdlib integration observes.
- `ClientError` and `EndpointConnectionError` are the public `botocore.exceptions` raised for a
  failed AWS API call and an unreachable endpoint, respectively.
- `_get_aws_sigv4_signed_headers_from_authorization_header` and
  `_get_aws_sigv4_signed_headers_from_url_query_string` are the SDK helpers that recover the
  SigV4-signed headers of an AWS request from its `Authorization` header and from its URL query
  string. The signing scheme uses the `vendor=value` token form inside those headers.

## HTTP breadcrumb and URL fields

- A captured HTTP breadcrumb records the response `reason` phrase alongside its status.
- `url.full` is the full request URL recorded on an HTTP span.
- `http.query` and `http.fragment` are the query and fragment components recorded for an HTTP
  request span.
- `Authorization` is the request header whose presence and signed form the AWS HTTP tests assert.

## Trace propagation values

- `sentry-trace_id=` is the field prefix that appears when a `sentry-trace` value is rendered into
  baggage; a `sentry-trace_id=stale` value models an incoming trace id that the SDK must not adopt
  blindly.
- `dd-origin=synthetics` is a third-party (Datadog) baggage member the SDK carries through
  untouched.
- `custom parent` denotes a caller-supplied parent span the propagation tests attach to.
- `manual` is the origin the SDK records for a span a user opened by hand (the
  `auto.<category>.<integration>` origin is reserved for integration-created spans).

## tracing_utils

- `tracing_utils` is the `sentry_sdk.tracing_utils` module; `MATCH_ALL` is its wildcard sentinel
  that matches every trace-propagation target. `add_http_request_source_with_pinned_timestamps`
  names the request-source behaviour an HTTP span records with pinned timestamps.

## Test-suite public contract (pinned checkout's own `tests/`)

These names are part of the pinned checkout's committed test suite under
`tests/integrations/stdlib` and `tests/integrations/boto3`, which the graded tests reuse:

- `ApproxDict` is the test helper (from `tests.conftest`) that compares a dict allowing extra keys.
- `create_mock_http_server` and `get_free_port` are the stdlib-integration test helpers that start
  a throwaway HTTP server on a free port.
- `read_fixture` and `MockResponse` are the boto3-integration test helpers that load a canned AWS
  response fixture and present it as a response object.
- `httplib_helpers` is the `tests/integrations/stdlib/httplib_helpers` package (file
  `httplib_helpers/helpers.py`, module `httplib_helpers.helpers`) whose
  `get_request_with_connection` helper issues a request over a supplied connection.
- `tests.integrations.stdlib.test_httplib` is the upstream module path of the stdlib HTTP tests.
- `foo.txt` and `bar.txt` are the canned S3 object keys the boto3 tests list and fetch.

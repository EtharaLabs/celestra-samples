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
- `reason` is a field the stdlib-HTTP (`httplib`/`http.client`) breadcrumb records in its `data`
  mapping, holding the response's HTTP reason phrase (for example `"OK"` for a 200), beside the
  method, status code, and URL the same breadcrumb records.

## Client hooks and events

- `before-send` is the hyphenated name of the `before_send` client hook, which sees an event
  before it is sent and may drop or alter it.
- `message` is the event field carrying a captured message.

## Context managers

- `__enter__` is the context-manager protocol method the SDK's span and scope helpers implement.

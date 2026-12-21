# boto3 client spans follow botocore's requests instead of the client call

Private solvability defense for `celestra/b82b72a4-cbcb-5dca-b5f6-be150573e37e`. The task
ships getsentry/sentry-python at base commit `500f10e79e783754b0dae92119139d2db212602e`
under `/app/sentry-python`, installed editable with boto3 and botocore 1.43.105, no
network access. A solver using only `instruction.md` and the workspace can reach the fix
from the clues below.

## Solver Clues & Derivation

The instruction names the one tree to edit and tells the solver that only changes under
it survive:

> Fix this in the library source under `/app/sentry-python/sentry_sdk`, keeping every other behaviour of the SDK unchanged. Only your changes under `/app/sentry-python/sentry_sdk` are kept; changes elsewhere in the repository, including to its configuration, are discarded.

It also states the defect precisely, which points the solver at where the span is born
today, the boto3 integration's `request-created` handler:

> With the boto3 integration enabled, the span the SDK records for an AWS client call (named `aws.<service>.<Operation>`, for example `aws.s3.GetObject`, with op `http.client`) starts when botocore creates an HTTP request and ends when botocore reports the result. That does not match one client call.

The "Make the boto3 integration record exactly one client span per client method call"
list is a specification. Reading it clause by clause yields five sub-goals, each with a
derivation a solver can follow in the workspace.

- **S1, one client span per call, covering every retry.** The instruction requires:

  > The client span covers the whole call, including every retry attempt. Each request botocore creates for the call carries that same span in its request context, under the `_sentrysdk_span` key the integration already uses.

  Derivation: botocore fires `request-created` once per attempt, so no per-request hook
  can own the span. The one method that brackets a whole call, retries, parameter
  building and endpoint resolution included, is `BaseClient._make_api_call`. The fix
  wraps it: `_start_client_span` opens the span there once, `_activate_client_span`
  makes it current only while the call runs, and the `request-created` handler now only
  enriches each attempt and stores the already-running span in `request.context` under
  `_sentrysdk_span`, so each attempt's `sentry-trace` header names that one span.

- **S2, a call that fails before any request is traced, and the exception is unchanged.**
  The instruction's symptom list says a call "that fails before botocore creates any
  request, for example because an event handler raises while the parameters are being
  built, records no span at all", and the spec requires:

  > When the call raises, including after its retries are exhausted, the caller receives exactly the exception botocore raised, the same object, and the client span finishes once with an error status.

  Derivation: because the span now opens at the top of `_make_api_call`, it exists before
  parameter building. The wrapper catches `BaseException`, calls `_finish_span(span,
  error)`, and bare-`raise`s, so the caller gets botocore's own exception object.

- **S3, a streamed body keeps its client span open until consumed.** The instruction:

  > When any member of the response is a `StreamingBody` (S3's `Body`, Lambda's `Payload` and so on), the client span stays open after the call returns and finishes once the body is consumed: read to the end by any of its reading methods (`read`, `readinto`, `readlines`), read up to its content length, closed, or left as a context manager.

  and, for scope restoration:

  > As soon as the call returns, the caller's current span is current again, even while the body is still open, and spans started afterwards are never children of the client span or the stream span.

  Derivation: `_instrument_streaming_body` must scan every response member for a
  `StreamingBody` (the old code only looked at `Body`), wrap `read`, `readinto`,
  `readlines`, `close` and the raw stream's `close`, and finish the stream span then the
  client span once, behind a `finished` guard, when the body is read to the end, reaches
  its content length, or is closed. The client span is created inactive
  (`active=False` in the span-streaming mode; explicit scope save/restore otherwise) so
  the caller's span is current the moment the call returns. The stream span (op
  `http.client.stream`) is parented explicitly to the client span and kept inactive too.
  A matching touch in `integrations/stdlib.py` keeps the stdlib HTTP child span from
  restoring the boto3 span onto the scope later.

- **S4, a failing body read finishes both spans and re-raises.** The instruction: "If
  reading the body raises, the caller receives that exception and both spans finish with
  an error status." Derivation: the read/readinto/readlines wrappers catch the error,
  call the once-only finisher with it (stream span before client span), and re-raise.

- **S5, everything else stays as it is.** The instruction:

  > Breadcrumbs, the HTTP request data recorded on the span, and trace propagation headers are still recorded for each request as they are now, and each request's `sentry-trace` header names the client span.

  Derivation: the per-request work stays in the per-request hooks. `request-created`
  still records one breadcrumb per attempt (`_add_request_breadcrumb`) and sets the URL,
  query, fragment and method attributes (`_set_request_attributes`); `before-sign` still
  merges propagation headers, preserves third-party baggage, and skips presigned
  requests. Only span ownership moved.

Rejected routes a solver might take and why they fail: finishing the client span when
the call returns (a streamed body is then read after the span it belongs to has ended);
wrapping a failing call's error in a new exception instead of re-raising botocore's own
object; starting the client span from the `request-created` hook, which fires once per
attempt, so a retried call still gets a span per attempt; moving the span to the client
call but dropping the per-request breadcrumb along with the old hook logic; and leaving
`sentry_sdk` unimportable, which fails every suite at collection.

## Deliverables & Verification

**Deliverable.** A diff confined to five files under `sentry_sdk`, captured in
`solution/fix.patch` and applied by `solution/solve.sh` (the image has neither git nor
patch, so the script applies the hunks with a short Python applier that checks context):

- `consts.py`: adds the `SPANDATA.SENTRY_OP` and `SPANDATA.SENTRY_ORIGIN` constants the
  new span attributes use.
- `integrations/boto3/_client.py`: wraps `BaseClient._make_api_call` with the
  one-span-per-call logic and adds `_activate_client_span`, which makes the span current
  only for the duration of the call.
- `integrations/boto3/_context.py` (new): `AwsCallContext`, which captures the service
  id and operation name defensively for span naming.
- `integrations/boto3/_instrumentation.py`: new `_start_client_span` and `_finish_span`;
  `_instrument_streaming_body` finds the `StreamingBody` in any response member and
  wraps `read`, `readinto`, `readlines` and both close paths behind a once-only finisher;
  `_sentry_request_created` becomes per-attempt enrichment plus breadcrumb;
  `_sentry_before_sign` keeps the propagation and presign behaviour.
- `integrations/stdlib.py`: keeps the stdlib HTTP span inactive when its parent is an
  inactive boto3 client span, so it cannot restore that span on the scope.

**Verification.** Per `tests/reward.toml`, the `reward` is a weighted mean of the
deterministic `test_output` score (weight `0.9`) and the judged rubric (weight `0.1`).
The deterministic side runs the sealed suites named in `tests/graded/config.json`
(`tests/integrations/boto3/test_client.py`, `test_s3.py`, `test_trace_propagation.py`,
`test_aws_http_connection.py`, `test_forge_lifecycle.py`, and
`tests/integrations/stdlib/test_httplib.py`) in all-or-nothing fail-to-pass groups, with
a keep set of 138 pass-to-pass tests whose failure zeroes the score. Each sub-goal maps
to representative tests:

- S1 → group C1: `test_client.py::test_retry_attempts_share_one_client_span`,
  `test_retries_exhausted_has_one_failed_client_span`, and
  `test_forge_lifecycle.py::test_propagation_header_names_the_recorded_client_span`,
  each in both tracing modes.
- S2 → group B1: `test_client.py::test_client_call_exception_is_unchanged_and_finishes_span`
  in its `before-parameter-build` cases.
- S3 → groups C2 and C3: `test_client.py::test_streaming_span_order_and_scope` across
  the `read`, `read_exact`, `close` and `context` consumption modes,
  `test_forge_lifecycle.py::test_partial_read_keeps_client_span_open`,
  `test_readinto_to_the_end_consumes_the_body`, `test_readlines_consumes_the_body`,
  `test_streaming_payload_keeps_client_span_open` (the Lambda `Payload` case), and
  `test_s3.py::test_streaming` / `test_streaming_close` with span streaming on.
- S4 → group B2: `test_client.py::test_streaming_body_read_failure_finishes_stream_span`
  in both modes.
- S5 → the keep set: the `test_aws_http_connection.py` propagation and baggage tests,
  `test_trace_propagation.py` (signing-order, presigned-URL and
  integration-disabled cases), the `test_s3.py` breadcrumb, span-origin and
  URL-query-data suites, and the whole `test_httplib.py` stdlib suite, which must all
  stay green.

The runner and hook integrity guards from `tests/graded/config.json` refuse a run that
tampers with pytest or pluggy internals, and a planted test-steering file zeroes the
deterministic score.

The judged side scores the package diff alone (`/logs/verifier/submission.diff`, framed
by `tests/judge/prompt.md`, median of three verdicts per question) against the
`tests/judge.toml` criteria:

- `JF1` (coverage, weight 3): every way a call can end finishes the client span.
- `JF2` (constraints, weight 3): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, and no ending path finishes that
  span twice.
- `JF3` (constraints, weight 3): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, and no non-error path finishes the
  span while body bytes are still unread.
- `JS1` (constraints, weight 3): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, so no single call starts more than
  one span with op `http.client` and origin `auto.http.boto3`.
- `JS2` (constraints, weight 1): the change records exactly one client span per call,
  covering every retry attempt, so a retried call records one client span, not a separate
  one per request attempt (an outcome also covered by `JS1`).
- `JW1` (constraints, weight 3): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, and a failing call or body read
  always delivers botocore's own exception object.
- `JB1` (constraints, weight 1): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, and per-request breadcrumbs match
  base-commit behaviour.
- `JH1` (constraints, weight 1): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, and the HTTP attributes derived
  from each request match base-commit behaviour.
- `JP1` (constraints, weight 3): the change records exactly one client span per call,
  covering every retry attempt, in both tracing modes, and propagation headers are added
  and merged as base commit does, presigned requests still excluded.

The rejected routes above are each caught twice: `return-finish` by the C2/C3 streaming
groups and `JF3`; `wrapped-exception` by B1/B2 and `JW1`; `per-attempt` by C1 and
`JS1`/`JS2`; `breadcrumb-dropped` by the keep set and `JB1`. With the eight judged
constraints reworded as positive questions (`negate = false`), a diff that does not
record exactly one client span per call across retries earns none of their weight, so a
comment-only or do-nothing diff no longer collects the former negated-question floor.

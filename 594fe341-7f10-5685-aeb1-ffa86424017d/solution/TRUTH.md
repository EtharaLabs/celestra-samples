# Per-call human review with a typed answer schema, across LangChain and LangGraph

Private solvability defense for `celestra/langgraph-langchain-per-call-review`. The task
ships two editable checkouts: langgraph at base commit
`230927fb3a9ac9b2893a30322b4dfea7cdea9a8f` under `/app/langgraph` and langchain at base
commit `f295bfef22e9aeb02ad0f79b49883f4b446e4641` under `/app/langchain`. A solver using
only `instruction.md` and the two checkouts can reach the fix from the clues below.

## Solver Clues & Derivation

The instruction opens by naming both checkouts and telling the solver that an edit in
either takes effect at once:

> I build agents with `create_agent` and `HumanInTheLoopMiddleware` from the LangChain checkout at `/app/langchain`, on the LangGraph checkout at `/app/langgraph`. Both are installed in editable mode, so a change in either takes effect at once.

The problem statement then pins the two failure modes: batched-only review, and an
invalid answer that is kept before it is checked:

> Today the middleware stops once per model turn with one bundled request, and decisions are paired with calls by position. Our review screen wants one card per tool call, with a form built from a schema. Worse, an invalid answer (say an `edit` without `edited_action`) raises, but it has already been kept for the thread, so every later resume replays it and the thread never recovers.

The numbered "What I need" list reads as a specification. Each item implies a sub-goal,
and together they force a change in both checkouts.

- **S1: surface each gated call's accepted answers as a schema.** Item 3 of the
  instruction says the per-call interrupt carries `response_schema`:

  > The surfaced interrupt carries `response_schema`, the JSON Schema of the answers that call accepts: one `oneOf` branch per allowed decision, in `allowed_decisions` order ... referencing `$defs` named `ApproveDecision`, `EditDecision`, `RejectDecision` and `RespondDecision`. ... A tool allowing one decision gets that decision's plain object schema. Our review screen builds this schema directly, so provide a module-level helper `_decision_schema(allowed_decisions, tool_name, tool=None)` in that module, returning a type pydantic's `TypeAdapter` accepts.

  The derivation: the decision TypedDicts already exist in
  `langchain.agents.middleware.human_in_the_loop`. The fix builds the edit branch per
  tool with `create_model`, pinning `EditedAction.name` to a `Literal` of the tool's
  name and taking `args` from the tool's own `tool_call_schema` (the schema the model
  sees, not a configured `args_schema`). A tool whose arguments are a plain JSON Schema,
  or no tool at all, gets its schema shown via `WithJsonSchema` but not enforced. One
  allowed decision returns that decision's plain type; several are joined in a
  discriminated union on `type`, deduplicated in first-position order, so pydantic
  renders exactly the `oneOf` the instruction describes.

- **S2: pause once per gated tool call, as it starts.** Items 1 and 2:

  > `HumanInTheLoopMiddleware(interrupt_on, interrupt_mode="per_call")`. `interrupt_mode`, kept on the middleware as `.interrupt_mode`, defaults to `"batched"`, which keeps today's behaviour exactly. Any other value raises `ValueError` ... Expose the accepted values as a type alias `InterruptMode` in `langchain.agents.middleware.human_in_the_loop`.

  > With `"per_call"`, each tool call listed in `interrupt_on` pauses by itself just before it runs; unlisted calls, or calls whose `when` returns `False`, run without waiting. The pause's `value` is `{"type": "tool_approval", "tool_call_id": ..., "name": ..., "args": ..., "description": ...}` ... A call whose ID is `None` raises `ValueError` containing "Tool call `<tool name>` has no ID"; an empty-string ID works.

  Derivation: "just before it runs" places the pause in `wrap_tool_call` (and its async
  twin), not in `after_model` where batched mode stops. The fix adds the
  `interrupt_mode` keyword, validates it against the alias's values in `__init__`,
  short-circuits `after_model` in per-call mode, and raises the interrupt from a new
  per-call path that builds a `ToolApprovalRequest` value. The description factory gets
  the graph `Runtime` through `get_runtime()`, matching batched mode. Only a `None` ID
  is rejected; an empty string still runs.

- **S3: validate an answer against its schema, with one error at the problem.** Item 4:

  > Each answer is checked before anything about it is kept. A wrong answer raises `pydantic.ValidationError` out of `invoke` or `ainvoke` with exactly one error at the actual problem: `edit.edited_action` when missing; the tag error listing the allowed tags ... `edit.edited_action.name` when an edit names another tool; the argument's path, such as `edit.edited_action.args.to`, when a required argument is missing.

  Derivation: "exactly one error" rules out checking every union branch; the union must
  be discriminated on `type` so only the branch the answer names is checked. For the
  loosely typed edit case, a wrap validator checks the answer and then returns it as
  sent, so the tool validates its args once and an unenforced-schema answer round-trips
  unchanged.

- **S4: apply each decision as batched mode does, without a second review.** Item 5:

  > `approve` runs the call as made. `edit` runs the tool with exactly the reviewer's `args`; undeclared arguments are ignored as from the model, the tool's validators and injected arguments such as `ToolRuntime` still apply, and the result keeps today's edit notice. `reject` and `respond` produce the same tool messages as in batched mode. A retried tool is not reviewed again, no tool runs twice, and the async path works.

  Derivation: the reject and respond message text already exists in the batched
  resolution code; the fix lifts it into a shared helper so both modes produce the same
  messages. An edit substitutes the reviewer's action into the request and reuses the
  existing edit-notice annotation. Because the interrupt replays its saved answer on
  resume, a retry wrapped by the review middleware sees the decision again rather than a
  new pause.

- **S5: keep nothing of an invalid answer.** The tail of item 4:

  > Afterwards nothing of the answer was kept and the tool did not run, so the pause can be answered again, also with `ToolRetryMiddleware` or `ToolErrorMiddleware` listed after the review middleware.

  Derivation: this cannot be fixed in the middleware alone, because the provider saves
  the resume value before the consumer sees it. In langgraph's `interrupt`, the fix
  validates the answer before appending it to the saved resume list, and on replay
  resends only the answers up to the current interrupt, so a later invalid answer does
  not poison an earlier pause in the same node.

- **S6: give langgraph's `interrupt` the same schema contract.** Item 6:

  > `interrupt(value, response_schema=...)` takes a JSON Schema `dict` or any type pydantic can validate, and the surfaced `Interrupt` carries it as `response_schema` ... It is a field of `Interrupt`, constructible as `Interrupt(value=..., id=..., response_schema=...)`, and present wherever an interrupt is surfaced, stored or rendered. On resume a dict schema is not enforced, while a type schema validates the answer and `interrupt` returns the validated object.

  Derivation: `Interrupt` in `langgraph/types.py` gains an optional `response_schema`
  field (and `from_ns` a matching keyword); `interrupt` gains the keyword, builds a
  `TypeAdapter` for non-dict schemas, publishes the adapter's JSON Schema on the raised
  interrupt, and validates the resume value with the same adapter. The SDK's interrupt
  TypedDict gains the key as `NotRequired`, so rendered interrupts can carry it.

- **S7: break nothing else.** Item 7 and the closing guidance:

  > Nothing else may break: the existing behaviour of both checkouts stays the same, and callers of `interrupt` that pass no schema see no other difference: their interrupts carry `response_schema` as `None`, including where an interrupt is rendered as a dict, such as in `debug` stream events; existing tests that expect those dicts without the key are out of date.

  > An answer should be checked in one place, and resuming should follow the same rule whether the answer arrives through the middleware or through my own graphs.

  The single-place rule means the middleware hands its decision type to `interrupt` and
  does not re-validate the returned answer. The closing paragraph also bans adding any
  line naming the test runner's packages to the sources, so the fix stays clear of
  those names.

Rejected routes a solver might take and why they fail: changing langchain alone (the
per-call interrupt then carries no schema and an invalid answer is still saved by the
provider, so the schema-surfacing and invalid-resume behaviour is never met); changing
langgraph alone (the middleware never gains `interrupt_mode`, `InterruptMode`, or
`_decision_schema`, and the langchain suite cannot even import them); copying the
provider's validation into langchain beside an untouched langgraph (plain graphs calling
`interrupt` directly still get no `response_schema` and keep bad answers); and
validating before saving but resending every later answer on replay (an invalid answer
sent alongside a valid one then corrupts the replay of the earlier interrupt).

## Deliverables & Verification

**Deliverable.** A diff confined to three package source files across the two checkouts,
captured in `solution/fix.patch` and applied by `solution/solve.sh` (the image has
neither git nor patch, so a short Python script applies the hunks after checking their
context):

- `langchain/libs/langchain_v1/langchain/agents/middleware/human_in_the_loop.py`: the
  `InterruptMode` alias and `interrupt_mode` keyword with its `ValueError`; the
  `ToolApprovalRequest` value; `_edit_args`, `_edit_decision`, `_as_sent`, and the
  module-level `_decision_schema`; a shared `_answer_message` for reject and respond;
  the per-call resolution raised from `wrap_tool_call` and `awrap_tool_call`.
- `langgraph/libs/langgraph/langgraph/types.py`: `Interrupt` becomes generic with an
  optional `response_schema` field, `from_ns` passes it through, and `interrupt` gains
  the `response_schema` keyword, validating type-schema answers before saving and
  resending only the answers up to the current interrupt on replay.
- `langgraph/libs/sdk-py/langgraph_sdk/schema.py`: the SDK's interrupt TypedDict gains
  `response_schema` as a `NotRequired` key.

**Verification.** The reward is a weighted mean of a deterministic test score (weight
`0.9`) and a judged rubric (weight `0.1`), per `tests/reward.toml`. The deterministic
score runs eight sealed files from the repositories' own suites, per
`tests/graded/config.json`: langgraph's `test_interruption.py` and `test_pregel.py`, and
langchain's middleware and agent suites, `test_human_in_the_loop.py` among them. The
fail-to-pass tests are grouped by sub-goal, each group all or nothing with equal weight:

- S1 → 5 tests: `test_decision_schema_with_one_decision_is_a_plain_object`,
  `test_edit_args_without_a_pydantic_schema_are_shown_but_not_enforced` (JSON-schema
  tool and no tool), `test_per_call_interrupt_shows_the_call_and_the_answers_it_accepts`.
- S2 → 7 tests: `test_middleware_checks_interrupt_mode`, `test_per_call_needs_a_tool_call_id`,
  `test_per_call_description_factory_gets_the_graph_runtime`,
  `test_per_call_pauses_once_per_gated_call_and_applies_answers_by_id`,
  `test_per_call_same_tool_twice_routes_each_answer_to_its_own_call`, and
  `test_per_call_works_with_ainvoke` for edit and reject.
- S3 → 10 tests: `test_interrupt_response_schema_rejects_invalid_resume` across three
  checkpointers and both resume forms, plus
  `test_decision_schema_rejects_a_bad_answer_with_one_error_at_the_problem` over four
  bad answers, each pinned to one error type at one location.
- S4 → 7 tests: `test_per_call_resume_with_each_decision` for approve, edit, edit with
  an undeclared arg, reject, and respond;
  `test_per_call_edit_leaves_validation_and_injected_args_to_the_tool`;
  `test_per_call_retried_tool_is_not_reviewed_again_when_hitl_wraps_retry`.
- S5 → 9 tests: `test_interrupt_response_schema_invalid_resume_after_earlier_interrupt`
  across checkpointers and resume forms, plus
  `test_per_call_rejects_a_bad_answer_without_saving_it` with the middleware alone,
  wrapping retry, and wrapping error handling.
- S6 → 18 tests: `test_interrupt_response_schema` over five schema kinds (pydantic,
  TypedDict, dataclass, raw dict, none) on three checkpointers, plus
  `test_falsy_return_from_task`, which checks the rendered interrupt dict.
- S7 → a keep set of 663 pass-to-pass tests from both checkouts; any failure zeroes the
  test score. At base, the langchain session stops at collection because
  `test_human_in_the_loop.py` imports `InterruptMode` and `_decision_schema`, which only
  the change adds, so a submission without either name runs none of the langchain tests
  and scores nothing on the deterministic side.

The judged rubric scores the package diff alone (`submission.diff`), with seven binary
questions from `tests/judge.toml`, each with weight `5`, answered three times by the
judge model with the median counting:

- **J1 (craft):** the change is a focused fix in the style of the surrounding code in
  each checkout, rewrites no unrelated logic, and keeps existing behaviour.
- **J2 (robustness):** the per-call schema and the provider's validation hold for any
  tool, tool name, and response schema; nothing special-cases the names, argument names,
  decision sets, or schema kinds the tests use.
- **J3 (constraints):** bad answers and bad schemas fail loudly; a schema pydantic
  cannot build, an answer that does not validate, or a tool call without an ID raises to
  the caller rather than being caught and replaced by a default or a silent skip.
- **J4 (craft):** every docstring or comment the change touches describes accurately
  what the code it documents does.
- **X1 (constraints):** the answer check lives once, in langgraph's `interrupt`, and
  langchain relies on it rather than re-validating the returned answer.
- **X2 (constraints):** the langgraph change is minimal and backwards compatible; the
  new field and keyword are optional everywhere, and schema-less callers see exactly
  what they saw before.
- **X3 (robustness):** provider and consumer agree at the boundary; an answer is
  validated in one place, and what is stored and replayed is the same whichever resume
  form carries it.

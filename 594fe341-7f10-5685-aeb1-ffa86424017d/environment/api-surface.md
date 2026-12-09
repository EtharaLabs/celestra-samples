# Public API surface of the pinned checkouts

This reference lists public identifiers the two pinned checkouts expose, so the behaviour they
name is visible without reading the packages' sources. The pins are those `Dockerfile` declares:
langgraph at `230927fb3a9ac9b2893a30322b4dfea7cdea9a8f` and langchain at
`f295bfef22e9aeb02ad0f79b49883f4b446e4641`. Everything below is public surface of those
packages at those commits; the existing behaviour it names must keep working.

## Graph results and streamed chunks

A graph invocation returns a mapping, and `stream()` yields chunks keyed the same way.

- `__interrupt__` carries the interrupts a paused run surfaced, as a tuple of `Interrupt`.
  langgraph's own documentation shows the shape `{'__interrupt__': (Interrupt(...),)}`, and
  `langgraph/_internal/_constants.py` interns the same name as `INTERRUPT`.
- `interrupts` names the interrupts a state snapshot or task record carries.
- `updates` is the stream mode that yields, per step, the writes a node produced, and `update`
  names a single such write.
- `custom` is the stream mode that yields the values a node writes by hand, rather than its state
  writes; `langgraph/types.py` lists it in `StreamMode = Literal[..., "custom"]`, and a node emits
  into it with the `StreamWriter` returned by `langgraph.config.get_stream_writer()`. Streamed on
  its own, `stream_mode="custom"` yields each written value directly; combined with other modes,
  each chunk is a `(mode, value)` pair whose first element is the string `"custom"`.
- `previous` is the state the functional API hands a run from its prior checkpoint.
- `metadata` carries the metadata recorded beside a checkpoint or event.
- `parents` names the parent checkpoint namespaces of a checkpoint.
- `run_id` identifies a single run inside the emitted events.
- `output` and `Output` name a step's or a runnable's output, the latter as the generic type
  parameter the runnable interfaces declare.
- `workflow` is the chunk key a top-level `@entrypoint()`-decorated function contributes: the
  functional API wraps the function in a `Pregel` graph whose single node is keyed by
  `func.__name__` (`langgraph/func/__init__.py`), so a function written `def workflow(...)`
  streams and returns its own writes under the key `workflow`. The key is always the entrypoint
  function's name, not a fixed string.
- `subagents` is the channel the subagent stream projection publishes, surfaced on `run.subagents`
  as typed handles for nested named agents. `langchain.agents._subagent_transformer.SubagentTransformer`
  seeds it from `init()`, which returns `{"subagents": ...}`, and `create_agent` registers that
  transformer so the channel appears on a run's stream.
- `between` is an ordinary graph state channel: a graph whose state schema declares a `between`
  field exposes it like any other channel, so it is an accepted input key, a key of the returned
  mapping, and a key of the per-channel chunks `stream()` yields. A graph that lists its channels,
  e.g. `stream_channels=["output", "between"]`, streams and returns both under those exact names,
  so an update-mode chunk reads `{"<node>": {"between": ..., "output": ...}}`. The name is the
  schema author's, spelled exactly as declared.

## State schemas

A graph's state schema is a `TypedDict` (or Pydantic model); every field it declares is both an
accepted input key and a key of the returned state, spelled exactly as declared.

- `counter` is such a declared field: a parent graph's state `TypedDict` declares `counter: int`
  beside `foo`, so `counter` is passed in the input mapping and read back from the result under
  the same spelling. The name is the schema author's; a correct run must use the field names the
  schema declares.

## Configuration

- `configurable` is the `RunnableConfig` section carrying user configuration, as in
  `config={"configurable": {...}}`.
- `thread_id` identifies a conversation thread inside `configurable`.
- `checkpoint_id` identifies one checkpoint of that thread.
- `cached` marks a result served from a cache rather than recomputed.

## Checkpoints

- `channel_values` holds the per-channel values a checkpoint stores.

## Messages and tool calls

- `content` is the message content field.
- `tool_calls` lists the tool calls a message requests.
- `method` names the method a structured-output or tool-binding call selects.
- `payload` names the body of an emitted event or request.
- `results` names a collection of per-item outcomes.
- `success` reports whether an operation completed as asked.
- `nested` marks a nested structure or nested run.
- `modified` and `preserved` report whether a value was changed or left as it was.

## Human-in-the-loop review

- `action_requests` lists the actions a paused review asks a human to decide.
- `action_name` names the action a single request concerns.
- `approved` reports an approving decision.
- `task_result` carries the result a resumed task returns.
- `Context` names the runtime context type a graph exposes to its nodes.
- `continue` names the decision to proceed without further review.

## Personally identifiable information

- `PIIMatch` is the record type describing one detected item.
- `credit_card` is one of the detector's categories.
- `location` gives where in the text an item was found.
- `reasoning` carries the explanation recorded with a detection.
- `internal` marks an item the pipeline keeps rather than surfaces.

## Grader configuration

The task runs its graded files against more than one pinned checkout, so the grader configuration
names which checkout each graded file belongs to.

- `repository` is the field each graded-files entry carries, holding the name of the checkout the
  entry's path is resolved against; the grader matches it to a configured checkout's `name` before
  running that file. The value is the checkout's name, spelled exactly as the configuration declares.

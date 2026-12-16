# Classic `mort` tables only work for non-contextual subtables — solvability defense

Private solvability defense for this task. It ships fonttools/fonttools at base commit
`984a5cf614f4b05f0cdd57fc5b5628fd81518805`, installed editable at `/app/fonttools`, with no network
access. A solver using only `instruction.md` and the workspace can reach the fix from the clues
below; everything here is grounded in the shipped files.

## Solver Clues & Derivation

The instruction opens with the observable failure: loading a classic `mort` table whose chain holds
a rearrangement (0), contextual (1), ligature (2) or glyph-insertion (5) subtable dies in
`newTable("mort").decompile(data, font)` with `KeyError: (0, 'MorphSubtable', 'MorphChain')`,
while non-contextual substitution (type 4) already works. The goal is stated in one sentence:

> Make `mort` subtables of all five types decompile, write to TTX, read from TTX and compile, in the
> classic `mort` binary encoding (not the `morx` one).

The instruction also tells the solver where to look, since there is no network:

> Apple's TrueType Reference Manual describes
> both formats; there is no network access, so work from what you know of them and from the existing
> `morx` and `mort` code.

So the first move is discovery: the extended `morx` object model, converters and TTX code already
live in `Lib/fontTools/ttLib/tables/otData.py`, `otConverters.py` and `otTables.py`, and the
existing non-contextual `mort` path shows how classic subtables are dispatched. From there the
eight numbered requirements decompose into implied sub-goals:

**S1 — Register every classic subtable type.** Requirement 1 demands the same `MorphType` codes and
the same per-type classes (`RearrangementMorph`, `ContextualMorph`, `LigatureMorph`,
`NoncontextualMorph`, `InsertionMorph`) as `morx`. The `KeyError` carries the lookup key itself, so
the solver finds the `lookupTypes` registry in `otTables.py` that has entries for `morx` but only
type 4 for `mort`, and registers types 0, 1, 2 and 5 against the shared classes. The instruction is
explicit that sharing is mandatory, not optional:

> Reuse the state-table, state and action classes and the state-table TTX code fontTools
> already has for `morx`; add no `mort`-only copy of any of them.

**S2 — Dispatch classic vs. extended encoding by table tag.** Requirement 8 pins `morx` to its
current TTX and binary encoding and non-contextual `mort` to its current TTX and bytes. Since the
four state-table subtable definitions in `otData.py` name a single converter, the solver must
introduce a converter that picks the classic encoding when the table tag is `mort` and the
extended one when it is `morx`, rather than editing the `morx` codec in place.

**S3 — Decode the classic state-table layout into the shared transitions.** The classic header uses
16-bit offsets, a byte class array and a byte state array. The instruction fixes the offset origin
and overrides the manual where they differ:

> Every offset in a classic state table, a ligature
> entry's action offset included, counts from the start of the state table; where Apple's manual
> gives an offset or this insertion layout differently, follow the layout given here.

Requirement 2 fixes the class-array decoding exactly (including class 1, which `morx` lookups can
omit):

> `GlyphClasses` holds exactly the glyphs the classic class array covers, from
> its first glyph for its glyph count, each with the class the array gives it, including class 1.

**S4 — Trim contextual substitution windows by meaning.** Requirement 4 describes how a contextual
entry's word offset plus a glyph ID locates a replacement word, and that a word is decoded only if
it lies inside the substitution table and ends at or before the subtable end; word `0` means no
substitution and the glyph is left out of the lookup (compile writes `0` back for left-out glyphs).
`PerGlyphLookups` holds one lookup per distinct non-zero mark/current offset, ascending, with
`MarkIndex`/`CurrentIndex` giving positions (`0xFFFF` for offset 0) and an empty window still
getting its own entry. Crucially the instruction frees the solver from byte-exactness here:

> Such tables need only round trip by meaning, not byte for byte.

**S5 — Remove and record the ligature-table base.** Requirement 3 defines the rebasing rule:

> the ligature-table base that classic component entries include (an entry includes it
> when its value is at least the ligature table's offset) is removed on decompile and added back on
> compile.

Which entries carried the base must be preserved exactly, surfaced in TTX as a `MortLigatureRebase`
element (after `LigComponents`, with `<Component index="N"/>` children in ascending order). Because
a classic ligature subtable stores no ligature count, `Ligatures` holds the ligature glyphs up to
the highest index the actions could produce for any glyph ID of the font, and no more.

**S6 — Compile the classic layout back and round-trip.** Requirement 6 demands that
decompile→compile→decompile, and the trip through TTX, give back the same subtables for every
type — which forces a classic writer that replays the recorded rebase set and the per-glyph windows,
plus `MortLigatureRebase` TTX read/write support.

**S7 — Derive `GlyphClassCount` on TTX import.** Requirement 5: the count is one more than the
largest class any glyph is assigned to or any transition is given for, so a transition row for an
unused class survives a TTX round trip. Requirement 7 adds the robustness floor: malformed classic
state tables (zero glyph-class count; state array starting after the entry table; ligature
component table starting after the ligature table, having odd byte length, or holding an odd
component value) must raise rather than return a table.

Rejected routes a solver might take and why they fail: reusing the extended `morx` encoding for
classic subtables decodes the wrong layout and breaks the object-model checks; a decompile-only
change cannot compile or round-trip; registering only some of the classic types leaves the original
`KeyError` for the rest; inferring the ligature-table base instead of keeping the decoded rebase
set mis-rebases shifted fixtures; hardcoding the upstream fixture bytes refuses every other table;
and an empty submission changes nothing. The instruction's last line also closes off edits outside
the library:

> Only your changes under `Lib/fontTools` are kept, except those to
> `Lib/fontTools/misc/testTools.py`; changes elsewhere in the repository are discarded.

## Deliverables & Verification

**Deliverable.** A diff confined to three files under `Lib/fontTools/ttLib/tables/`, captured in
`solution/fix.patch` and applied by `solution/solve.sh` (an embedded context-checked Python applier,
since the image ships neither `git` nor `patch`):

- `otConverters.py` — a `MortSubtableConverter` that reads the classic subtable header and bounds a
  sub-reader to the subtable bytes (the legacy ligature format has no encoded ligature count, so
  the subtable end is its only upper bound); a classic `StateHeader(STXHeader)` codec that decodes
  and compiles the classic header, class array, byte state array, entry table, trimmed contextual
  lookups and rebased ligature data; and a `MorphStateTable` dispatcher that picks the classic
  codec for `mort` and the extended one for `morx`.
- `otData.py` — the four state-table subtable definitions switch from `STXHeader(...)` to
  `MorphStateTable(...)` for the rearrangement, contextual, ligature and insertion morph actions.
- `otTables.py` — registers the classic subtable types, mapping `mort` types 0, 1, 2 and 5 to the
  shared `morx` per-type classes.

An accepted alternate, `solution/alternates/tag-keyed-dispatch/solve.sh`, is the same fix
restructured: a tag-keyed encoding choice and a renamed classic converter.

**Verification.** Per `tests/reward.toml`, the `reward` is a weighted mean of the deterministic
`test_output` score (weight `0.9`) and the `judge` score (weight `0.1`). The deterministic score is
the share of all-or-nothing test groups passing, drawn from 24 fail-to-pass tests in
`Tests/ttLib/tables/_m_o_r_t_test.py` and `Tests/ttLib/tables/_m_o_r_t_extra_test.py` (both sealed
per `tests/graded/config.json`), with each sub-goal covered by a representative group:

- S1–S3 (object model and class array): `MORTAllSubtableTypesTest::test_decompile_all_types` plus
  the `all_types_edited`/`all_types_shifted` extra fixtures, which also compare `GlyphClasses`
  including class-1 glyphs.
- S4 (trimmed windows): nine tests in `MORTTrimmedContextualTest`, e.g.
  `test_decompile_trimmed_window` and `test_decompile_empty_and_tail_clamped_windows`, plus the
  `contextual_windows_shifted` fixtures — all comparing decoded meaning, not bytes.
- S5–S6 (ligature rebasing and round trips): `MORTLigatureRoundTripTest::
  test_binary_roundtrip_preserves_component_rebasing` and its TTX twin, the
  `ligature_rebase_shifted` fixtures, and the all-types binary/TTX round-trip tests. The rebasing
  tests deliberately do not pin the byte layout: they decompile the compiled table again and
  compare its TTX with the original's, so any classic encoding that round-trips by meaning passes —
  matching the instruction's "round trip by meaning, not byte for byte".
- S7: `test_xml_roundtrip_preserves_unused_glyph_class`.

A keep set of ~1423 pass-to-pass tests across `Tests/ttLib` — including the 13 `morx` tests and the
two non-contextual `mort` tests — enforces requirement 8: any keep-set failure zeroes the test
score. `tests/runner_guard.py` loads before any submitted code, seals the `pytest`/`unittest`
runner internals and the `Lib/fontTools/misc/testTools.py` helpers (`getXML`, `parseXML`,
`FakeFont`), and refuses a tampered run, which then scores 0.

The judged rubric (`tests/judge.toml`, framed by `tests/judge/prompt.md`, evidence limited to the
submission diff) asks eleven binary questions, each weight `3`:

- **J-SHARE (craft):** the change adds no `mort`-only copy of the shared state-table, state or
  morph-action classes or of the `STXHeader` TTX code — requirement 1's reuse clause.
- **J-TRIM-LO / J-TRIM-HI / J-TRIM-IN (coverage):** the contextual decoder never reads a
  replacement word before the substitution table, only reads words ending at or before the subtable
  end, and decodes every in-bounds non-zero word, treating word `0` as no substitution.
- **J-MORX-DEC / J-MORX-ENC (constraints):** `morx` decompiles the same objects from the same bytes
  and compiles the same bytes from the same objects as the base commit.
- **J-MAL-CLS / J-MAL-STATE / J-MAL-LIGORD / J-MAL-LIGLEN / J-MAL-LIGVAL (robustness):** each of
  requirement 7's malformed classic tables raises instead of yielding a table.

No question is negated. J-SHARE, J-MORX-DEC, J-MORX-ENC and the five J-MAL questions also require
the change to make `newTable("mort")` decompile and compile the classic state-table subtable types,
so a diff that does not deliver them earns no judge credit from these questions.

`tests/graded/config.json` runs the collection under a 1200-second timeout as an unprivileged user;
`solution/NOTICE` records the provenance of the graded test files and the shifted-glyph-order
fixtures derived from `unicode-org/text-rendering-tests` fonts.

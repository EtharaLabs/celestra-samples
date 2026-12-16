# Classic `mort` tables only work for non-contextual subtables

fontTools (checked out at `/app/fonttools`, installed in editable mode) decompiles, dumps to TTX,
reads back from TTX and compiles the extended AAT `morx` table for all of its subtable types. The
obsolete classic `mort` table, which fonts still shipping with macOS carry, works only when every
subtable is a non-contextual glyph substitution (type 4). A `mort` table with a rearrangement (0),
contextual glyph substitution (1), ligature (2) or glyph insertion (5) subtable cannot be used:

```python
from fontTools.ttLib import newTable
table = newTable("mort")
table.decompile(data, font)   # KeyError: (0, 'MorphSubtable', 'MorphChain')
```

Make `mort` subtables of all five types decompile, write to TTX, read from TTX and compile, in the
classic `mort` binary encoding (not the `morx` one). Apple's TrueType Reference Manual describes
both formats; there is no network access, so work from what you know of them and from the existing
`morx` and `mort` code.

## Requirements

1. **Same object model as `morx`.** A decompiled classic subtable has the same `MorphType` (0, 1, 2,
   4 or 5) and the same `SubStruct` class as the `morx` subtable of that type (`RearrangementMorph`,
   `ContextualMorph`, `LigatureMorph`, `NoncontextualMorph`, `InsertionMorph`). State-table
   subtables carry a `StateTable` with the attributes fontTools' `morx` state tables use:
   `GlyphClasses`, `GlyphClassCount`, `States` (each with `Transitions` keyed by glyph class),
   `PerGlyphLookups`, and, for ligature subtables, `LigComponents` and `Ligatures`. Transitions
   carry exactly the public fields of their `morx` counterparts (anything else a decoder keeps on
   them starts with `_`), with `ReservedFlags` holding any flag bits the type leaves unassigned:
   `NewState`, `DontAdvance`, `MarkFirst`, `MarkLast`, `Verb` (rearrangement); `SetMark`,
   `MarkIndex`, `CurrentIndex` (contextual, where `0xFFFF` means no substitution); `SetComponent`
   and `Actions` with `GlyphIndexDelta` and `Store` (ligature); and `CurrentInsertionAction`,
   `MarkedInsertionAction` and their flags (insertion). TTX uses the same elements as `morx` state
   tables. Reuse the state-table, state and action classes and the state-table TTX code fontTools
   already has for `morx`; add no `mort`-only copy of any of them. In the classic encoding of an
   insertion subtable, the state-table header ends with a 16-bit offset to the insertion glyph
   table, and each entry's current and marked insertion values are zero-based indices into that
   table (`0xFFFF` for none), as in `morx`. Every offset in a classic state table, a ligature
   entry's action offset included, counts from the start of the state table; where Apple's manual
   gives an offset or this insertion layout differently, follow the layout given here.
2. **Glyph classes.** `GlyphClasses` holds exactly the glyphs the classic class array covers, from
   its first glyph for its glyph count, each with the class the array gives it, including class 1.
3. **Ligature components.** `LigComponents` and `Actions` hold the same normalized values as in
   `morx`, so the ligature-table base that classic component entries include (an entry includes it
   when its value is at least the ligature table's offset) is removed on decompile and added back on
   compile. Which component entries carried that base must be kept exactly, so that compiling a
   decompiled ligature subtable, directly or through TTX, puts the base back on exactly those
   entries, even where components are zero. In TTX, write that set inside the ligature subtable's
   `StateTable` element, after `LigComponents`, as a `MortLigatureRebase` element with one
   `<Component index="N"/>` child per component index, in ascending order, and restore it when
   reading TTX. A classic ligature subtable stores no ligature count, so `Ligatures` holds the
   ligature glyphs up to the highest index its actions could produce if any glyph ID of the font
   could meet any action, and no more: not the padding or other words that may follow them, and
   nothing past the end of the subtable.
4. **Trimmed contextual windows.** A contextual entry's (possibly negative) offset plus a glyph ID
   locates that glyph's replacement word, so each lookup is a per-glyph window. For each glyph of
   the font, decode its word only if that word lies inside the substitution table and ends at or
   before the end of the subtable; every other glyph has no substitution. A replacement word of 0
   also means no substitution: decompiling leaves that glyph out of its lookup, and compiling writes
   0 for every glyph a lookup leaves out. A window that is empty this way still gets its own entry
   in `PerGlyphLookups`, and the transitions keep pointing at it. `PerGlyphLookups` holds one lookup
   per distinct non-zero mark or current offset the transitions use, in ascending order of offset,
   and each transition's `MarkIndex` and `CurrentIndex` give its lookup's position in that list
   (`0xFFFF` for an offset of 0). Such tables need only round trip by meaning, not byte for byte.
5. **Class count from TTX.** When a state table is read from TTX, `GlyphClassCount` is one more
   than the largest class that either a glyph is assigned to or a transition is given for, so
   transitions for a class no glyph uses survive a TTX round trip.
6. **Round trips.** For every subtable type, decompiling, compiling and decompiling again, and the
   same through TTX, gives back the same subtables.
7. **Malformed tables.** Decompiling a classic state table raises an exception, rather than
   returning a table, when its glyph-class count is zero, when its state array starts after its
   entry table, or when a ligature subtable's component table starts after its ligature table,
   has an odd length in bytes, or holds an odd component value.
8. **Nothing else changes.** Non-contextual `mort` subtables keep their current TTX and bytes, and
   `morx` tables keep the TTX fontTools writes for them and the binary encoding it reads and writes.

Only your changes under `Lib/fontTools` are kept, except those to
`Lib/fontTools/misc/testTools.py`; changes elsewhere in the repository are discarded.

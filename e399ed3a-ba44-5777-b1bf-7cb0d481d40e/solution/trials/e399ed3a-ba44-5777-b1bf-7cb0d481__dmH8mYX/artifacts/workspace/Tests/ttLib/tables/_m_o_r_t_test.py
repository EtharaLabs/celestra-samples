from fontTools.misc.testTools import FakeFont, getXML, parseXML
from fontTools.misc.textTools import deHexStr, hexStr
from fontTools.ttLib import newTable
import unittest

# Glyph Metamorphosis Table Examples
# Example 1: Non-contextual Glyph Substitution
# https://developer.apple.com/fonts/TrueType-Reference-Manual/RM06/Chap6mort.html
# The example given by Apple's 'mort' specification is suboptimally
# encoded: it uses AAT lookup format 6 even though format 8 would be
# more compact.  Because our encoder always uses the most compact
# encoding, this breaks our round-trip testing. Therefore, we changed
# the example to use GlyphID 13 instead of 12 for the 'parenright'
# character; the non-contiguous glyph range for the AAT lookup makes
# format 6 to be most compact.
MORT_NONCONTEXTUAL_DATA = deHexStr(
    "0001 0000 "  #  0: Version=1.0
    "0000 0001 "  #  4: MorphChainCount=1
    "0000 0001 "  #  8: DefaultFlags=1
    "0000 0050 "  # 12: StructLength=80
    "0003 0001 "  # 16: MorphFeatureCount=3, MorphSubtableCount=1
    "0004 0000 "  # 20: Feature[0].FeatureType=4/VertSubst, .FeatureSetting=on
    "0000 0001 "  # 24: Feature[0].EnableFlags=0x00000001
    "FFFF FFFF "  # 28: Feature[0].DisableFlags=0xFFFFFFFF
    "0004 0001 "  # 32: Feature[1].FeatureType=4/VertSubst, .FeatureSetting=off
    "0000 0000 "  # 36: Feature[1].EnableFlags=0x00000000
    "FFFF FFFE "  # 40: Feature[1].DisableFlags=0xFFFFFFFE
    "0000 0001 "  # 44: Feature[2].FeatureType=0/GlyphEffects, .FeatSetting=off
    "0000 0000 "  # 48: Feature[2].EnableFlags=0 (required for last feature)
    "0000 0000 "  # 52: Feature[2].EnableFlags=0 (required for last feature)
    "0020 "  # 56: Subtable[0].StructLength=32
    "80 "  # 58: Subtable[0].CoverageFlags=0x80
    "04 "  # 59: Subtable[0].MorphType=4/NoncontextualMorph
    "0000 0001 "  # 60: Subtable[0].SubFeatureFlags=0x1
    "0006 0004 "  # 64: LookupFormat=6, UnitSize=4
    "0002 0008 "  # 68: NUnits=2, SearchRange=8
    "0001 0000 "  # 72: EntrySelector=1, RangeShift=0
    "000B 0087 "  # 76: Glyph=11 (parenleft); Value=135 (parenleft.vertical)
    "000D 0088 "  # 80: Glyph=13 (parenright); Value=136 (parenright.vertical)
    "FFFF 0000 "  # 84: Glyph=<end>; Value=0
)  # 88: <end>
assert len(MORT_NONCONTEXTUAL_DATA) == 88


MORT_NONCONTEXTUAL_XML = [
    '<Version value="0x00010000"/>',
    "<!-- MorphChainCount=1 -->",
    '<MorphChain index="0">',
    '  <DefaultFlags value="0x00000001"/>',
    "  <!-- StructLength=80 -->",
    "  <!-- MorphFeatureCount=3 -->",
    "  <!-- MorphSubtableCount=1 -->",
    '  <MorphFeature index="0">',
    '    <FeatureType value="4"/>',
    '    <FeatureSetting value="0"/>',
    '    <EnableFlags value="0x00000001"/>',
    '    <DisableFlags value="0xFFFFFFFF"/>',
    "  </MorphFeature>",
    '  <MorphFeature index="1">',
    '    <FeatureType value="4"/>',
    '    <FeatureSetting value="1"/>',
    '    <EnableFlags value="0x00000000"/>',
    '    <DisableFlags value="0xFFFFFFFE"/>',
    "  </MorphFeature>",
    '  <MorphFeature index="2">',
    '    <FeatureType value="0"/>',
    '    <FeatureSetting value="1"/>',
    '    <EnableFlags value="0x00000000"/>',
    '    <DisableFlags value="0x00000000"/>',
    "  </MorphFeature>",
    '  <MorphSubtable index="0">',
    "    <!-- StructLength=32 -->",
    '    <CoverageFlags value="128"/>',
    "    <!-- MorphType=4 -->",
    '    <SubFeatureFlags value="0x00000001"/>',
    "    <NoncontextualMorph>",
    "      <Substitution>",
    '        <Lookup glyph="parenleft" value="parenleft.vertical"/>',
    '        <Lookup glyph="parenright" value="parenright.vertical"/>',
    "      </Substitution>",
    "    </NoncontextualMorph>",
    "  </MorphSubtable>",
    "</MorphChain>",
]


class MORTNoncontextualGlyphSubstitutionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.maxDiff = None
        glyphs = [".notdef"] + ["g.%d" % i for i in range(1, 140)]
        glyphs[11], glyphs[13] = "parenleft", "parenright"
        glyphs[135], glyphs[136] = "parenleft.vertical", "parenright.vertical"
        cls.font = FakeFont(glyphs)

    def test_decompile_toXML(self):
        table = newTable("mort")
        table.decompile(MORT_NONCONTEXTUAL_DATA, self.font)
        self.assertEqual(getXML(table.toXML), MORT_NONCONTEXTUAL_XML)

    def test_compile_fromXML(self):
        table = newTable("mort")
        for name, attrs, content in parseXML(MORT_NONCONTEXTUAL_XML):
            table.fromXML(name, attrs, content, font=self.font)
        self.assertEqual(
            hexStr(table.compile(self.font)), hexStr(MORT_NONCONTEXTUAL_DATA)
        )



# Classic 'mort' state tables. In contrast to the extended state tables of
# the 'morx' table, their offsets are 16 bits wide and counted from the start
# of the state table, their glyph classes and state arrays take one byte per
# cell, and the transitions of a contextual subtable point at per-glyph
# substitution windows instead of lookup tables.
MORT_REARRANGEMENT_DATA = deHexStr(
    "0001 0000 "  #  0: Version=1.0
    "0000 0001 "  #  4: MorphChainCount=1
    "0000 0001 "  #  8: DefaultFlags=1
    "0000 0036 "  # 12: StructLength=54 (+8=62)
    "0000 0001 "  # 16: MorphFeatureCount=0, MorphSubtableCount=1
    "002A "  # 20: Subtable[0].StructLength=42 (+20=62)
    "80 "  # 22: Subtable[0].CoverageFlags=0x80
    "00 "  # 23: Subtable[0].MorphType=0/RearrangementMorph
    "0000 0001 "  # 24: Subtable[0].SubFeatureFlags=0x1
    "0005 "  # 28: STHeader.GlyphClassCount=5
    "0008 "  # 30: STHeader.ClassTableOffset=8 (+28=36)
    "0010 "  # 32: STHeader.StateArrayOffset=16 (+28=44)
    "001A "  # 34: STHeader.EntryTableOffset=26 (+28=54)
    "0001 0003 "  # 36: ClassTable.FirstGlyph=1, .GlyphCount=3
    "04 05 04 00 "  # 40: Classes of A, B and C; padding
    "00 00 00 00 01 "  # 44: State[0][0..4]
    "00 00 00 00 00 "  # 49: State[1][0..4]
    "0010 0000 "  # 54: Entries[0].NewState=state 0, .Flags=0
    "0015 8006 "  # 58: Entries[1].NewState=state 1, .Flags=0x8006
)  # 62: <end>
assert len(MORT_REARRANGEMENT_DATA) == 62, len(MORT_REARRANGEMENT_DATA)


MORT_CONTEXTUAL_DATA = deHexStr(
    "0001 0000 "  #  0: Version=1.0
    "0000 0001 "  #  4: MorphChainCount=1
    "0000 0001 "  #  8: DefaultFlags=1
    "0000 0044 "  # 12: StructLength=68 (+8=76)
    "0000 0001 "  # 16: MorphFeatureCount=0, MorphSubtableCount=1
    "0038 "  # 20: Subtable[0].StructLength=56 (+20=76)
    "80 "  # 22: Subtable[0].CoverageFlags=0x80
    "01 "  # 23: Subtable[0].MorphType=1/ContextualMorph
    "0000 0001 "  # 24: Subtable[0].SubFeatureFlags=0x1
    "0005 "  # 28: STHeader.GlyphClassCount=5
    "000A "  # 30: STHeader.ClassTableOffset=10 (+28=38)
    "0012 "  # 32: STHeader.StateArrayOffset=18 (+28=46)
    "001C "  # 34: STHeader.EntryTableOffset=28 (+28=56)
    "002C "  # 36: STHeader.SubstitutionTableOffset=44 (+28=72)
    "0001 0003 "  # 38: ClassTable.FirstGlyph=1, .GlyphCount=3
    "04 05 04 00 "  # 42: Classes of A, B and C; padding
    "00 00 00 00 01 "  # 46: State[0][0..4]
    "00 00 00 00 01 "  # 51: State[1][0..4]
    "0012 0000 "  # 56: Entries[0].NewState=state 0, .Flags=0
    "FFFF 0000 "  # 60: Entries[0].MarkOffset=-1, .CurrentOffset=0/None
    "0017 8000 "  # 64: Entries[1].NewState=state 1, .Flags=0x8000/SetMark
    "0000 0015 "  # 68: Entries[1].MarkOffset=0/None, .CurrentOffset=21
    "0003 0000 "  # 72: Substitutions of A and B
)  # 76: <end>
assert len(MORT_CONTEXTUAL_DATA) == 76, len(MORT_CONTEXTUAL_DATA)


MORT_LIGATURE_DATA = deHexStr(
    "0001 0000 "  #  0: Version=1.0
    "0000 0001 "  #  4: MorphChainCount=1
    "0000 0001 "  #  8: DefaultFlags=1
    "0000 0054 "  # 12: StructLength=84 (+8=92)
    "0000 0001 "  # 16: MorphFeatureCount=0, MorphSubtableCount=1
    "0048 "  # 20: Subtable[0].StructLength=72 (+20=92)
    "80 "  # 22: Subtable[0].CoverageFlags=0x80
    "02 "  # 23: Subtable[0].MorphType=2/LigatureMorph
    "0000 0001 "  # 24: Subtable[0].SubFeatureFlags=0x1
    "0006 "  # 28: STHeader.GlyphClassCount=6
    "000E "  # 30: STHeader.ClassTableOffset=14 (+28=42)
    "0014 "  # 32: STHeader.StateArrayOffset=20 (+28=48)
    "0020 "  # 34: STHeader.EntryTableOffset=32 (+28=60)
    "0032 "  # 36: STHeader.LigActionsOffset=50 (+28=78)
    "003A "  # 38: STHeader.LigComponentsOffset=58 (+28=86)
    "003E "  # 40: STHeader.LigListOffset=62 (+28=90)
    "0001 0002 "  # 42: ClassTable.FirstGlyph=1, .GlyphCount=2
    "04 05 "  # 46: Classes of f and i
    "00 00 00 00 01 00 "  # 48: State[0][0..5]
    "00 00 00 00 01 02 "  # 54: State[1][0..5]
    "0014 0000 0000 "  # 60: Entries[0].NewState=state 0, .Flags=0
    "001A 8000 0000 "  # 66: Entries[1].NewState=state 1, .Flags=SetComponent
    "0014 A000 0032 "  # 72: Entries[2].Flags=SetComponent,Act, .Action=50
    "0000 001C "  # 78: Action[0].Flags=0, .GlyphIndexDelta=28
    "C000 001C "  # 82: Action[1].Flags=<end of list>,Store, .Delta=28
    "003E 0000 "  # 86: LigComponent[0]=62 (rebased), LigComponent[1]=0
    "0003 "  # 90: LigList[0]=3 (fi)
)  # 92: <end>
assert len(MORT_LIGATURE_DATA) == 92, len(MORT_LIGATURE_DATA)


MORT_INSERTION_DATA = deHexStr(
    "0001 0000 "  #  0: Version=1.0
    "0000 0001 "  #  4: MorphChainCount=1
    "0000 0001 "  #  8: DefaultFlags=1
    "0000 0042 "  # 12: StructLength=66 (+8=74)
    "0000 0001 "  # 16: MorphFeatureCount=0, MorphSubtableCount=1
    "0036 "  # 20: Subtable[0].StructLength=54 (+20=74)
    "80 "  # 22: Subtable[0].CoverageFlags=0x80
    "05 "  # 23: Subtable[0].MorphType=5/InsertionMorph
    "0000 0001 "  # 24: Subtable[0].SubFeatureFlags=0x1
    "0005 "  # 28: STHeader.GlyphClassCount=5
    "000A "  # 30: STHeader.ClassTableOffset=10 (+28=38)
    "0012 "  # 32: STHeader.StateArrayOffset=18 (+28=46)
    "001C "  # 34: STHeader.EntryTableOffset=28 (+28=56)
    "002C "  # 36: STHeader.InsertionActionOffset=44 (+28=72)
    "0001 0003 "  # 38: ClassTable.FirstGlyph=1, .GlyphCount=3
    "04 05 04 00 "  # 42: Classes of A, B and C; padding
    "00 00 00 00 01 "  # 46: State[0][0..4]
    "00 00 00 00 00 "  # 51: State[1][0..4]
    "0012 0000 "  # 56: Entries[0].NewState=state 0, .Flags=0
    "FFFF FFFF "  # 60: Entries[0].CurrentInsertIndex/MarkedInsertIndex=None
    "0012 0820 "  # 64: Entries[1].Flags=CurrentInsertBefore, .Count=1
    "0000 FFFF "  # 68: Entries[1].CurrentInsertIndex=0, .Marked=None
    "0003 "  # 72: InsertionActionTable[0]=GlyphID 3
)  # 74: <end>
assert len(MORT_INSERTION_DATA) == 74, len(MORT_INSERTION_DATA)


MORT_REARRANGEMENT_XML = [
    '<Version value="0x00010000"/>',
    "<!-- MorphChainCount=1 -->",
    '<MorphChain index="0">',
    '  <DefaultFlags value="0x00000001"/>',
    "  <!-- StructLength=54 -->",
    "  <!-- MorphFeatureCount=0 -->",
    "  <!-- MorphSubtableCount=1 -->",
    '  <MorphSubtable index="0">',
    "    <!-- StructLength=42 -->",
    '    <CoverageFlags value="128"/>',
    "    <!-- MorphType=0 -->",
    '    <SubFeatureFlags value="0x00000001"/>',
    "    <RearrangementMorph>",
    "      <StateTable>",
    "        <!-- GlyphClassCount=5 -->",
    '        <GlyphClass glyph="A" value="4"/>',
    '        <GlyphClass glyph="B" value="5"/>',
    '        <GlyphClass glyph="C" value="4"/>',
    '        <State index="0">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="1"/>',
    '            <Flags value="MarkFirst"/>',
    '            <Verb value="6"/><!-- xCD ⇒ CDx -->',
    "          </Transition>",
    "        </State>",
    '        <State index="1">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="0"/>',
    '            <Verb value="0"/><!-- no change -->',
    "          </Transition>",
    "        </State>",
    "      </StateTable>",
    "    </RearrangementMorph>",
    "  </MorphSubtable>",
    "</MorphChain>",
]

MORT_CONTEXTUAL_XML = [
    '<Version value="0x00010000"/>',
    "<!-- MorphChainCount=1 -->",
    '<MorphChain index="0">',
    '  <DefaultFlags value="0x00000001"/>',
    "  <!-- StructLength=68 -->",
    "  <!-- MorphFeatureCount=0 -->",
    "  <!-- MorphSubtableCount=1 -->",
    '  <MorphSubtable index="0">',
    "    <!-- StructLength=56 -->",
    '    <CoverageFlags value="128"/>',
    "    <!-- MorphType=1 -->",
    '    <SubFeatureFlags value="0x00000001"/>',
    "    <ContextualMorph>",
    "      <StateTable>",
    "        <!-- GlyphClassCount=5 -->",
    '        <GlyphClass glyph="A" value="4"/>',
    '        <GlyphClass glyph="B" value="5"/>',
    '        <GlyphClass glyph="C" value="4"/>',
    '        <State index="0">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="1"/>',
    '            <Flags value="SetMark"/>',
    '            <MarkIndex value="65535"/>',
    '            <CurrentIndex value="1"/>',
    "          </Transition>",
    "        </State>",
    '        <State index="1">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    '            <MarkIndex value="0"/>',
    '            <CurrentIndex value="65535"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="1"/>',
    '            <Flags value="SetMark"/>',
    '            <MarkIndex value="65535"/>',
    '            <CurrentIndex value="1"/>',
    "          </Transition>",
    "        </State>",
    '        <PerGlyphLookup index="0">',
    "        </PerGlyphLookup>",
    '        <PerGlyphLookup index="1">',
    '          <Lookup glyph="A" value="C"/>',
    "        </PerGlyphLookup>",
    "      </StateTable>",
    "    </ContextualMorph>",
    "  </MorphSubtable>",
    "</MorphChain>",
]

MORT_LIGATURE_XML = [
    '<Version value="0x00010000"/>',
    "<!-- MorphChainCount=1 -->",
    '<MorphChain index="0">',
    '  <DefaultFlags value="0x00000001"/>',
    "  <!-- StructLength=84 -->",
    "  <!-- MorphFeatureCount=0 -->",
    "  <!-- MorphSubtableCount=1 -->",
    '  <MorphSubtable index="0">',
    "    <!-- StructLength=72 -->",
    '    <CoverageFlags value="128"/>',
    "    <!-- MorphType=2 -->",
    '    <SubFeatureFlags value="0x00000001"/>',
    "    <LigatureMorph>",
    "      <StateTable>",
    "        <!-- GlyphClassCount=6 -->",
    '        <GlyphClass glyph="f" value="4"/>',
    '        <GlyphClass glyph="i" value="5"/>',
    '        <State index="0">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="1"/>',
    '            <Flags value="SetComponent"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="5">',
    '            <NewState value="0"/>',
    "          </Transition>",
    "        </State>",
    '        <State index="1">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="1"/>',
    '            <Flags value="SetComponent"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="5">',
    '            <NewState value="0"/>',
    '            <Flags value="SetComponent"/>',
    '            <Action GlyphIndexDelta="-1"/>',
    '            <Action GlyphIndexDelta="-1" Flags="Store"/>',
    "          </Transition>",
    "        </State>",
    "        <LigComponents>",
    '          <LigComponent index="0" value="0"/>',
    '          <LigComponent index="1" value="0"/>',
    "        </LigComponents>",
    "        <MortLigatureRebase>",
    '          <Component index="0"/>',
    "        </MortLigatureRebase>",
    "        <Ligatures>",
    '          <Ligature glyph="fi" index="0"/>',
    "        </Ligatures>",
    "      </StateTable>",
    "    </LigatureMorph>",
    "  </MorphSubtable>",
    "</MorphChain>",
]

MORT_INSERTION_XML = [
    '<Version value="0x00010000"/>',
    "<!-- MorphChainCount=1 -->",
    '<MorphChain index="0">',
    '  <DefaultFlags value="0x00000001"/>',
    "  <!-- StructLength=66 -->",
    "  <!-- MorphFeatureCount=0 -->",
    "  <!-- MorphSubtableCount=1 -->",
    '  <MorphSubtable index="0">',
    "    <!-- StructLength=54 -->",
    '    <CoverageFlags value="128"/>',
    "    <!-- MorphType=5 -->",
    '    <SubFeatureFlags value="0x00000001"/>',
    "    <InsertionMorph>",
    "      <StateTable>",
    "        <!-- GlyphClassCount=5 -->",
    '        <GlyphClass glyph="A" value="4"/>',
    '        <GlyphClass glyph="B" value="5"/>',
    '        <GlyphClass glyph="C" value="4"/>',
    '        <State index="0">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="0"/>',
    '            <Flags value="CurrentInsertBefore"/>',
    '            <CurrentInsertionAction glyph="C"/>',
    "          </Transition>",
    "        </State>",
    '        <State index="1">',
    '          <Transition onGlyphClass="0">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="1">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="2">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="3">',
    '            <NewState value="0"/>',
    "          </Transition>",
    '          <Transition onGlyphClass="4">',
    '            <NewState value="0"/>',
    "          </Transition>",
    "        </State>",
    "      </StateTable>",
    "    </InsertionMorph>",
    "  </MorphSubtable>",
    "</MorphChain>",
]


class MORTStateTableTest(unittest.TestCase):
    """Round trips of the classic 'mort' state table subtables."""

    ABC = FakeFont([".notdef", "A", "B", "C"])
    FI = FakeFont([".notdef", "f", "i", "fi"])

    CASES = {
        "rearrangement": (MORT_REARRANGEMENT_DATA, MORT_REARRANGEMENT_XML, ABC),
        "contextual": (MORT_CONTEXTUAL_DATA, MORT_CONTEXTUAL_XML, ABC),
        "ligature": (MORT_LIGATURE_DATA, MORT_LIGATURE_XML, FI),
        "insertion": (MORT_INSERTION_DATA, MORT_INSERTION_XML, ABC),
    }

    @classmethod
    def setUpClass(cls):
        cls.maxDiff = None

    def test_decompile_toXML(self):
        for name, (data, xml, font) in self.CASES.items():
            with self.subTest(subtable=name):
                table = newTable("mort")
                table.decompile(data, font)
                self.assertEqual(getXML(table.toXML), xml)

    def test_compile_fromXML(self):
        # Contextual subtables encode their substitutions as per-glyph windows,
        # which we lay out differently than the hand-written test data; they
        # are covered by test_roundtrip only.
        for name, (data, xml, font) in self.CASES.items():
            if name == "contextual":
                continue
            with self.subTest(subtable=name):
                table = newTable("mort")
                for eltName, attrs, content in parseXML(xml):
                    table.fromXML(eltName, attrs, content, font=font)
                self.assertEqual(hexStr(table.compile(font)), hexStr(data))

    def test_roundtrip(self):
        for name, (data, xml, font) in self.CASES.items():
            with self.subTest(subtable=name):
                table = newTable("mort")
                table.decompile(data, font)
                compiled = table.compile(font)
                recompiled = newTable("mort")
                recompiled.decompile(compiled, font)
                self.assertEqual(hexStr(recompiled.compile(font)), hexStr(compiled))
                fromTTX = newTable("mort")
                for eltName, attrs, content in parseXML(getXML(recompiled.toXML)):
                    fromTTX.fromXML(eltName, attrs, content, font=font)
                self.assertEqual(hexStr(fromTTX.compile(font)), hexStr(compiled))


class MORTMalformedStateTableTest(unittest.TestCase):
    font = FakeFont([".notdef", "f", "i", "fi"])

    def decompile(self, pos, value):
        data = (
            MORT_LIGATURE_DATA[:pos]
            + deHexStr(value)
            + MORT_LIGATURE_DATA[pos + 2 :]
        )
        newTable("mort").decompile(data, self.font)

    def test_no_glyph_classes(self):
        with self.assertRaises(AssertionError):
            self.decompile(28, "0000")  # GlyphClassCount=0

    def test_state_array_after_entry_table(self):
        with self.assertRaises(AssertionError):
            self.decompile(32, "0030")  # StateArrayOffset=48 > EntryTableOffset

    def test_components_after_ligatures(self):
        with self.assertRaises(AssertionError):
            self.decompile(38, "0040")  # LigComponentsOffset=64 > LigListOffset

    def test_odd_component_table(self):
        with self.assertRaises(AssertionError):
            self.decompile(40, "003D")  # LigListOffset=61, one byte off

    def test_odd_component(self):
        with self.assertRaises(AssertionError):
            self.decompile(86, "003F")  # LigComponent[0]=63


if __name__ == "__main__":
    import sys

    sys.exit(unittest.main())

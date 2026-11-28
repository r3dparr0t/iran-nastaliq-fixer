#!/usr/bin/env python3
"""
patch_iran_nastaliq.py
----------------------
Patches YOUR OWN copy of IranNastaliq.ttf (v2.001) so that the dots of
neighbouring letters no longer collide inside words (e.g. نبید، بیم، ییم،
پیچان، پچ).

How it works (no outline data is shipped with this tool):
  * patch_data.json.gz only holds glyph names, dot-contour indices, vertical /
    horizontal shifts and contextual rules.
  * For every colliding glyph combination the script clones the glyph from
    *your* font, moves only its dot contours, registers the clone in
    GDEF/GPOS (cursive + mark attachment) and adds a GSUB `calt` chain rule
    that swaps in the clone in that exact context.
  * Original glyphs are left untouched.

Usage:
    python3 patch_iran_nastaliq.py IranNastaliq.ttf
    python3 patch_iran_nastaliq.py IranNastaliq.ttf -o Fixed.ttf --family-name "My Nastaliq"

Requires: Python 3.8+, fontTools   (pip install fonttools)
"""
import argparse
import collections
import copy
import gzip
import hashlib
import json
import os
import sys

try:
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.tables import otTables as ot
    from fontTools.ttLib.tables.ttProgram import Program
    from fontTools.pens.ttGlyphPen import TTGlyphPen
except ImportError:
    sys.exit("fontTools is required:  pip install fonttools")

HERE = os.path.dirname(os.path.abspath(__file__))


def die(msg):
    sys.exit(f"error: {msg}")


def vname(g, s):
    n = f"{g}.{'u' if s[1] > 0 else 'd'}{abs(s[1])}"
    if s[0]:
        n += f"{'r' if s[0] > 0 else 'l'}{abs(s[0])}"
    return n


def load_data(path):
    if not os.path.isfile(path):
        die(f"patch data not found: {path}")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def validate(font, meta, src):
    order = font.getGlyphOrder()
    if "glyf" not in font or "GSUB" not in font or "GPOS" not in font:
        die(f"{src} is not a TrueType font with GSUB/GPOS tables")
    fam = font["name"].getDebugName(1)
    ver = font["name"].getDebugName(5)
    if fam != meta["family"] or ver != meta["version"]:
        die(f"unexpected font: family={fam!r} version={ver!r}; "
            f"expected {meta['family']!r} {meta['version']!r}")
    if len(order) != meta["numGlyphs"]:
        die(f"glyph count {len(order)} != {meta['numGlyphs']} "
            "(already patched, or a different build of the font?)")
    if hashlib.sha256("\n".join(order).encode()).hexdigest() != meta["glyphOrderSHA256"]:
        die("glyph order does not match IranNastaliq 2.001")
    if len(font["GSUB"].table.LookupList.Lookup) != meta["gsubLookups"]:
        die("GSUB lookup count differs from the expected font")
    if not any(fr.FeatureTag == "calt" for fr in font["GSUB"].table.FeatureList.FeatureRecord):
        die("font has no 'calt' feature")


def make_variant(font, gs, g, s, dot_idx):
    glyf = font["glyf"]
    tp = TTGlyphPen(gs)
    gs[g].draw(tp)
    ng = tp.glyph()
    coords, ends, _ = ng.getCoordinates(glyf)
    if dot_idx and max(dot_idx) >= len(ends):
        die(f"dot index out of range for glyph {g}")
    dots = set(dot_idx)
    start = 0
    for ci, e in enumerate(ends):
        if ci in dots:
            for k in range(start, e + 1):
                x, y = coords[k]
                coords[k] = (x + s[0], y + s[1])
        start = e + 1
    ng.coordinates = coords
    ng.program = Program()
    ng.program.fromBytecode(b"")
    ng.recalcBounds(glyf)
    return ng


def apply_round(font, rules, dots):
    glyf, hmtx = font["glyf"], font["hmtx"]
    order = list(font.getGlyphOrder())
    gs = font.getGlyphSet()
    variants, new_names = {}, []
    for g, o, d, s in rules:
        s = tuple(s)
        if (g, s) in variants:
            continue
        if g not in glyf.glyphs:
            die(f"glyph {g} missing from font")
        name = vname(g, s)
        variants[(g, s)] = name
        if name in glyf.glyphs:
            continue
        ng = make_variant(font, gs, g, s, dots[g])
        glyf.glyphs[name] = ng
        order.append(name)
        new_names.append(name)
        adv, lsb = hmtx.metrics[g]
        hmtx.metrics[name] = (adv, ng.xMin if ng.numberOfContours else lsb)
    font.setGlyphOrder(order)
    glyf.glyphOrder = order
    new = set(new_names)
    src_of = {n: g for (g, s), n in variants.items() if n in new}

    gd = font["GDEF"].table
    if gd.GlyphClassDef:
        for n, g in src_of.items():
            if g in gd.GlyphClassDef.classDefs:
                gd.GlyphClassDef.classDefs[n] = gd.GlyphClassDef.classDefs[g]

    for lk in font["GPOS"].table.LookupList.Lookup:
        for stt in lk.SubTable:
            e = getattr(stt, "ExtSubTable", stt)
            if isinstance(e, ot.CursivePos):
                idx = {n: i for i, n in enumerate(e.Coverage.glyphs)}
                for n, g in src_of.items():
                    if g in idx:
                        e.Coverage.glyphs.append(n)
                        e.EntryExitRecord.append(copy.deepcopy(e.EntryExitRecord[idx[g]]))
                e.EntryExitCount = len(e.EntryExitRecord)
            elif isinstance(e, ot.MarkBasePos):
                idx = {n: i for i, n in enumerate(e.BaseCoverage.glyphs)}
                for n, g in src_of.items():
                    if g in idx:
                        e.BaseCoverage.glyphs.append(n)
                        e.BaseArray.BaseRecord.append(copy.deepcopy(e.BaseArray.BaseRecord[idx[g]]))
                e.BaseArray.BaseCount = len(e.BaseArray.BaseRecord)
            elif isinstance(e, ot.MarkLigPos):
                idx = {n: i for i, n in enumerate(e.LigatureCoverage.glyphs)}
                for n, g in src_of.items():
                    if g in idx:
                        e.LigatureCoverage.glyphs.append(n)
                        e.LigatureArray.LigatureAttach.append(
                            copy.deepcopy(e.LigatureArray.LigatureAttach[idx[g]]))
                e.LigatureArray.LigatureCount = len(e.LigatureArray.LigatureAttach)

    gsub = font["GSUB"].table
    LL = gsub.LookupList
    gid = {n: i for i, n in enumerate(order)}
    lkidx = {}
    for (g, s), n in variants.items():
        lk = ot.Lookup()
        lk.LookupType, lk.LookupFlag = 1, 0
        sst = ot.SingleSubst()
        sst.mapping = {g: n}
        lk.SubTable, lk.SubTableCount = [sst], 1
        LL.Lookup.append(lk)
        lkidx[(g, s)] = len(LL.Lookup) - 1

    def rec(g, s):
        r = ot.SubstLookupRecord()
        r.SequenceIndex = 0
        r.LookupListIndex = lkidx[(g, tuple(s))]
        return r

    def cov(gl):
        c = ot.Coverage()
        c.glyphs = sorted(gl, key=lambda n: gid[n])
        return c

    byin, wild = collections.defaultdict(list), []
    for g, o, d, s in rules:
        (byin[g].append((o, s)) if d == 1 else wild.append((g, o, s)))
    subs = []
    if byin:
        st = ot.ChainContextSubst()
        st.Format = 1
        st.Coverage = cov(byin)
        st.ChainSubRuleSet = []
        for g in st.Coverage.glyphs:
            rs = ot.ChainSubRuleSet()
            rs.ChainSubRule = []
            for o, s in byin[g]:
                r = ot.ChainSubRule()
                r.Backtrack, r.LookAhead = [], [o]
                r.BacktrackGlyphCount, r.LookAheadGlyphCount = 0, 1
                r.Input, r.InputGlyphCount = [], 1
                r.SubstLookupRecord, r.SubstCount = [rec(g, s)], 1
                rs.ChainSubRule.append(r)
            rs.ChainSubRuleCount = len(rs.ChainSubRule)
            st.ChainSubRuleSet.append(rs)
        st.ChainSubRuleSetCount = len(st.ChainSubRuleSet)
        subs.append(st)
    for g, o, s in wild:  # distance-2 rules: one wildcard glyph in between
        st = ot.ChainContextSubst()
        st.Format = 3
        st.BacktrackCoverage = []
        st.LookAheadCoverage = [cov(order), cov([o])]
        st.InputCoverage = [cov([g])]
        st.BacktrackGlyphCount, st.LookAheadGlyphCount, st.InputGlyphCount = 0, 2, 1
        st.SubstLookupRecord, st.SubstCount = [rec(g, s)], 1
        subs.append(st)
    ch = ot.Lookup()
    ch.LookupType, ch.LookupFlag = 6, 8  # 8 = ignore marks
    ch.SubTable, ch.SubTableCount = subs, len(subs)
    LL.Lookup.append(ch)
    LL.LookupCount = len(LL.Lookup)
    chidx = len(LL.Lookup) - 1
    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == "calt":
            fr.Feature.LookupListIndex.append(chidx)
            fr.Feature.LookupCount = len(fr.Feature.LookupListIndex)
    return len(new_names)


def set_family(font, family):
    ps = family.replace(" ", "")
    for rec in font["name"].names:
        if rec.nameID in (1, 4, 16):
            rec.string = family
        elif rec.nameID == 6:
            rec.string = ps


def main():
    ap = argparse.ArgumentParser(description="Fix colliding dots in IranNastaliq.ttf 2.001")
    ap.add_argument("font", help="path to your own IranNastaliq.ttf")
    ap.add_argument("-o", "--output", help="output path (default: <name>-fixed.ttf next to input)")
    ap.add_argument("--data", default=os.path.join(HERE, "patch_data.json.gz"))
    ap.add_argument("--family-name", help="optional new family name for the output font")
    ap.add_argument("--force", action="store_true", help="overwrite output if it exists")
    a = ap.parse_args()

    if not os.path.isfile(a.font):
        die(f"input not found: {a.font}")
    out = a.output or os.path.splitext(a.font)[0] + "-fixed.ttf"
    if os.path.abspath(out) == os.path.abspath(a.font):
        die("output must differ from input")
    if os.path.exists(out) and not a.force:
        die(f"{out} exists (use --force)")

    data = load_data(a.data)
    try:
        font = TTFont(a.font)
    except Exception as e:  # noqa: BLE001
        die(f"cannot read font: {e}")
    validate(font, data["meta"], a.font)

    total = 0
    for i, rules in enumerate(data["rounds"], 1):
        n = apply_round(font, rules, data["dots"])
        total += n
        print(f"round {i}/{len(data['rounds'])}: {len(rules)} rules, {n} new glyphs")
    for t in ("hdmx", "LTSH", "VDMX"):  # per-glyph device tables, now stale
        if t in font:
            del font[t]
    if a.family_name:
        set_family(font, a.family_name)
    font.save(out)
    print(f"done: {total} glyphs added -> {out}")


if __name__ == "__main__":
    main()

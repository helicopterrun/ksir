"""compile.py — deterministic .ksir -> .kicad_sch.

The compiler walks the model in document order (symbols, nets, blocks, hier
pins, pwr_flags, no-connects, notes) so the same .ksir always yields the same
file. Wiring is one straight stub per endpoint ending in a net label (or a
power symbol for `power:` nets) — connectivity is by label name, which is what
makes single-line edits to the .ksir localized in the output.

Stub-direction defaults keep the common case terse:
  * vertical project passives (R/C/L at rot 0):  pin 1 -> up, pin 2 -> down
  * endpoints of a `power:` net:                 down for GND, up otherwise
Anything else (ICs, diodes, rotated passives) needs an explicit @dir — a
deliberate error rather than a guess.
"""
from __future__ import annotations

from pathlib import Path

from . import model
from .model import KsirError, Sheet
from .place import STUB, SheetBuilder


def _default_direction(sym: model.SymbolSpec, pin: str, power_net: str | None) -> str:
    if sym.kind in ("R", "C", "L") and sym.rot == 0:
        if pin == "1":
            return "up"
        if pin == "2":
            return "down"
    if power_net is not None:
        return "down" if power_net.endswith("GND") else "up"
    raise KsirError(
        f"endpoint {sym.ref}.{pin}: no default stub direction for this symbol — "
        f"add an explicit @dir (up/down/left/right)"
    )


def _lib_and_fp(s: model.SymbolSpec) -> tuple[str, str | None]:
    """Resolve a SymbolSpec to (lib_id, footprint)."""
    from .place import _C_FP, _R_FP
    if s.lib:
        return s.lib, s.footprint
    lib = {"R": "0_Project_Defaults:R", "C": "0_Project_Defaults:C",
           "L": "0_Project_Defaults:L", "D": "0_Project_Defaults:D",
           "D_Schottky": "0_Project_Defaults:D_Schottky",
           "pot": "0_Project_Defaults:R_Potentiometer"}[s.kind]
    if s.kind == "R":
        return lib, _R_FP[s.pkg]
    if s.kind == "C":
        return lib, _C_FP[s.pkg]
    return lib, s.footprint


def _place_grid(b: SheetBuilder, s: model.SymbolSpec) -> None:
    """Place one symbol whose at: is in 50-mil grid units (authored, not decompiled)."""
    gx, gy = s.at
    if s.kind == "R":
        b.R(s.ref, s.value, gx, gy, pkg=s.pkg, rot=s.rot)
    elif s.kind == "C":
        b.C(s.ref, s.value, gx, gy, pkg=s.pkg, rot=s.rot)
    elif s.kind == "L":
        b.L(s.ref, s.value, gx, gy, footprint=s.footprint, rot=s.rot)
    elif s.kind in ("D", "D_Schottky"):
        b.D(s.ref, s.value, gx, gy, footprint=s.footprint,
            schottky=(s.kind == "D_Schottky"), rot=s.rot)
    elif s.kind == "pot":
        b.pot(s.ref, s.value, gx, gy, footprint=s.footprint, rot=s.rot)
    else:
        b.ic(s.lib, s.ref, s.value, gx, gy, footprint=s.footprint,
             unit=s.unit, rot=s.rot)


def build_preserved(sh: Sheet) -> SheetBuilder:
    """Geometry-replay build for adopted sheets: exact mm placements, wires,
    labels, junctions, texts and rectangles replayed verbatim from the
    decompiler-emitted `geometry:` section. No stub generation."""
    geo = sh.geometry or {}
    base = sh.source.parent if sh.source else Path.cwd()
    libs = [str((base / p).resolve()) for p in sh.libraries]
    b = SheetBuilder(sh.name, libraries=libs, paper=sh.paper)

    t = sh.title
    if any([t.title, t.rev, t.date, t.origin, t.refs]):
        b.title_block(title=t.title, rev=t.rev, date=t.date, company=t.company,
                      origin=t.origin, refs=t.refs)

    new_syms: list[str] = []
    for ref, s in sh.symbols.items():
        entry = geo.get("symbols", {}).get(ref)
        if not entry:
            # not in the captured geometry -> a symbol ADDED in the .ksir.
            # Placed on the grid and stub-wired like a fresh sheet.
            new_syms.append(ref)
            _place_grid(b, s)
            continue
        lib_id, fp = _lib_and_fp(s)
        for unit in sorted(entry["units"], key=int):
            u = entry["units"][unit]
            b.sch.components.add(lib_id=lib_id, reference=ref, value=s.value,
                                 position=(u["at"][0], u["at"][1]),
                                 rotation=u.get("rot", 0), footprint=fp,
                                 unit=int(unit))
            if int(unit) == 1:
                b._placed[ref] = (u["at"][0], u["at"][1], int(u.get("rot", 0)) % 360)

    for p in geo.get("power_symbols", []):
        b.sch.components.add(lib_id=p["lib"], reference=p["ref"],
                             value=p.get("value", p["lib"].split(":")[-1]),
                             position=(p["at"][0], p["at"][1]),
                             rotation=p.get("rot", 0))

    for w in geo.get("wires", []):
        b.sch.add_wire(start=(w[0], w[1]), end=(w[2], w[3]))
    for j in geo.get("junctions", []):
        b.sch.junctions.add(position=(j[0], j[1]))
    for n in geo.get("no_connects", []):
        b.sch.no_connects.add(position=(n[0], n[1]))
    for lb in geo.get("labels", []):
        toks = str(lb.get("justify", "left bottom")).split()
        jh = next((x for x in toks if x in ("left", "right")), "left")
        jv = next((x for x in toks if x in ("top", "bottom")), "bottom")
        b.sch.labels.add(lb["text"], (lb["at"][0], lb["at"][1]),
                         rotation=lb.get("rot", 0), size=lb.get("size", 1.016),
                         justify_h=jh, justify_v=jv)
    for hl in geo.get("hier_labels", []):
        b.sch.add_hierarchical_label(text=hl["name"],
                                     position=(hl["at"][0], hl["at"][1]),
                                     shape=hl["shape"], rotation=hl.get("rot", 0))
    for tx in geo.get("texts", []):
        b.sch.add_text(text=tx["text"], position=(tx["at"][0], tx["at"][1]),
                       size=tx.get("size", 1.27))
    for rc in geo.get("rects", []):
        b.sch.add_rectangle(start=(rc[0], rc[1]), end=(rc[2], rc[3]),
                            stroke_width=0.127, fill_type="none")

    # stub-wire only the endpoints of symbols added since adoption; everything
    # else is already connected by the replayed geometry
    if new_syms:
        added = set(new_syms)
        for net in sh.nets:
            for ep in net.endpoints:
                if ep.ref not in added:
                    continue
                sym = sh.symbols[ep.ref]
                d = ep.direction or _default_direction(sym, ep.pin, net.power)
                units = ep.length if ep.length is not None else STUB
                if net.power:
                    b.stub_power(ep.ref, ep.pin, net.power, direction=d, units=units)
                else:
                    b.stub(ep.ref, ep.pin, net.name, direction=d, units=units)
    return b


def _prop_text(p: dict, indent: str = "\t\t") -> str:
    """Serialize one captured property in kicad-sch-api's tab style."""
    i2, i3, i4 = indent + "\t", indent + "\t\t", indent + "\t\t\t"
    v = str(p["value"]).replace("\\", "\\\\").replace('"', '\\"')
    n = str(p["name"]).replace("\\", "\\\\").replace('"', '\\"')
    at = p["at"]
    lines = [f'{indent}(property "{n}" "{v}"',
             f"{i2}(at {at[0]:g} {at[1]:g} {at[2]:g})"]
    if p.get("hide"):
        lines.append(f"{i2}(hide yes)")
    font = f"{i4}(size {p['size']:g} {p['size']:g})"
    if p.get("italic"):
        font += " (italic yes)"
    if p.get("bold"):
        font += " (bold yes)"
    eff = [f"{i2}(effects", f"{i3}(font", font, f"{i3})"]
    if p.get("justify"):
        eff.append(f"{i3}(justify {p['justify']})")
    eff.append(f"{i2})")
    return "\n".join(lines + eff) + f"\n{indent})"


def apply_props(path: Path, geo: dict) -> None:
    """Replay captured field styling onto a freshly saved preserve-mode sheet:
    every existing property is rewritten in place (position, size, justify,
    hide, italics) and captured custom properties (MPN, Sim.*, ...) that the
    builder doesn't know about are re-inserted."""
    import re

    from .place import _balanced
    props_by_ref = {ref: entry.get("props") or []
                    for ref, entry in geo.get("symbols", {}).items()}
    text = path.read_text(encoding="utf-8")
    pieces, idx = [], 0
    for m in re.finditer(r"\(symbol(?=[\s(])", text):
        if m.start() < idx:
            continue
        blk, end = _balanced(text, m.start())
        rm = re.search(r'\(property "Reference" "([^"]+)"', blk)
        lm = re.search(r'\(lib_id "', blk)
        caps = props_by_ref.get(rm.group(1)) if (rm and lm) else None
        if caps:
            missing = []
            for p in caps:
                pm = re.search(r'\(property "' + re.escape(p["name"]) + r'" ', blk)
                if pm is None:
                    missing.append(p)
                    continue
                sub, send = _balanced(blk, pm.start())
                if p["name"] in ("Value", "Footprint"):
                    # styling from the capture, TEXT from the current build —
                    # a .ksir value edit must win over the captured snapshot
                    cur = re.search(r'\(property "' + p["name"] + r'" "([^"]*)"', sub)
                    if cur:
                        p = dict(p, value=cur.group(1))
                blk = blk[:pm.start()] + _prop_text(p) + blk[send:]
            if missing:
                # insert after the last property block, before the first (pin
                last = None
                for pm in re.finditer(r'\(property "', blk):
                    _sub, send = _balanced(blk, pm.start())
                    last = send
                if last is not None:
                    ins = "".join("\n" + _prop_text(p) for p in missing)
                    blk = blk[:last] + ins + blk[last:]
        pieces.append(text[idx:m.start()])
        pieces.append(blk)
        idx = end
    pieces.append(text[idx:])
    path.write_text("".join(pieces), encoding="utf-8")


def apply_hier_justify(path: Path, geo: dict) -> None:
    """Replay captured hierarchical-label text justification (the builder API
    can't set it; without this a hier pin's text overlaps its co-located net
    label on hand-tuned sheets)."""
    import re

    from .place import _balanced
    just_by_name = {h["name"]: h.get("justify") for h in geo.get("hier_labels", [])
                    if h.get("justify")}
    if not just_by_name:
        return
    text = path.read_text(encoding="utf-8")
    pieces, idx = [], 0
    for m in re.finditer(r'\(hierarchical_label "([^"]+)"', text):
        if m.start() < idx:
            continue
        blk, end = _balanced(text, m.start())
        just = just_by_name.get(m.group(1))
        if just:
            if re.search(r"\(justify [^)]*\)", blk):
                blk = re.sub(r"\(justify [^)]*\)", f"(justify {just})", blk, count=1)
            else:
                em = re.search(r"\(effects\b", blk)
                if em:
                    esub, eend = _balanced(blk, em.start())
                    esub = esub[:-1].rstrip() + f"\n\t\t\t(justify {just})\n\t\t)"
                    blk = blk[:em.start()] + esub + blk[eend:]
        pieces.append(text[idx:m.start()])
        pieces.append(blk)
        idx = end
    pieces.append(text[idx:])
    path.write_text("".join(pieces), encoding="utf-8")


def restore_ids(path: Path, geo: dict) -> None:
    """Post-patch a freshly saved sheet so identity survives the round-trip:
    the file uuid and each symbol instance's uuid are rewritten to the values
    captured at decompile time. Without this, every recompile would orphan the
    PCB's footprint->symbol links (they bind by symbol uuid)."""
    import re
    text = path.read_text(encoding="utf-8")
    file_uid = geo.get("file_uid")
    if file_uid:
        m = re.search(r'\(uuid\s+"?([0-9a-f-]{36})"?\)', text)
        if m:
            text = text.replace(m.group(1), file_uid)

    uuid_by_ref_unit: dict[tuple[str, int], str] = {}
    inst_by_ref_unit: dict[tuple[str, int], dict] = {}
    for ref, entry in geo.get("symbols", {}).items():
        for unit, u in entry.get("units", {}).items():
            if u.get("uuid"):
                uuid_by_ref_unit[(ref, int(unit))] = u["uuid"]
            if u.get("inst"):
                inst_by_ref_unit[(ref, int(unit))] = u["inst"]
    for p in geo.get("power_symbols", []):
        if p.get("uuid"):
            uuid_by_ref_unit[(p["ref"], 1)] = p["uuid"]
        if p.get("inst"):
            inst_by_ref_unit[(p["ref"], 1)] = p["inst"]

    from .place import _balanced
    pieces, idx = [], 0
    for m in re.finditer(r"\(symbol(?=[\s(])", text):
        if m.start() < idx:
            continue
        blk, end = _balanced(text, m.start())
        rm = re.search(r'\(property "Reference" "([^"]+)"', blk)
        lm = re.search(r'\(lib_id "', blk)
        if rm and lm:
            um = re.search(r"\(unit\s+(\d+)\)", blk)
            key = (rm.group(1), int(um.group(1)) if um else 1)
            want = uuid_by_ref_unit.get(key)
            if want:
                blk = re.sub(r'\(uuid\s+"?[0-9a-f-]{36}"?\)',
                             f'(uuid "{want}")', blk, count=1)
            inst = inst_by_ref_unit.get(key)
            if inst and inst.get("path"):
                blk = re.sub(r'(\(instances\s*\n?\s*\(project\s+)"[^"]*"',
                             lambda mm: mm.group(1) + '"' + inst["project"] + '"',
                             blk, count=1)
                blk = re.sub(r'(\(project\s+"[^"]*"\s*\n?\s*\(path\s+)"[^"]*"',
                             lambda mm: mm.group(1) + '"' + inst["path"] + '"',
                             blk, count=1)
        pieces.append(text[idx:m.start()])
        pieces.append(blk)
        idx = end
    pieces.append(text[idx:])
    path.write_text("".join(pieces), encoding="utf-8")


def build(sh: Sheet) -> SheetBuilder:
    """Model -> populated SheetBuilder (not yet saved)."""
    if sh.geometry and sh.geometry.get("preserve"):
        return build_preserved(sh)
    base = sh.source.parent if sh.source else Path.cwd()
    libs = [str((base / p).resolve()) for p in sh.libraries]
    b = SheetBuilder(sh.name, libraries=libs, paper=sh.paper)

    t = sh.title
    if any([t.title, t.rev, t.date, t.origin, t.refs]):
        b.title_block(title=t.title, rev=t.rev, date=t.date, company=t.company,
                      origin=t.origin, refs=t.refs)

    for s in sh.symbols.values():
        _place_grid(b, s)

    for net in sh.nets:
        for ep in net.endpoints:
            sym = sh.symbols[ep.ref]
            d = ep.direction or _default_direction(sym, ep.pin, net.power)
            units = ep.length if ep.length is not None else STUB
            if net.power:
                b.stub_power(ep.ref, ep.pin, net.power, direction=d, units=units)
            else:
                b.stub(ep.ref, ep.pin, net.name, direction=d, units=units)

    for blk in sh.blocks:
        b.block(blk.title, *blk.rect)

    for h in sh.hier_pins:
        b.hier(h.name, h.shape, *h.at)

    for f in sh.pwr_flags:
        b.pwr_flag(f.net, *f.at, direction=f.direction)

    for ep in sh.no_connects:
        b.nc(ep.ref, ep.pin)

    for n in sh.notes:
        b.notes(n.text, n.at[0], n.at[1], n.size[0], n.size[1])

    return b


def compile_file(ksir_path: str | Path, out: str | Path | None = None) -> Path:
    """Load a .ksir, build, save the .kicad_sch. Default output: sibling
    <sheet>.kicad_sch next to the .ksir file."""
    ksir_path = Path(ksir_path)
    sh = model.load(ksir_path)
    if out is None:
        out = ksir_path.parent / f"{sh.name}.kicad_sch"
    return compile_sheet(sh, out)


def compile_sheet(sh: Sheet, out: str | Path) -> Path:
    """Build an in-memory Sheet model and save it (identity-restored)."""
    out = Path(out)
    b = build(sh)
    preserved = bool(sh.geometry and sh.geometry.get("preserve"))
    b.save(str(out), restyle=not preserved)
    if preserved:
        apply_props(out, sh.geometry)
        apply_hier_justify(out, sh.geometry)
        restore_ids(out, sh.geometry)
    return out

"""decompile.py — .kicad_sch -> .ksir (the round-trip direction).

Deliberate split of responsibilities:

  * CONNECTIVITY comes from `kicad-cli sch export netlist` — KiCad is the only
    net resolver. Wire geometry is never interpreted for connectivity here
    (re-deriving net merges from geometry is the historical silent-net-merge bug
    class, and the Trace trial showed even a shipping product getting this
    inconsistent).
  * GEOMETRY (symbol placements, wires, labels, junctions, texts, rectangles)
    is parsed structurally from the s-expressions and stored in the .ksir
    `geometry:` section for verbatim replay — `preserve: true` sheets recompile
    to the same drawing, not a re-layout.
  * IDENTITY (per-symbol-unit uuids + the file uuid) is captured so a recompile
    keeps KiCad's PCB<->schematic links alive — footprints are bound to symbol
    uuids, so fresh uuids would orphan every footprint on a started layout.

The output of adopt is only trusted after the closed loop passes: decompile ->
recompile -> canonical-netlist diff == empty (that gate lives in cli/adopt).
"""
from __future__ import annotations

from pathlib import Path

from . import netdiff, sexp
from .model import (Endpoint, HierPin, KsirError, NetSpec, Sheet, SymbolSpec,
                    TitleBlock)

_PASSIVE_LIBS = {
    "0_Project_Defaults:R": "R",
    "0_Project_Defaults:C": "C",
    "0_Project_Defaults:L": "L",
    "0_Project_Defaults:D": "D",
    "0_Project_Defaults:D_Schottky": "D_Schottky",
    "0_Project_Defaults:R_Potentiometer": "pot",
}
_R_FP_INV = {"Resistor_SMD:R_0402_1005Metric": "0402",
             "Resistor_SMD:R_0603_1608Metric": "0603",
             "Resistor_SMD:R_0805_2012Metric": "0805",
             "Resistor_SMD:R_1206_3216Metric": "1206"}
_C_FP_INV = {"Capacitor_SMD:C_0402_1005Metric": "0402",
             "Capacitor_SMD:C_0603_1608Metric": "0603",
             "Capacitor_SMD:C_0805_2012Metric": "0805",
             "Capacitor_SMD:C_1206_3216Metric": "1206",
             "Capacitor_SMD:C_1210_3225Metric": "1210"}


def _f(x) -> float:
    return float(x)


def discover_libraries(sch_path: str | Path) -> list[str]:
    """Project symbol libraries for a sheet, from the sym-lib-table beside it
    (${KIPRJMOD} = the sheet's directory). Returned relative to that directory;
    system libraries (Device, power, ...) need no registration — the ksa cache
    finds them itself."""
    sch_path = Path(sch_path)
    table = sch_path.parent / "sym-lib-table"
    if not table.exists():
        return []
    libs: list[str] = []
    doc = sexp.parse(table.read_text(encoding="utf-8"))
    for lib in sexp.children(doc, "lib"):
        uri = sexp.atom(lib, "uri")
        if not uri:
            continue
        resolved = Path(uri.replace("${KIPRJMOD}", str(sch_path.parent)))
        if resolved.exists():
            try:
                libs.append(str(resolved.relative_to(sch_path.parent)))
            except ValueError:
                # outside the project dir — keep a plain relative path
                import os
                libs.append(os.path.relpath(resolved, sch_path.parent))
    return libs


def _prop(sym: list, name: str) -> str | None:
    for p in sexp.children(sym, "property"):
        if len(p) >= 3 and p[1] == name:
            return p[2]
    return None


def _capture_props(sym: list) -> list[dict]:
    """Every property of a placed symbol with its full text styling, so a
    hand-tuned sheet's field placement survives recompilation verbatim."""
    out = []
    for p in sexp.children(sym, "property"):
        if len(p) < 3:
            continue
        at = sexp.child(p, "at")
        eff = sexp.child(p, "effects")
        font = sexp.child(eff, "font") if eff else None
        entry = {
            "name": p[1], "value": p[2],
            "at": [_f(at[1]), _f(at[2]), _f(at[3]) if len(at) > 3 else 0.0],
            "size": _f(sexp.atom(font, "size", default="1.27")) if font else 1.27,
            "justify": " ".join(sexp.atoms(eff, "justify")) if eff else "",
            "hide": bool(sexp.child(p, "hide") or (eff and sexp.child(eff, "hide"))),
            "italic": bool(font and sexp.child(font, "italic")),
            "bold": bool(font and sexp.child(font, "bold")),
        }
        out.append(entry)
    return out


def decompile(sch_path: str | Path, libraries: list[str] | None = None) -> Sheet:
    """Parse a .kicad_sch into a geometry-preserving Sheet model."""
    sch_path = Path(sch_path)
    doc = sexp.parse(sch_path.read_text(encoding="utf-8"))
    if not doc or doc[0] != "kicad_sch":
        raise KsirError(f"{sch_path}: not a kicad_sch document")

    sh = Sheet(name=sch_path.stem, source=sch_path)
    sh.paper = sexp.atom(doc, "paper", default="A4")
    sh.libraries = list(libraries or [])

    tb = sexp.child(doc, "title_block")
    if tb is not None:
        comments = {int(c[1]): c[2] for c in sexp.children(tb, "comment")
                    if len(c) >= 3}
        sh.title = TitleBlock(
            title=sexp.atom(tb, "title", default="") or "",
            rev=sexp.atom(tb, "rev", default="") or "",
            date=sexp.atom(tb, "date", default="") or "",
            company=sexp.atom(tb, "company", default="") or "",
            origin=comments.get(1, ""), refs=comments.get(2, ""),
        )

    geo: dict = {
        "preserve": True,
        "file_uid": sexp.atom(doc, "uuid", default=None),
        "symbols": {},          # ref -> {units: {unit: {at, rot, uuid}}, ...}
        "power_symbols": [],    # #PWR / #FLG instances (lib, value, at, rot, uuid)
        "wires": [], "junctions": [], "no_connects": [],
        "labels": [], "hier_labels": [], "texts": [], "rects": [],
    }

    for sym in sexp.children(doc, "symbol"):
        lib_id = sexp.atom(sym, "lib_id")
        if lib_id is None:
            continue                      # lib_symbols templates have no lib_id
        at = sexp.child(sym, "at")
        x, y = _f(at[1]), _f(at[2])
        rot = int(_f(at[3])) if len(at) > 3 else 0
        unit = int(sexp.atom(sym, "unit", default="1"))
        uuid = sexp.atom(sym, "uuid")
        ref = _prop(sym, "Reference") or ""
        value = _prop(sym, "Value") or ""
        # project instance binding: (instances (project "NAME" (path "/..."))).
        # Preserved verbatim — the hierarchical path is what ties this sheet's
        # symbols to the parent project (PCB footprint paths derive from it),
        # and kicad-cli's netlist even prunes NC'd pins differently when the
        # path is hierarchical vs. self-referential.
        inst = None
        inst_node = sexp.child(sym, "instances")
        if inst_node is not None:
            proj = sexp.child(inst_node, "project")
            if proj is not None and len(proj) >= 2:
                path = sexp.atom(proj, "path")
                inst = {"project": proj[1], "path": path}
        if ref.startswith("#"):
            geo["power_symbols"].append(
                {"ref": ref, "lib": lib_id, "value": value,
                 "at": [x, y], "rot": rot, "uuid": uuid, "inst": inst})
            continue
        entry = geo["symbols"].setdefault(ref, {"units": {}})
        entry["units"][unit] = {"at": [x, y], "rot": rot, "uuid": uuid,
                                "inst": inst}
        if unit == 1 or "props" not in entry:
            entry["props"] = _capture_props(sym)
        if unit == 1 or ref not in sh.symbols:
            kind = _PASSIVE_LIBS.get(lib_id)
            fp = _prop(sym, "Footprint") or None
            spec = SymbolSpec(ref=ref, at=(x, y), value=value, rot=rot)
            if kind in ("R", "C"):
                spec.kind = kind
                spec.pkg = (_R_FP_INV if kind == "R" else _C_FP_INV).get(fp, "0402")
                if fp not in (_R_FP_INV if kind == "R" else _C_FP_INV):
                    spec.kind, spec.lib, spec.footprint = None, lib_id, fp
            elif kind:
                spec.kind, spec.footprint = kind, fp
            else:
                spec.lib, spec.footprint = lib_id, fp
            sh.symbols[ref] = spec

    for w in sexp.children(doc, "wire"):
        pts = sexp.child(w, "pts")
        xy = sexp.children(pts, "xy") if pts else []
        if len(xy) >= 2:
            geo["wires"].append([_f(xy[0][1]), _f(xy[0][2]),
                                 _f(xy[1][1]), _f(xy[1][2])])

    for j in sexp.children(doc, "junction"):
        at = sexp.child(j, "at")
        geo["junctions"].append([_f(at[1]), _f(at[2])])

    for nc in sexp.children(doc, "no_connect"):
        at = sexp.child(nc, "at")
        geo["no_connects"].append([_f(at[1]), _f(at[2])])

    for lb in sexp.children(doc, "label"):
        at = sexp.child(lb, "at")
        eff = sexp.child(lb, "effects") or []
        just = " ".join(sexp.atoms(eff, "justify")) or "left bottom"
        font = sexp.child(eff, "font") if eff else None
        size = _f(sexp.atom(font, "size", default="1.016")) if font else 1.016
        geo["labels"].append({
            "text": lb[1], "at": [_f(at[1]), _f(at[2])],
            "rot": int(_f(at[3])) if len(at) > 3 else 0,
            "justify": just, "size": size})

    for hl in sexp.children(doc, "hierarchical_label"):
        at = sexp.child(hl, "at")
        shape = sexp.atom(hl, "shape", default="passive")
        pos = (_f(at[1]), _f(at[2]))
        rot = int(_f(at[3])) if len(at) > 3 else 0
        eff = sexp.child(hl, "effects")
        just = " ".join(sexp.atoms(eff, "justify")) if eff else ""
        geo["hier_labels"].append({"name": hl[1], "shape": shape,
                                   "at": [pos[0], pos[1]], "rot": rot,
                                   "justify": just})
        sh.hier_pins.append(HierPin(hl[1], shape, pos))

    for tx in sexp.children(doc, "text"):
        at = sexp.child(tx, "at")
        eff = sexp.child(tx, "effects") or []
        font = sexp.child(eff, "font") if eff else None
        size = _f(sexp.atom(font, "size", default="1.27")) if font else 1.27
        bold = bool(font and sexp.child(font, "bold"))
        geo["texts"].append({"text": tx[1], "at": [_f(at[1]), _f(at[2])],
                             "size": size, "bold": bold})

    for rc in sexp.children(doc, "rectangle"):
        s, e = sexp.child(rc, "start"), sexp.child(rc, "end")
        geo["rects"].append([_f(s[1]), _f(s[2]), _f(e[1]), _f(e[2])])

    # connectivity — KiCad's netlist, canonical
    nl = netdiff.netlist(sch_path)
    for name in sorted(nl):
        if name.startswith("unconnected-("):
            continue
        eps = []
        for node in nl[name]:
            ref, _, pin = node.rpartition(".")
            if ref in sh.symbols:
                eps.append(Endpoint(ref, pin))
        if eps:
            sh.nets.append(NetSpec(name, eps))

    sh.geometry = geo
    return sh

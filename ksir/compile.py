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


def build(sh: Sheet) -> SheetBuilder:
    """Model -> populated SheetBuilder (not yet saved)."""
    base = sh.source.parent if sh.source else Path.cwd()
    libs = [str((base / p).resolve()) for p in sh.libraries]
    b = SheetBuilder(sh.name, libraries=libs, paper=sh.paper)

    t = sh.title
    if any([t.title, t.rev, t.date, t.origin, t.refs]):
        b.title_block(title=t.title, rev=t.rev, date=t.date, company=t.company,
                      origin=t.origin, refs=t.refs)

    for s in sh.symbols.values():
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
    b = build(sh)
    b.save(str(out))
    return Path(out)

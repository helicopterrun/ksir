"""model.py — the .ksir document model and its YAML (de)serialization.

Schema v1 (one YAML doc per hierarchical leaf sheet):

    ksir: 1
    sheet: buck
    paper: B
    libraries:                       # .kicad_sym paths, relative to the .ksir file
      - ../Library/0_Project_Defaults.kicad_sym
    title:
      title: "..."
      rev: "2026.06.17.1"
      date: "2026-06-17"
      origin: "..."                  # -> title-block comment 1
      refs: "..."                    # -> title-block comment 2
    symbols:                         # keyed by refdes; grid units (50 mil)
      U4:  {lib: "0_External:AP63203", value: AP63203, footprint: "...", at: [60, 46]}
      C50: {type: C, value: 10uF/25V, pkg: "0805", at: [28, 48]}
      R22: {type: R, value: 100k, at: [50, 34]}          # pkg defaults to 0402
      L3:  {type: L, value: 4.7uH, footprint: "...", at: [90, 46]}
    nets:                            # endpoints "REF.PIN[@dir[:len]]"
      VIN_12V: [U4.3@left, C50.1, C54.1, R22.1@up]       # passives default 1=up 2=down
      GND:
        power: "power:GND"           # endpoints get a power symbol, not a label
        pins: [U4.4@right, C50.2, C54.2]
    hier_pins:
      VIN_12V: {shape: input, at: [20, 44]}
    pwr_flags:
      - {net: GND, at: [70, 60], dir: down}
    blocks:
      - {title: "12V -> 3V3 BUCK", rect: [22, 28, 118, 58]}
    no_connects: [U5.7]
    notes:
      - {text: "...", at: [10, 10], size: [30, 8]}

Only structure is validated here; symbol/pin existence is the compiler's job and
electrical correctness is the netlist diff's job.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_PASSIVE_TYPES = {"R", "C", "L", "D", "D_Schottky", "pot"}
_DIRECTIONS = {"up", "down", "left", "right"}
_HIER_SHAPES = {"input", "output", "bidirectional", "tri_state", "passive"}

_ENDPOINT_RE = re.compile(
    r"^(?P<ref>[A-Za-z][A-Za-z0-9_]*)\.(?P<pin>[A-Za-z0-9~+_-]+)"
    r"(?:@(?P<dir>[a-z]+)(?::(?P<len>\d+))?)?$"
)


class KsirError(ValueError):
    """A structural problem in a .ksir document."""


@dataclass
class Endpoint:
    ref: str
    pin: str
    direction: str | None = None      # None -> resolved by compiler default
    length: int | None = None         # stub length in grid units; None -> default

    @classmethod
    def parse(cls, s: str, net: str) -> "Endpoint":
        m = _ENDPOINT_RE.match(s.strip())
        if not m:
            raise KsirError(f"net {net!r}: bad endpoint {s!r} (want REF.PIN[@dir[:len]])")
        d = m.group("dir")
        if d is not None and d not in _DIRECTIONS:
            raise KsirError(f"net {net!r}: endpoint {s!r} has bad direction {d!r}")
        ln = m.group("len")
        return cls(m.group("ref"), m.group("pin"), d, int(ln) if ln else None)

    def dump(self) -> str:
        s = f"{self.ref}.{self.pin}"
        if self.direction:
            s += f"@{self.direction}"
            if self.length is not None:
                s += f":{self.length}"
        return s


@dataclass
class SymbolSpec:
    ref: str
    at: tuple[float, float]
    value: str = ""
    kind: str | None = None           # R/C/L/D/D_Schottky/pot for project passives
    lib: str | None = None            # full lib_id for ICs/anything else
    footprint: str | None = None
    pkg: str = "0402"                 # jellybean package for R/C
    rot: int = 0
    unit: int = 1

    def validate(self) -> None:
        if (self.kind is None) == (self.lib is None):
            raise KsirError(f"symbol {self.ref}: give exactly one of type: or lib:")
        if self.kind is not None and self.kind not in _PASSIVE_TYPES:
            raise KsirError(f"symbol {self.ref}: unknown type {self.kind!r} "
                            f"(one of {sorted(_PASSIVE_TYPES)}; use lib: for ICs)")
        if self.lib is not None and self.footprint is None:
            raise KsirError(f"symbol {self.ref}: lib: symbols need footprint:")
        if self.kind in ("L", "D", "D_Schottky", "pot") and self.footprint is None:
            raise KsirError(f"symbol {self.ref}: type {self.kind} needs footprint:")


@dataclass
class NetSpec:
    name: str
    endpoints: list[Endpoint]
    power: str | None = None          # e.g. "power:GND" -> power symbol at each stub


@dataclass
class HierPin:
    name: str
    shape: str
    at: tuple[float, float]


@dataclass
class PwrFlag:
    net: str
    at: tuple[float, float]
    direction: str = "up"


@dataclass
class BlockRect:
    title: str
    rect: tuple[float, float, float, float]


@dataclass
class Note:
    text: str
    at: tuple[float, float]
    size: tuple[float, float]


@dataclass
class TitleBlock:
    title: str = ""
    rev: str = ""
    date: str = ""
    company: str = "one-G simulation"
    origin: str = ""
    refs: str = ""


@dataclass
class Sheet:
    name: str
    paper: str = "B"
    libraries: list[str] = field(default_factory=list)
    title: TitleBlock = field(default_factory=TitleBlock)
    symbols: dict[str, SymbolSpec] = field(default_factory=dict)
    nets: list[NetSpec] = field(default_factory=list)
    hier_pins: list[HierPin] = field(default_factory=list)
    pwr_flags: list[PwrFlag] = field(default_factory=list)
    blocks: list[BlockRect] = field(default_factory=list)
    no_connects: list[Endpoint] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    geometry: dict | None = None      # decompiler-emitted; preserve:true = replay
    source: Path | None = None        # where the .ksir was loaded from


def _pair(v, ctx) -> tuple[float, float]:
    if not (isinstance(v, list) and len(v) == 2):
        raise KsirError(f"{ctx}: 'at'/'size' must be [gx, gy], got {v!r}")
    return (float(v[0]), float(v[1]))


def load(path: str | Path) -> Sheet:
    path = Path(path)
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise KsirError(f"{path}: not a YAML mapping")
    if doc.get("ksir") != 1:
        raise KsirError(f"{path}: missing/unsupported 'ksir:' version (want 1)")
    if not doc.get("sheet"):
        raise KsirError(f"{path}: missing 'sheet:' name")

    sh = Sheet(name=str(doc["sheet"]), paper=str(doc.get("paper", "B")),
               libraries=[str(x) for x in doc.get("libraries", [])], source=path)

    t = doc.get("title", {}) or {}
    sh.title = TitleBlock(
        title=t.get("title", ""), rev=str(t.get("rev", "")), date=str(t.get("date", "")),
        company=t.get("company", "one-G simulation"),
        origin=t.get("origin", ""), refs=t.get("refs", ""),
    )

    for ref, s in (doc.get("symbols") or {}).items():
        if not isinstance(s, dict) or "at" not in s:
            raise KsirError(f"symbol {ref}: must be a mapping with at:")
        spec = SymbolSpec(
            ref=str(ref), at=_pair(s["at"], f"symbol {ref}"),
            value=str(s.get("value", "")), kind=s.get("type"), lib=s.get("lib"),
            footprint=s.get("footprint"), pkg=str(s.get("pkg", "0402")),
            rot=int(s.get("rot", 0)), unit=int(s.get("unit", 1)),
        )
        spec.validate()
        sh.symbols[spec.ref] = spec

    for name, n in (doc.get("nets") or {}).items():
        if isinstance(n, list):
            pins, power = n, None
        elif isinstance(n, dict):
            pins, power = n.get("pins", []), n.get("power")
        else:
            raise KsirError(f"net {name}: must be a list of endpoints or a mapping")
        eps = [Endpoint.parse(str(p), str(name)) for p in pins]
        for ep in eps:
            if ep.ref not in sh.symbols:
                raise KsirError(f"net {name}: endpoint {ep.dump()} references "
                                f"unknown symbol {ep.ref!r}")
        sh.nets.append(NetSpec(str(name), eps, power))

    for name, h in (doc.get("hier_pins") or {}).items():
        if not isinstance(h, dict) or h.get("shape") not in _HIER_SHAPES:
            raise KsirError(f"hier pin {name}: need shape: one of {sorted(_HIER_SHAPES)}")
        sh.hier_pins.append(HierPin(str(name), h["shape"], _pair(h["at"], f"hier {name}")))

    for f in doc.get("pwr_flags") or []:
        d = f.get("dir", "up")
        if d not in _DIRECTIONS:
            raise KsirError(f"pwr_flag {f.get('net')}: bad dir {d!r}")
        sh.pwr_flags.append(PwrFlag(str(f["net"]), _pair(f["at"], "pwr_flag"), d))

    for b in doc.get("blocks") or []:
        r = b.get("rect")
        if not (isinstance(r, list) and len(r) == 4):
            raise KsirError(f"block {b.get('title')!r}: rect must be [x0,y0,x1,y1]")
        sh.blocks.append(BlockRect(str(b["title"]), tuple(float(x) for x in r)))

    sh.no_connects = [Endpoint.parse(str(p), "no_connects")
                      for p in doc.get("no_connects") or []]

    for n in doc.get("notes") or []:
        sh.notes.append(Note(str(n["text"]), _pair(n["at"], "note"),
                             _pair(n["size"], "note")))

    geo = doc.get("geometry")
    if geo is not None:
        if not isinstance(geo, dict):
            raise KsirError("geometry: must be a mapping")
        sh.geometry = geo
    return sh


# --- canonical serialization (ksir fmt) --------------------------------------

def dump(sh: Sheet) -> str:
    """Canonical YAML: fixed section order, flow-style leaf mappings, so that
    load->dump is reproducible and diffs stay minimal and line-oriented."""
    out: list[str] = ["ksir: 1", f"sheet: {sh.name}", f"paper: {sh.paper}"]
    if sh.libraries:
        out.append("libraries:")
        out += [f"  - {p}" for p in sh.libraries]
    t = sh.title
    if any([t.title, t.rev, t.date, t.origin, t.refs]):
        out.append("title:")
        for k in ("title", "rev", "date", "company", "origin", "refs"):
            v = getattr(t, k)
            if v:
                out.append(f"  {k}: {_q(v)}")
    if sh.symbols:
        out.append("symbols:")
        for ref, s in sh.symbols.items():
            kv = []
            if s.kind:
                kv.append(f"type: {s.kind}")
            if s.lib:
                kv.append(f"lib: {_q(s.lib)}")
            kv.append(f"value: {_q(s.value)}")
            if s.kind in ("R", "C") and s.pkg != "0402":
                kv.append(f"pkg: {_q(s.pkg)}")
            if s.footprint:
                kv.append(f"footprint: {_q(s.footprint)}")
            kv.append(f"at: [{_n(s.at[0])}, {_n(s.at[1])}]")
            if s.rot:
                kv.append(f"rot: {s.rot}")
            if s.unit != 1:
                kv.append(f"unit: {s.unit}")
            out.append(f"  {ref}: {{{', '.join(kv)}}}")
    if sh.nets:
        out.append("nets:")
        for n in sh.nets:
            eps = ", ".join(ep.dump() for ep in n.endpoints)
            if n.power:
                out.append(f"  {n.name}:")
                out.append(f"    power: {_q(n.power)}")
                out.append(f"    pins: [{eps}]")
            else:
                out.append(f"  {n.name}: [{eps}]")
    if sh.hier_pins:
        out.append("hier_pins:")
        for h in sh.hier_pins:
            out.append(f"  {h.name}: {{shape: {h.shape}, "
                       f"at: [{_n(h.at[0])}, {_n(h.at[1])}]}}")
    if sh.pwr_flags:
        out.append("pwr_flags:")
        for f in sh.pwr_flags:
            out.append(f"  - {{net: {f.net}, at: [{_n(f.at[0])}, {_n(f.at[1])}], "
                       f"dir: {f.direction}}}")
    if sh.blocks:
        out.append("blocks:")
        for b in sh.blocks:
            r = ", ".join(_n(x) for x in b.rect)
            out.append(f"  - {{title: {_q(b.title)}, rect: [{r}]}}")
    if sh.no_connects:
        out.append(f"no_connects: [{', '.join(ep.dump() for ep in sh.no_connects)}]")
    if sh.notes:
        out.append("notes:")
        for n in sh.notes:
            out.append(f"  - {{text: {_q(n.text)}, at: [{_n(n.at[0])}, {_n(n.at[1])}], "
                       f"size: [{_n(n.size[0])}, {_n(n.size[1])}]}}")
    if sh.geometry is not None:
        # machine-emitted section: PyYAML block dump, insertion order kept so the
        # serialization is deterministic for a given source document
        out.append(yaml.safe_dump({"geometry": sh.geometry},
                                  sort_keys=False, width=100).rstrip())
    return "\n".join(out) + "\n"


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _n(x: float) -> str:
    return str(int(x)) if float(x) == int(x) else str(x)

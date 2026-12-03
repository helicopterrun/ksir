"""check.py — the post-compile acceptance test for a leaf sheet.

Library port of the LVDS project's validate_sheet.py, with the same three gates:

  1. ERC (kicad-cli sch erc), each violation classified ALLOWED (documented
     partial-build artifacts that vanish at integration) or REAL:
       * pin_not_connected on a hierarchical label with no parent sheet yet
       * (power_)pin_not_driven on a net that is a hierarchical INPUT here —
         its driver is the not-yet-wired parent
     Everything else is REAL and fails.
  2. Netlist node counts, with optional per-net expectations — catches the
     "net silently absorbed into GND" bug class that node-blind ERC passes.
  3. Diode polarity (pin1=K cathode / pin2=A anode on the project D symbols),
     with optional expectations — the only gate that catches a reversed diode.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import netdiff


@dataclass
class CheckResult:
    ok: bool = True
    lines: list[str] = field(default_factory=list)

    def say(self, s: str = "") -> None:
        self.lines.append(s)

    def fail(self) -> None:
        self.ok = False

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def run_erc(sch: str | Path) -> str:
    with tempfile.NamedTemporaryFile(suffix=".rpt", delete=False) as f:
        rpt = f.name
    try:
        subprocess.run(
            ["kicad-cli", "sch", "erc", "--severity-error", "--output", rpt, str(sch)],
            capture_output=True, text=True,
        )
        return Path(rpt).read_text(encoding="utf-8")
    finally:
        Path(rpt).unlink(missing_ok=True)


def input_hier_nets(sch: str | Path) -> set[str]:
    """Net names with a hierarchical INPUT (or bidirectional) label on this sheet
    — their driver lives in the not-yet-connected parent."""
    text = Path(sch).read_text(encoding="utf-8")
    nets = set()
    for m in re.finditer(r'\(hierarchical_label\s+"([^"]+)"(.*?)\(uuid', text, re.S):
        name, body = m.group(1), m.group(2)
        sm = re.search(r"\(shape\s+(\w+)\)", body)
        if sm and sm.group(1) in ("input", "bidirectional"):
            nets.add(name.lstrip("/"))
    return nets


def classify_erc(report: str, pin_net: dict, in_nets: set):
    """Return (allowed, real) lists of one-line violation descriptions."""
    allowed, real = [], []
    blocks = re.findall(
        r"\[(\w+)\]:\s*(.+?)\n(?:\s*;.*\n)?\s*@\(([^)]*)\):\s*(.+)", report
    )
    for vtype, msg, loc, where in blocks:
        line = f"[{vtype}] {msg.strip()} @ {loc.strip()} ({where.strip()})"
        allowed_hier_pin = (
            vtype == "pin_not_connected"
            and "Hierarchical label" in msg
            and "non-existent parent sheet" in msg
        )
        driven_by_parent = False
        if vtype in ("pin_not_driven", "power_pin_not_driven"):
            pm = re.search(r"Symbol\s+(\S+)\s+Pin\s+(\S+)", where)
            if pm:
                net = pin_net.get((pm.group(1), pm.group(2)))
                driven_by_parent = net in in_nets
                if driven_by_parent:
                    line += f"  [net {net} is a hier input -> driven by parent]"
        (allowed if (allowed_hier_pin or driven_by_parent) else real).append(line)
    return allowed, real


def _diodes(root) -> dict:
    """ref -> (value, part) for 2-terminal project diode symbols."""
    out = {}
    for comp in root.iter("comp"):
        ls = comp.find("libsource")
        part = ls.get("part") if ls is not None else ""
        if part in ("D", "D_Schottky"):
            out[comp.get("ref")] = (comp.findtext("value") or "", part)
    return out


def check_sheet(sch: str | Path, expect: dict | None = None) -> CheckResult:
    """The full acceptance test. `expect` maps net name -> node count and/or
    diode ref -> {"cathode": net, "anode": net} (either side may be omitted)."""
    res = CheckResult()
    expect = expect or {}

    root = netdiff.export_xml(sch)
    nl = netdiff.canonical(root)
    # pin->net including power symbols (ERC lines reference #PWR/#FLG symbols too)
    pin_net = {}
    for net in root.iter("net"):
        name = (net.get("name") or "").lstrip("/")
        for n in net.findall("node"):
            pin_net[(n.get("ref"), n.get("pin"))] = name
    in_nets = input_hier_nets(sch)

    res.say(f"== ERC: {sch} ==")
    allowed, real = classify_erc(run_erc(sch), pin_net, in_nets)
    for v in allowed:
        res.say(f"  ALLOWED  {v}")
    for v in real:
        res.say(f"  ERROR    {v}")
    if real:
        res.fail()
        res.say(f"  -> {len(real)} real ERC error(s)")
    else:
        res.say(f"  -> ERC clean ({len(allowed)} allowed partial-build exception(s))")

    net_expect = {k: v for k, v in expect.items() if not isinstance(v, dict)}
    diode_expect = {k: v for k, v in expect.items() if isinstance(v, dict)}

    res.say("")
    res.say("== Netlist node counts ==")
    for name in sorted(nl):
        nodes = nl[name]
        tag = ""
        if name in net_expect:
            if len(nodes) == net_expect[name]:
                tag = "  OK"
            else:
                tag = f"  MISMATCH (expected {net_expect[name]})"
                res.fail()
        res.say(f"  {name:24s} {len(nodes):2d}{tag}   {', '.join(nodes)}")
    missing = [n for n in net_expect if n not in nl]
    if missing:
        res.fail()
        res.say(f"  MISSING NETS (expected, absent from netlist): {missing}")

    res.say("")
    res.say("== Diode polarity (pin1=K cathode, pin2=A anode) ==")
    diodes = _diodes(root)
    if not diodes:
        res.say("  (no D / D_Schottky on this sheet)")
    for ref in sorted(diodes):
        val, _part = diodes[ref]
        k = pin_net.get((ref, "1"), "?")
        a = pin_net.get((ref, "2"), "?")
        tag = ""
        if ref in diode_expect:
            want_k = diode_expect[ref].get("cathode")
            want_a = diode_expect[ref].get("anode")
            if (want_k in (None, k)) and (want_a in (None, a)):
                tag = "  OK"
            else:
                tag = f"  REVERSED/MISMATCH (expected K={want_k} A={want_a})"
                res.fail()
        res.say(f"  {ref:5s} {val:12s}  K(1)={k:14s} A(2)={a:14s}{tag}")
    missing_d = [d for d in diode_expect if d not in diodes]
    if missing_d:
        res.fail()
        res.say(f"  MISSING DIODES (expected, absent from netlist): {missing_d}")

    res.say("")
    res.say("== RESULT == " + ("PASS" if res.ok else "FAIL"))
    return res

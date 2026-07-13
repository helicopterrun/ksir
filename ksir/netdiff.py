"""netdiff.py — the canonical-netlist oracle.

Fidelity in ksir is defined by the netlist, never by byte-identical
s-expressions: two schematics are equivalent iff their canonical netlists match.
The canonical form is {net_name -> sorted ["REF.PIN", ...]} taken from
`kicad-cli sch export netlist --format kicadxml`, with:

  * power/virtual symbols (# refs) excluded — they never reach the PCB
  * net names stripped of the leading "/" a standalone leaf-sheet export adds
  * nets left with zero real nodes dropped
  * single-node auto-named "unconnected-(...)" nets dropped — they carry no
    connectivity (a pin joining/leaving a real net still shows on that net's
    side of the diff), and KiCad's exporter is not even self-consistent about
    emitting them: whether an NC-marked pin appears depends unreproducibly on
    the symbol's (instances ...) path and pin type. Dangling-pin policy is
    ERC's job (the check gate), not the netlist oracle's.

KiCad itself is the net resolver — connectivity is never re-derived from wire
geometry here (that re-derivation is the bug class that silently merged nets
into GND on the LVDS sprint).
"""
from __future__ import annotations

import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

Netlist = dict[str, list[str]]


class NetlistError(RuntimeError):
    pass


def export_xml(sch: str | Path) -> ET.Element:
    """Run kicad-cli netlist export on a schematic, return the parsed XML root."""
    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as f:
        xml = f.name
    try:
        r = subprocess.run(
            ["kicad-cli", "sch", "export", "netlist", "--format", "kicadxml",
             "--output", xml, str(sch)],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise NetlistError(f"kicad-cli netlist export failed for {sch}:\n{r.stderr}")
        return ET.parse(xml).getroot()
    finally:
        Path(xml).unlink(missing_ok=True)


def canonical(root: ET.Element) -> Netlist:
    """XML netlist root -> canonical {net: sorted [ref.pin]} (real parts only)."""
    nets: Netlist = {}
    for net in root.iter("net"):
        name = (net.get("name") or "").lstrip("/")
        nodes = sorted(
            f"{n.get('ref')}.{n.get('pin')}"
            for n in net.findall("node")
            if not (n.get("ref") or "").startswith("#")
        )
        if not nodes:
            continue
        if name.startswith("unconnected-(") and len(nodes) == 1:
            continue
        nets[name] = nodes
    return nets


def netlist(sch: str | Path) -> Netlist:
    return canonical(export_xml(sch))


def pin_net_map(nl: Netlist) -> dict[tuple[str, str], str]:
    """{(ref, pin): net} — used by the ERC triage to resolve driven-by-parent."""
    out = {}
    for name, nodes in nl.items():
        for node in nodes:
            ref, _, pin = node.rpartition(".")
            out[(ref, pin)] = name
    return out


def diff(a: Netlist, b: Netlist) -> list[str]:
    """Human-readable delta lines from netlist a to netlist b. Empty == identical.

    Net renames (same node set under a different name) are reported as one
    `~ renamed` line, not a remove+add pair — a rename is netlist-visible but
    electrically benign, and the caller decides whether it was intended.
    """
    lines: list[str] = []
    a_bynodes = {tuple(v): k for k, v in a.items()}
    b_bynodes = {tuple(v): k for k, v in b.items()}
    for name in sorted(a.keys() - b.keys()):
        other = b_bynodes.get(tuple(a[name]))
        if other and other not in a:
            lines.append(f"~ renamed {name} -> {other}  ({', '.join(a[name])})")
        else:
            lines.append(f"- net {name}  ({', '.join(a[name])})")
    for name in sorted(b.keys() - a.keys()):
        if tuple(b[name]) in a_bynodes and a_bynodes[tuple(b[name])] not in b:
            continue  # reported as the rename above
        lines.append(f"+ net {name}  ({', '.join(b[name])})")
    for name in sorted(a.keys() & b.keys()):
        na, nb = set(a[name]), set(b[name])
        if na == nb:
            continue
        for node in sorted(na - nb):
            lines.append(f"- {name}: {node}")
        for node in sorted(nb - na):
            lines.append(f"+ {name}: {node}")
    return lines


def format_diff(lines: list[str]) -> str:
    return "netlists identical\n" if not lines else "\n".join(lines) + "\n"

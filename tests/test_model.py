"""Model + canonical-format tests (no kicad-cli / kicad-sch-api needed)."""
import textwrap
from pathlib import Path

import pytest

from ksir import model
from ksir.model import Endpoint, KsirError

DOC = textwrap.dedent("""\
    ksir: 1
    sheet: demo
    paper: B
    libraries:
      - ../Library/0_Project_Defaults.kicad_sym
    title:
      title: "Demo"
      rev: "1"
      date: "2026-07-12"
    symbols:
      U1: {lib: "0_External:AP63203", value: AP63203, footprint: "0_External:TSOT", at: [60, 46]}
      C1: {type: C, value: 100nF, at: [28, 48]}
      R1: {type: R, value: 1k, at: [149, 68], rot: 90}
    nets:
      VIN: [U1.3@left, C1.1]
      GND:
        power: "power:GND"
        pins: [C1.2]
    hier_pins:
      VIN: {shape: input, at: [20, 44]}
    pwr_flags:
      - {net: GND, at: [70, 60], dir: down}
    blocks:
      - {title: "DEMO", rect: [22, 28, 118, 58]}
    """)


def _load(tmp_path: Path, text: str = DOC) -> model.Sheet:
    p = tmp_path / "demo.ksir"
    p.write_text(text, encoding="utf-8")
    return model.load(p)


def test_load_basic(tmp_path):
    sh = _load(tmp_path)
    assert sh.name == "demo" and sh.paper == "B"
    assert set(sh.symbols) == {"U1", "C1", "R1"}
    assert sh.symbols["R1"].rot == 90
    nets = {n.name: n for n in sh.nets}
    assert nets["GND"].power == "power:GND"
    assert [ep.dump() for ep in nets["VIN"].endpoints] == ["U1.3@left", "C1.1"]
    assert sh.hier_pins[0].shape == "input"


def test_endpoint_parse():
    ep = Endpoint.parse("U4.13@right:3", "X")
    assert (ep.ref, ep.pin, ep.direction, ep.length) == ("U4", "13", "right", 3)
    assert Endpoint.parse("C1.2", "X").direction is None
    with pytest.raises(KsirError):
        Endpoint.parse("C1", "X")
    with pytest.raises(KsirError):
        Endpoint.parse("C1.2@sideways", "X")


def test_unknown_symbol_in_net(tmp_path):
    with pytest.raises(KsirError, match="unknown symbol"):
        _load(tmp_path, DOC.replace("C1.1", "C9.1"))


def test_symbol_needs_exactly_one_of_type_or_lib(tmp_path):
    bad = DOC.replace('{type: C, value: 100nF, at: [28, 48]}',
                      '{value: 100nF, at: [28, 48]}')
    with pytest.raises(KsirError, match="exactly one"):
        _load(tmp_path, bad)


def test_fmt_roundtrip_stable(tmp_path):
    sh = _load(tmp_path)
    once = model.dump(sh)
    p = tmp_path / "again.ksir"
    p.write_text(once, encoding="utf-8")
    twice = model.dump(model.load(p))
    assert once == twice          # canonical form is a fixed point

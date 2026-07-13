"""Netlist canonicalization + diff tests (pure; canned XML, no kicad-cli)."""
import xml.etree.ElementTree as ET

from ksir import netdiff

XML = """<export>
  <nets>
    <net code="1" name="/VIN"><node ref="U1" pin="3"/><node ref="C1" pin="1"/></net>
    <net code="2" name="GND"><node ref="C1" pin="2"/><node ref="#PWR01" pin="1"/></net>
    <net code="3" name="/ONLY_PWR"><node ref="#FLG01" pin="1"/></net>
  </nets>
</export>"""


def test_canonical():
    nl = netdiff.canonical(ET.fromstring(XML))
    assert nl == {"VIN": ["C1.1", "U1.3"], "GND": ["C1.2"]}   # sorted, no #, no /


def test_canonical_drops_singleton_unconnected():
    xml = """<export><nets>
      <net name="unconnected-(U1-PA3-Pad5)"><node ref="U1" pin="5"/></net>
      <net name="unconnected-(U6-CTRL-Pad2)">
        <node ref="U6" pin="2"/><node ref="R206" pin="2"/>
      </net>
    </nets></export>"""
    nl = netdiff.canonical(ET.fromstring(xml))
    # 1-node auto nets are exporter noise; multi-node ones are real connections
    assert nl == {"unconnected-(U6-CTRL-Pad2)": ["R206.2", "U6.2"]}


def test_diff_identical():
    a = {"VIN": ["C1.1", "U1.3"]}
    assert netdiff.diff(a, dict(a)) == []


def test_diff_node_moved():
    a = {"VIN": ["C1.1", "U1.3"], "GND": ["C1.2"]}
    b = {"VIN": ["U1.3"], "GND": ["C1.1", "C1.2"]}
    lines = netdiff.diff(a, b)
    assert "- VIN: C1.1" in lines and "+ GND: C1.1" in lines


def test_diff_rename_reported_once():
    a = {"OLD": ["C1.1", "U1.3"]}
    b = {"NEW": ["C1.1", "U1.3"]}
    lines = netdiff.diff(a, b)
    assert lines == ["~ renamed OLD -> NEW  (C1.1, U1.3)"]


def test_diff_added_net():
    lines = netdiff.diff({}, {"LED5": ["D1.2", "R1.2"]})
    assert lines == ["+ net LED5  (D1.2, R1.2)"]


def test_pin_net_map():
    m = netdiff.pin_net_map({"VIN": ["C1.1", "U1.3"]})
    assert m[("U1", "3")] == "VIN" and m[("C1", "1")] == "VIN"

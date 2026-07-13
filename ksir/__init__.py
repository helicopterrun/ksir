"""ksir — KiCad Schematic Intermediate Representation.

A `.ksir` file is one YAML document describing one hierarchical leaf sheet:
symbols keyed by reference designator, nets keyed by name, hierarchical pins,
block rectangles, and title-block metadata. `ksir compile` turns it into a
KiCad-10 `.kicad_sch` deterministically; the acceptance oracle is the canonical
netlist (`ksir diff`), never byte-identity.

The design intent: the .ksir file is the surface an LLM (or a human) edits with
targeted text changes — nobody hand-edits s-expressions. All the KiCad-10 format
gotchas earned on the LVDS Driver V1 sprint live in ksir.place, ported from that
project's sheetgen.py.
"""

__version__ = "0.1.0"

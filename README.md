# ksir — KiCad Schematic Intermediate Representation

An LLM-editable YAML format for hierarchical KiCad-10 leaf sheets that compiles
deterministically to `.kicad_sch`. The idea (clean-room, inspired by studying how
Trace's `.trace_sch` compile step works): **the file the AI edits should never be
the s-expression file.** A `.ksir` document has stable keys (symbols by refdes,
nets by name), so a one-line semantic change is a one-line diff — safe for
targeted `search_replace`-style edits — and the compiler replays all the earned
KiCad-10 format handling on every save.

Fidelity is defined by the **canonical netlist** (`ksir diff`), never byte
identity: a compile is correct iff the netlist is identical, real ERC errors are
zero, and the render is acceptable.

## Commands

```sh
ksir compile buck.ksir          # -> buck.kicad_sch + netlist-diff + acceptance check
ksir check   buck.kicad_sch     # ERC triage + node counts + diode polarity
ksir diff    a.kicad_sch b.kicad_sch
ksir fmt     buck.ksir          # canonical rewrite
ksir decompile sheet.kicad_sch  # print the .ksir an existing sheet decompiles to
ksir adopt   sheet.kicad_sch    # decompile -> recompile -> netlist-diff; writes sheet.ksir only if identical
```

Exit codes: `0` pass, `1` fail, `2` setup error (kicad-bench convention).

## Format sketch

```yaml
ksir: 1
sheet: buck
paper: B
libraries: [../Library/0_Project_Defaults.kicad_sym, ../Library/0_External.kicad_sym]
symbols:
  U4:  {lib: "0_External:AP63203", value: AP63203, footprint: "...", at: [60, 46]}
  C50: {type: C, value: 10uF/25V, pkg: "0805", at: [28, 48]}
nets:
  VIN_12V: [U4.3@left, C50.1]        # endpoints REF.PIN[@dir[:len]]
  GND: {power: "power:GND", pins: [U4.4@right, C50.2]}
hier_pins:
  VIN_12V: {shape: input, at: [20, 44]}
pwr_flags:
  - {net: GND, at: [70, 60], dir: down}
blocks:
  - {title: "12V -> 3V3 BUCK", rect: [22, 28, 118, 58]}
```

Coordinates are 50-mil grid units. Stub directions default to `1@up / 2@down`
for vertical R/C/L and to down/up for `power:` nets; everything else requires an
explicit `@dir` (an error, not a guess).

## Where the hard-won knowledge lives

- `ksir/place.py` — the placement/styling engine, ported from the LVDS Driver V1
  `sheetgen.py`: KiCad-10 version patch (via `kicad_bench.core.kicad10`), ANSI-B
  paper patch, label rotation/justify matrix, straight-stubs-only, never-rotated
  power symbols, per-unit IC placement, ref/value text styling. Plus one gotcha
  the netlist oracle caught that the LVDS sprint never hit: **ksa 0.5.x rotates
  pin positions with the wrong sign for rot-90/270 symbols** (corrected in
  `SheetBuilder.pin`).
- `ksir/check.py` — the acceptance test (port of `validate_sheet.py`): ERC with
  partial-build triage, netlist node-count expectations, diode polarity.
- `ksir/netdiff.py` — the oracle. KiCad (`kicad-cli` netlist export) is always
  the net resolver; connectivity is never re-derived from wire geometry.

## Verified

`buck.ksir` (transcribed from the LVDS `build_buck_sheet.py` + the hand-added
200-series debug kit) compiles **netlist-identical** to the project's real
`buck.kicad_sch`, ERC-clean, with correct KiCad-10 markers.

Requires: Python ≥ 3.11, `kicad-cli` (KiCad 10) on PATH, kicad-bench installed.

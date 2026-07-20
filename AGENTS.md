# ksir

## Project Shape

`ksir` is the KiCad Schematic Intermediate Representation: an LLM-editable YAML
format for hierarchical KiCad-10 leaf sheets that compiles deterministically to
`.kicad_sch`.

The guiding idea is that agents edit `.ksir`, not KiCad S-expression files. A
semantic schematic change should be a small YAML diff, and the compiler is
responsible for replaying KiCad-10 formatting and placement rules.

## Correctness Boundary

- Fidelity is defined by the canonical netlist, not byte identity.
- A compile is correct when the netlist is identical to expectations, real ERC
  errors are zero, and the render is acceptable.
- Connectivity is resolved by KiCad through `kicad-cli` netlist export; do not
  rederive connectivity from wire geometry when the netlist oracle is available.
- Coordinates are 50-mil grid units.
- Stub directions have only the documented defaults. For other cases, require an
  explicit direction and fail instead of guessing.
- `ksir adopt` writes a `.ksir` only after decompile, recompile, and netlist-diff
  prove the round trip is netlist-identical.

## Important Modules

- `ksir/model.py`: YAML model, validation, and canonical dump/load behavior.
- `ksir/place.py`: placement and KiCad-10 schematic emission details.
- `ksir/check.py`: acceptance checks including ERC triage, node counts, and diode
  polarity.
- `ksir/netdiff.py`: canonical netlist comparison and diff formatting.
- `ksir/cli.py`: command surface and exit-code behavior.

## Development

- Requires Python 3.11 or newer, KiCad 10 `kicad-cli` on `PATH`, and
  `kicad-bench` installed.
- Install with `pip install -e . --break-system-packages`.
- Run pure tests with `python3 -m pytest tests/ -q`.
- Use `ksir fmt <sheet.ksir>` to rewrite YAML into canonical form.
- Use `ksir compile <sheet.ksir>` to generate the schematic, print the netlist diff,
  and run the acceptance check.
- Exit codes follow the kicad-bench convention: `0` pass, `1` fail, `2` setup
  error.

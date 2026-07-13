"""cli.py — the `ksir` command.

    ksir compile <sheet.ksir> [--out X.kicad_sch] [--expect nets.json]
        Compile to .kicad_sch. If the output file already exists, its netlist is
        captured FIRST and the printed netlist-diff shows exactly what the edit
        changed — the human gate for incremental edits. Runs the acceptance
        check afterwards. The diff is also written to <out dir>/output/
        ksir_last_diff.txt when that directory exists (the sidecar reads it).
    ksir check <sheet.kicad_sch> [--expect nets.json]
        Run the acceptance test alone (ERC triage + node counts + diode polarity).
    ksir diff <a.kicad_sch> <b.kicad_sch>
        Canonical netlist diff between any two schematics.
    ksir fmt <sheet.ksir>
        Rewrite the file in canonical form (stable ordering, minimal diffs).
    ksir decompile / adopt
        Not yet implemented (v0.2 — the round-trip milestone).

Exit codes follow the kicad-bench convention: 0 pass, 1 fail, 2 setup error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import compile as compiler
from . import model, netdiff
from .check import check_sheet
from .model import KsirError


def _cmd_compile(args) -> int:
    ksir_path = Path(args.ksir)
    sh = model.load(ksir_path)
    out = Path(args.out) if args.out else ksir_path.parent / f"{sh.name}.kicad_sch"

    before = None
    if out.exists():
        before = netdiff.netlist(out)

    built = compiler.compile_file(ksir_path, out)
    print(f"compiled {ksir_path.name} -> {built}")

    after = netdiff.netlist(built)
    if before is not None:
        lines = netdiff.diff(before, after)
        print("== netlist diff (old -> new) ==")
        print(netdiff.format_diff(lines), end="")
        outdir = built.parent / "output"
        if outdir.is_dir():
            (outdir / "ksir_last_diff.txt").write_text(netdiff.format_diff(lines))
    else:
        print(f"== new file: {len(after)} nets ==")

    expect = json.loads(Path(args.expect).read_text()) if args.expect else None
    res = check_sheet(built, expect)
    print(res.text(), end="")
    return 0 if res.ok else 1


def _cmd_check(args) -> int:
    expect = json.loads(Path(args.expect).read_text()) if args.expect else None
    res = check_sheet(args.schematic, expect)
    print(res.text(), end="")
    return 0 if res.ok else 1


def _cmd_diff(args) -> int:
    lines = netdiff.diff(netdiff.netlist(args.a), netdiff.netlist(args.b))
    print(netdiff.format_diff(lines), end="")
    return 0 if not lines else 1


def _cmd_fmt(args) -> int:
    p = Path(args.ksir)
    sh = model.load(p)
    p.write_text(model.dump(sh))
    print(f"formatted {p}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ksir", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compile", help="compile .ksir -> .kicad_sch (+diff +check)")
    c.add_argument("ksir")
    c.add_argument("--out", help="output .kicad_sch (default: <sheet>.kicad_sch beside the .ksir)")
    c.add_argument("--expect", help="JSON expectations for the acceptance check")
    c.set_defaults(fn=_cmd_compile)

    k = sub.add_parser("check", help="acceptance test on a .kicad_sch")
    k.add_argument("schematic")
    k.add_argument("--expect")
    k.set_defaults(fn=_cmd_check)

    d = sub.add_parser("diff", help="canonical netlist diff between two schematics")
    d.add_argument("a")
    d.add_argument("b")
    d.set_defaults(fn=_cmd_diff)

    f = sub.add_parser("fmt", help="rewrite a .ksir in canonical form")
    f.add_argument("ksir")
    f.set_defaults(fn=_cmd_fmt)

    for name in ("decompile", "adopt"):
        s = sub.add_parser(name, help="(v0.2 — not yet implemented)")
        s.add_argument("path", nargs="?")
        s.set_defaults(fn=lambda a, n=name: _nyi(n))

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except KsirError as e:
        print(f"ksir: {e}", file=sys.stderr)
        return 2
    except netdiff.NetlistError as e:
        print(f"ksir: {e}", file=sys.stderr)
        return 2
    except FileNotFoundError as e:
        print(f"ksir: {e}", file=sys.stderr)
        return 2


def _nyi(name: str) -> int:
    print(f"ksir: {name} is the v0.2 round-trip milestone — not implemented yet",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

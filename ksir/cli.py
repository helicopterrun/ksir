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
    ksir decompile <sheet.kicad_sch>
        Print the .ksir an existing sheet decompiles to (read-only).
    ksir adopt <sheet.kicad_sch>
        Decompile, recompile, netlist-diff; writes <sheet>.ksir only if the round
        trip is netlist-identical.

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
        _record_diff(built, lines)
    else:
        print(f"== new file: {len(after)} nets ==")

    expect = json.loads(Path(args.expect).read_text(encoding="utf-8")) if args.expect else None
    res = check_sheet(built, expect)
    print(res.text(), end="")
    if not res.ok:
        return 1
    if getattr(args, "commit", False):
        _git_commit(ksir_path, built,
                    lines if before is not None else [f"new sheet, {len(after)} nets"])
    return 0


def _record_diff(built: Path, lines: list[str]) -> None:
    """Drop the netlist delta where the kb sidecar's Changes tab reads it:
    <git toplevel>/output/ksir_last_diff.txt (output/ is regenerable+gitignored
    by project convention). Falls back to a sibling output/ dir; never fails."""
    import subprocess
    try:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, cwd=str(built.parent))
        top = Path(r.stdout.strip()) if r.returncode == 0 else built.parent
        outdir = top / "output"
        outdir.mkdir(exist_ok=True)
        (outdir / "ksir_last_diff.txt").write_text(
            f"{built.name}\n" + netdiff.format_diff(lines), encoding="utf-8")
    except OSError:
        pass


def _git_commit(ksir_path: Path, built: Path, diff_lines: list[str]) -> None:
    """Auto-version a successful compile: one git commit covering the .ksir and
    its compiled sheet, with the netlist delta as the message body — every agent
    edit becomes independently revertable (the cheap version of Trace's
    .history/ snapshots; projects are already git repos)."""
    import subprocess
    summary = ("no netlist change" if not diff_lines
               else diff_lines[0] + (f" (+{len(diff_lines) - 1} more)"
                                     if len(diff_lines) > 1 else ""))
    body = "\n".join(diff_lines)
    msg = f"ksir: {built.stem} — {summary}\n\n{body}\n"
    r = subprocess.run(["git", "add", "--", str(ksir_path), str(built)],
                       capture_output=True, text=True, cwd=str(built.parent))
    if r.returncode != 0:
        print(f"--commit: git add failed: {r.stderr.strip()}", file=sys.stderr)
        return
    r = subprocess.run(["git", "commit", "-m", msg],
                       capture_output=True, text=True, cwd=str(built.parent))
    if r.returncode == 0:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True,
                              cwd=str(built.parent)).stdout.strip()
        print(f"committed {head}: {summary}")
    else:
        out = (r.stdout + r.stderr).strip()
        print(f"--commit: git commit failed: {out}", file=sys.stderr)


def _cmd_check(args) -> int:
    expect = json.loads(Path(args.expect).read_text(encoding="utf-8")) if args.expect else None
    res = check_sheet(args.schematic, expect)
    print(res.text(), end="")
    return 0 if res.ok else 1


def _cmd_diff(args) -> int:
    lines = netdiff.diff(netdiff.netlist(args.a), netdiff.netlist(args.b))
    print(netdiff.format_diff(lines), end="")
    return 0 if not lines else 1


def _cmd_decompile(args) -> int:
    from . import decompile as dc
    sch = Path(args.schematic)
    sh = dc.decompile(sch, libraries=dc.discover_libraries(sch))
    print(model.dump(sh), end="")
    return 0


def _cmd_adopt(args) -> int:
    import tempfile

    from . import decompile as dc
    sch = Path(args.schematic)
    out = Path(args.out) if args.out else sch.with_suffix(".ksir")
    if out.exists() and not args.force:
        print(f"ksir: {out} already exists (use --force to resync)", file=sys.stderr)
        return 2

    import os
    # discovered relative to the sheet dir; store relative to where the .ksir lives
    libs = [os.path.relpath((sch.parent / l).resolve(), out.parent.resolve())
            for l in dc.discover_libraries(sch)]
    sh = dc.decompile(sch, libraries=libs)
    text = model.dump(sh)

    # the closed-loop gate: serialize -> reload -> recompile -> netlist-diff
    with tempfile.TemporaryDirectory() as td:
        trial_ksir = Path(td) / out.name
        trial_ksir.write_text(text, encoding="utf-8")
        reloaded = model.load(trial_ksir)
        reloaded.source = out            # resolve libraries as if beside the sheet
        trial_sch = Path(td) / sch.name
        compiler.compile_sheet(reloaded, trial_sch)
        lines = netdiff.diff(netdiff.netlist(sch), netdiff.netlist(trial_sch))

    if lines:
        print(f"ADOPT REFUSED — recompile is not netlist-identical to {sch.name}:")
        print(netdiff.format_diff(lines), end="")
        return 1
    out.write_text(text, encoding="utf-8")
    n_sym = len(sh.symbols)
    n_net = len(sh.nets)
    print(f"adopted {sch.name} -> {out}  ({n_sym} symbols, {n_net} nets, "
          f"round-trip netlist-identical)")
    return 0


def _cmd_fmt(args) -> int:
    p = Path(args.ksir)
    sh = model.load(p)
    p.write_text(model.dump(sh), encoding="utf-8")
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
    c.add_argument("--commit", action="store_true",
                   help="on PASS, git-commit the .ksir + sheet with the netlist "
                        "diff as the message (auto-versioning)")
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

    dc = sub.add_parser("decompile", help="print the .ksir a sheet decompiles to")
    dc.add_argument("schematic")
    dc.set_defaults(fn=_cmd_decompile)

    ad = sub.add_parser(
        "adopt",
        help="decompile -> recompile -> netlist-diff gate; writes <sheet>.ksir "
             "only if the round-trip is netlist-identical")
    ad.add_argument("schematic")
    ad.add_argument("--out", help="output .ksir (default: <sheet>.ksir beside the schematic)")
    ad.add_argument("--force", action="store_true",
                    help="overwrite an existing .ksir (resync after hand edits)")
    ad.set_defaults(fn=_cmd_adopt)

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


if __name__ == "__main__":
    sys.exit(main())

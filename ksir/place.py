"""place.py — the sheet placement/styling engine.

Port of the LVDS Driver V1 project's scripts/sheetgen.py (same author, same
workspace): every KiCad-10 format gotcha earned on that sprint is baked in here
so no future sheet rediscovers them:

  * KiCad-10 format patch on save           (kicad-sch-api writes v9 markers,
                                             which KiCad 10 silently wipes)
  * ANSI "B" paper-size patch on save       (the API whitelist rejects letters)
  * Net-label rotation+justify matrix       (the API can't emit `right bottom`)
  * Block-title bold + justify patch        (texts.add can't set justify)
  * Straight stubs only, never L-stubs      (L-stubs caused silent net merges)
  * GND / power symbols never rotated
  * Multi-unit symbols: explicit per-unit placement; manual_stub for unit>1 pins
  * Project-default R/C/L/D symbols         (symmetric text; NOT Device:R)

Version/paper patching delegates to kicad_bench.core.kicad10 (the shared home of
those constants); the styling patches stay here because they are writer-specific.
"""
from __future__ import annotations

import pathlib
import re
from typing import Tuple

import kicad_sch_api as ksa

from kicad_bench.core.kicad10 import patch_paper, patch_version

# --- locked constants -------------------------------------------------------
G = 1.27                       # 50-mil grid, in mm. ALL anchors are integer * G.
STUB = 2                       # default stub length in grid units = 100 mil

# --- style sizes (from the hand-perfected LVDS reference sheet) --------------
MIL = 0.0254
TEXT_SIZE = 50 * MIL           # 50 mil — default text + symbol Reference
LABEL_SIZE = 40 * MIL          # 40 mil — net (in-wire) labels
REF_SIZE = 50 * MIL            # 50 mil — Reference designator
DESC_SIZE = 40 * MIL           # 40 mil italic — Value / description
BLOCK_SIZE = 100 * MIL         # 100 mil bold — block-rectangle heading
HIER_SIZE = 50 * MIL           # 50 mil — hierarchical (sheet-I/O) labels
# Symbol Reference/Value placement offsets (mm), by visual orientation:
_V_DX = 150 * MIL              # vertical sym: text anchor 150 mil right of centerline
_V_DY = 50 * MIL               #   ref 50 mil above center, desc 50 mil below center
_H_DESC_DY = 100 * MIL         # horizontal sym: desc 100 mil above centerline
_H_REF_DY = 200 * MIL          #   ref 200 mil above centerline
# lib_id leaf -> True if the symbol draws VERTICAL at rotation 0/180 (R/C/L/pot);
# diodes draw HORIZONTAL at 0/180, so they're the inverse.
_VERTICAL_AT_0 = {"R", "C", "L", "R_Potentiometer"}
_HORIZONTAL_AT_0 = {"D", "D_Schottky"}

# Direction unit vectors (schematic y grows DOWN).
_VEC = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


class _Point:
    """Minimal .x/.y holder matching what ksa's pin-position query returns."""
    __slots__ = ("x", "y")

    def __init__(self, x: float, y: float):
        self.x, self.y = x, y

# Net-label rotation + justify per stub direction. This matrix is the whole
# reason the low-level labels.add() is used: add_label() hardcodes justify and
# cannot emit `right bottom`.
_LABEL = {
    "up":    (90,  "left",  "bottom"),
    "down":  (270, "left",  "bottom"),
    "right": (0,   "left",  "bottom"),
    "left":  (0,   "right", "bottom"),
}

# package -> KiCad standard footprint (jellybeans live in KiCad's own libs)
_R_FP = {"0402": "Resistor_SMD:R_0402_1005Metric",
         "0603": "Resistor_SMD:R_0603_1608Metric",
         "0805": "Resistor_SMD:R_0805_2012Metric",
         "1206": "Resistor_SMD:R_1206_3216Metric"}
_C_FP = {"0402": "Capacitor_SMD:C_0402_1005Metric",
         "0603": "Capacitor_SMD:C_0603_1608Metric",
         "0805": "Capacitor_SMD:C_0805_2012Metric",
         "1206": "Capacitor_SMD:C_1206_3216Metric",
         "1210": "Capacitor_SMD:C_1210_3225Metric"}


class SheetBuilder:
    """Build one hierarchical .kicad_sch sheet. One instance per sheet/file."""

    def __init__(self, name: str, libraries=(), paper: str = "B"):
        cache = ksa.get_symbol_cache()
        for lib in libraries:
            cache.add_library_path(str(lib))
        self.sch = ksa.create_schematic(name)
        self.sch.set_paper_size("A3")   # placeholder; patched to `paper` on save
        self._paper = paper
        self._pwr_n = 0
        self._titles: list[Tuple[float, float]] = []
        self._placed: dict[str, Tuple[float, float, int]] = {}  # ref -> (x, y, rot)

    # -- coordinates ---------------------------------------------------------
    def gp(self, gx: float, gy: float) -> Tuple[float, float]:
        """grid units -> mm. Keep gx,gy integers (or .5 only when unavoidable)."""
        return (gx * G, gy * G)

    def _next_pwr(self) -> str:
        self._pwr_n += 1
        return f"#PWR0{self._pwr_n:03d}"

    # -- title block ---------------------------------------------------------
    def title_block(self, title, rev, date, company="one-G simulation",
                    origin="", refs=""):
        self.sch.set_title_block(
            title=title, rev=rev, date=date, company=company,
            comments={1: origin, 2: refs},
        )

    # -- passives (project-default symbols) -----------------------------------
    # rotation 0 = vertical, pin 1 top / pin 2 bottom.
    def _track(self, ref, gx, gy, rot):
        x, y = self.gp(gx, gy)
        self._placed[ref] = (x, y, int(rot) % 360)

    def R(self, ref, value, gx, gy, pkg="0402", rot=0):
        self._track(ref, gx, gy, rot)
        return self.sch.components.add(lib_id="0_Project_Defaults:R", reference=ref,
            value=value, position=self.gp(gx, gy), rotation=rot, footprint=_R_FP[pkg])

    def C(self, ref, value, gx, gy, pkg="0402", rot=0):
        self._track(ref, gx, gy, rot)
        return self.sch.components.add(lib_id="0_Project_Defaults:C", reference=ref,
            value=value, position=self.gp(gx, gy), rotation=rot, footprint=_C_FP[pkg])

    def L(self, ref, value, gx, gy, footprint, rot=0):
        self._track(ref, gx, gy, rot)
        return self.sch.components.add(lib_id="0_Project_Defaults:L", reference=ref,
            value=value, position=self.gp(gx, gy), rotation=rot, footprint=footprint)

    def D(self, ref, value, gx, gy, footprint, schottky=False, rot=0):
        lib = "0_Project_Defaults:D_Schottky" if schottky else "0_Project_Defaults:D"
        self._track(ref, gx, gy, rot)
        return self.sch.components.add(lib_id=lib, reference=ref, value=value,
            position=self.gp(gx, gy), rotation=rot, footprint=footprint)

    def pot(self, ref, value, gx, gy, footprint, rot=0):
        # rotation 0 = pin 3 top, pin 1 bottom, pin 2 wiper right
        self._track(ref, gx, gy, rot)
        return self.sch.components.add(lib_id="0_Project_Defaults:R_Potentiometer",
            reference=ref, value=value, position=self.gp(gx, gy), rotation=rot,
            footprint=footprint)

    def ic(self, lib_id, ref, value, gx, gy, footprint, unit=1, rot=0):
        """Place one unit of an IC. Multi-unit symbols need EACH unit placed
        with its own call, same ref, different unit."""
        self._track(ref, gx, gy, rot)
        return self.sch.components.add(lib_id=lib_id, reference=ref, value=value,
            position=self.gp(gx, gy), rotation=rot, footprint=footprint, unit=unit)

    # -- pin geometry --------------------------------------------------------
    def pin(self, ref, num):
        """Pin position (mm) for a UNIT-1 single-unit symbol. For unit>1 pins the
        API mislocates them — use manual_stub() with hand-computed offsets.

        ksa 0.5.x gotcha (found via the netlist oracle, not documented anywhere):
        get_component_pin_position() applies symbol rotation with the WRONG SIGN,
        so rot-90/270 instances report each pin mirrored through the anchor
        (rot-0/180 are unaffected — R(θ) and R(-θ) coincide there). Correct by
        point-reflecting the returned position through the recorded anchor.
        """
        p = self.sch.get_component_pin_position(ref, num)
        placed = self._placed.get(ref)
        if p is not None and placed is not None and placed[2] % 180 == 90:
            ax, ay, _rot = placed
            return _Point(2 * ax - p.x, 2 * ay - p.y)
        return p

    # -- wiring: straight stub + net label ------------------------------------
    def _label(self, x, y, net, direction):
        rot, jh, jv = _LABEL[direction]
        self.sch.labels.add(net, (x, y), rotation=rot, size=LABEL_SIZE,
                            justify_h=jh, justify_v=jv)

    def stub(self, ref, num, net, direction, units=STUB):
        """Straight stub from pin `num` of `ref`, `units` grid long in `direction`,
        ending in a net label justified per the matrix. No L-bends, ever."""
        p = self.pin(ref, num)
        end = self._stub_end((p.x, p.y), direction, units)
        self.sch.add_wire(start=(p.x, p.y), end=end)
        self._label(end[0], end[1], net, direction)
        return end

    def manual_stub(self, x, y, net, direction, units=STUB):
        """Same as stub() but from an explicit (mm) coordinate — for unit>1 pins
        or any pin the API can't locate."""
        end = self._stub_end((x, y), direction, units)
        self.sch.add_wire(start=(x, y), end=end)
        self._label(end[0], end[1], net, direction)
        return end

    def stub_gnd(self, ref, num, direction="down", units=STUB):
        """Straight stub to a GND power symbol. GND is NEVER rotated: triangle
        hangs below, pin at the wire end."""
        p = self.pin(ref, num)
        return self._power_at((p.x, p.y), "power:GND", direction, units)

    def manual_gnd(self, x, y, direction="down", units=STUB):
        return self._power_at((x, y), "power:GND", direction, units)

    def stub_power(self, ref, num, symbol, direction="up", units=STUB):
        """Straight stub to a power symbol (e.g. 'power:+3V3'). Power symbols are
        never rotated: body above (or triangle below for GND), pin at the end."""
        p = self.pin(ref, num)
        return self._power_at((p.x, p.y), symbol, direction, units)

    def manual_power(self, x, y, symbol, direction="up", units=STUB):
        return self._power_at((x, y), symbol, direction, units)

    def _stub_end(self, p, direction, units):
        dx, dy = _VEC[direction]
        return (p[0] + dx * units * G, p[1] + dy * units * G)

    def _power_at(self, p, symbol, direction, units):
        end = self._stub_end(p, direction, units)
        self.sch.add_wire(start=p, end=end)
        self.sch.components.add(lib_id=symbol, reference=self._next_pwr(),
                                value=symbol.split(":")[-1], position=end)  # rot 0, always
        return end

    # -- PWR_FLAG --------------------------------------------------------------
    def pwr_flag(self, net, gx, gy, direction="up"):
        """Declare `net` as driven (PWR_FLAG) for a rail with no on-sheet source —
        GND and any input power rail on a leaf sheet. Without this, standalone ERC
        reports power_pin_not_driven."""
        pos = self.gp(gx, gy)
        self.sch.components.add(lib_id="power:PWR_FLAG", reference=self._next_pwr(),
                                value="PWR_FLAG", position=pos)
        dx, dy = _VEC[direction]
        end = (pos[0] + dx * STUB * G, pos[1] + dy * STUB * G)
        self.sch.add_wire(start=pos, end=end)
        self._label(end[0], end[1], net, direction)
        return end

    # -- no-connect, junctions -------------------------------------------------
    def nc(self, ref, num):
        p = self.pin(ref, num)
        self.sch.no_connects.add(position=(p.x, p.y))

    def manual_nc(self, x, y):
        self.sch.no_connects.add(position=(x, y))

    def junction(self, gx, gy):
        self.sch.junctions.add(position=self.gp(gx, gy))

    def wire(self, g_start, g_end):
        """Raw wire between two grid-unit points (for bus runs between stubs)."""
        self.sch.add_wire(start=self.gp(*g_start), end=self.gp(*g_end))

    # -- block rectangles + titles ----------------------------------------------
    def block(self, title, gx0, gy0, gx1, gy1):
        """Thin no-fill rectangle around a sub-circuit + an all-caps title whose
        baseline sits on the rectangle's top-left corner (justify left bottom).
        The justify is applied in a post-save patch because texts.add can't set it."""
        self.sch.add_rectangle(start=self.gp(gx0, gy0), end=self.gp(gx1, gy1),
                               stroke_width=0.127, fill_type="none")
        tx, ty = self.gp(gx0, gy0)
        self.sch.add_text(text=title, position=(tx, ty), size=BLOCK_SIZE)
        self._titles.append((round(tx, 4), round(ty, 4)))

    # -- hierarchical pins -------------------------------------------------------
    def hier(self, name, shape, gx, gy):
        """Hierarchical label (sheet I/O) + a co-located local label so the sheet's
        internal wiring attaches to the hier net."""
        pos = self.gp(gx, gy)
        self.sch.add_hierarchical_label(text=name, position=pos, shape=shape, rotation=0)
        self.sch.labels.add(name, pos, rotation=0, size=HIER_SIZE,
                            justify_h="left", justify_v="bottom")

    # -- schematic notes block ----------------------------------------------------
    def notes(self, text, gx, gy, w_units, h_units):
        self.sch.add_text_box(text=text, position=self.gp(gx, gy),
                              size=self.gp(w_units, h_units), font_size=TEXT_SIZE,
                              justify_horizontal="left", justify_vertical="top",
                              fill_type="none")

    # -- save with all post-patches -------------------------------------------------
    def save(self, out_path, restyle=True):
        """restyle=False for geometry-preserving recompiles: field text styling
        is replayed from captured properties instead of the standard matrix."""
        out_path = str(out_path)
        self.sch.save(out_path)
        t = pathlib.Path(out_path).read_text(encoding="utf-8")
        t = patch_version(t)                    # KiCad-10 format markers
        t = patch_paper(t, self._paper)         # ANSI paper code
        t = self._patch_text_justify(t)         # block titles: bold, left/bottom
        if restyle:
            t = _style_components(t)            # ref/value styling + autoplace off
        pathlib.Path(out_path).write_text(t, encoding="utf-8")
        self._check_page_bounds(t)
        return out_path

    def _check_page_bounds(self, t):
        """Warn if any placed coordinate falls outside the usable page.
        B = 432 x 279 mm; keep a 13 mm frame margin."""
        W, H = (431.8, 279.4) if self._paper == "B" else (420.0, 297.0)
        m = 12.7
        ls = re.search(r"\(lib_symbols", t)
        body = t[_balanced(t, ls.start())[1]:] if ls else t   # skip symbol DEFINITIONS
        xs = [float(x) for x, y in re.findall(r"\(at (-?[\d.]+) (-?[\d.]+)", body)]
        ys = [float(y) for x, y in re.findall(r"\(at (-?[\d.]+) (-?[\d.]+)", body)]
        xs += [float(x) for x, y in re.findall(r"\(xy (-?[\d.]+) (-?[\d.]+)\)", body)]
        ys += [float(y) for x, y in re.findall(r"\(xy (-?[\d.]+) (-?[\d.]+)\)", body)]
        if xs and (min(xs) < m or max(xs) > W - m or min(ys) < m or max(ys) > H - m):
            print(f"  WARNING: content bbox x[{min(xs):.0f},{max(xs):.0f}] "
                  f"y[{min(ys):.0f},{max(ys):.0f}] exceeds usable page {W:.0f}x{H:.0f} (margin {m})")

    @staticmethod
    def _patch_text_justify(t: str) -> str:
        # (text "...") = block heading: make the font bold and append (justify left
        # bottom). Tab-indented to match kicad-sch-api's formatter output.
        pat = re.compile(
            r'(\(text "[^"]*"\n'
            r'(?:\t+\([^\n]*\)\n)*?'        # exclude_from_sim, at, ... (single-line nodes)
            r'\t+\(effects\n'
            r'\t+\(font\n'
            r'\t+\(size [\d.]+ [\d.]+\)\n)'
            r'(\t+\))'                       # close font
        )
        return pat.sub(lambda m: m.group(1) + "\t\t\t\t(bold yes)\n" + m.group(2)
                       + "\n\t\t\t(justify left bottom)", t)


# ===========================================================================
# component Reference/Value text styling, applied on save
# ===========================================================================
def _balanced(text, start):
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[start:i + 1], i + 1
    return text[start:], len(text)


def _field_spec(lib_leaf, rot):
    """Return (ref, val) placement dicts {dx,dy,justify} (mm offsets from anchor)
    for a 2-terminal symbol, or None for a multi-pin IC (left as-authored)."""
    if lib_leaf in _VERTICAL_AT_0:
        vertical = (rot % 180) == 0
    elif lib_leaf in _HORIZONTAL_AT_0:
        vertical = (rot % 180) != 0
    else:
        return None                          # IC / connector / power — not 2-terminal
    if vertical:                             # text on the RIGHT, left-aligned, V-centered
        return ({"dx": _V_DX, "dy": -_V_DY, "just": "left"},
                {"dx": _V_DX, "dy": +_V_DY, "just": "left"})
    return ({"dx": 0.0, "dy": -_H_REF_DY, "just": ""},    # horizontal: centered, above
            {"dx": 0.0, "dy": -_H_DESC_DY, "just": ""})


def _hide_field(blk, name):
    """Add (hide yes) to a property (right after its (at ...)) if not already hidden."""
    m = re.search(r'\(property "' + name + r'" "[^"]*"', blk)
    if not m:
        return blk
    sub, end = _balanced(blk, m.start())
    if "(hide yes)" in sub:
        return blk
    new = re.sub(r"(\(at\s+-?[\d.]+\s+-?[\d.]+(?:\s+-?[\d.]+)?\)\n)",
                 r"\1\t\t\t(hide yes)\n", sub, count=1)
    return blk[:m.start()] + new + blk[end:]


def _set_prop(blk, name, ax, ay, spec, size, italic):
    """Rewrite property `name`'s at (absolute = anchor + spec offset) + size +
    italic + justify inside one symbol-instance block."""
    m = re.search(r'\(property "' + name + r'" "[^"]*"', blk)
    if not m:
        return blk
    sub, end = _balanced(blk, m.start())
    new = re.sub(r"\(at\s+-?[\d.]+\s+-?[\d.]+(?:\s+-?[\d.]+)?\)",
                 f"(at {ax + spec['dx']:.4f} {ay + spec['dy']:.4f} 0)", sub, count=1)
    new = re.sub(r"\(size\s+-?[\d.]+\s+-?[\d.]+\)", f"(size {size:.4f} {size:.4f})", new, count=1)
    new = new.replace("(italic yes)", "")
    if italic:   # add (italic yes) right after the (size ...) inside the font block
        new = re.sub(r"(\(size\s+-?[\d.]+\s+-?[\d.]+\))", r"\1 (italic yes)", new, count=1)
    new = re.sub(r"\s*\(justify [^)]*\)", "", new)   # drop any existing justify
    if spec["just"]:                                  # insert before the (effects ...) close
        em = re.search(r"\(effects\b", new)
        esub, eend = _balanced(new, em.start())
        esub = esub[:-1].rstrip() + f" (justify {spec['just']}))"
        new = new[:em.start()] + esub + new[eend:]
    return blk[:m.start()] + new + blk[end:]


def _style_components(text):
    ls = re.search(r"\(lib_symbols", text)
    head_end = _balanced(text, ls.start())[1] if ls else 0
    head, rest = text[:head_end], text[head_end:]
    pieces, idx = [], 0
    for m in re.finditer(r"\(symbol(?=[\s(])", rest):
        if m.start() < idx:
            continue
        blk, end = _balanced(rest, m.start())
        lm = re.search(r'\(lib_id "([^"]+)"', blk)
        rm = re.search(r'\(property "Reference" "([^"]+)"', blk)
        if lm and rm and not rm.group(1).startswith("#"):
            leaf = lm.group(1).split(":")[-1]
            am = re.search(r"\(at (-?[\d.]+) (-?[\d.]+)(?:\s+(-?[\d.]+))?\)", blk)
            ax, ay, rot = float(am.group(1)), float(am.group(2)), float(am.group(3) or 0)
            # force manual placement (fields_autoplaced off, always)
            if "(fields_autoplaced" in blk:
                blk = re.sub(r"\(fields_autoplaced \w+\)", "(fields_autoplaced no)", blk, count=1)
            else:
                blk = re.sub(r'(\(lib_id "[^"]+"\)\n)', r"\1\t\t(fields_autoplaced no)\n", blk, count=1)
            blk = _hide_field(blk, "Datasheet")      # the datasheet-path field is clutter
            spec = _field_spec(leaf, rot)
            if spec:                       # 2-terminal: place ref/desc by orientation
                blk = _set_prop(blk, "Reference", ax, ay, spec[0], REF_SIZE, False)
                blk = _set_prop(blk, "Value", ax, ay, spec[1], DESC_SIZE, True)
            # multi-pin ICs keep their symbol-defined text positions
        pieces.append(rest[idx:m.start()])
        pieces.append(blk)
        idx = end
    pieces.append(rest[idx:])
    return head + "".join(pieces)

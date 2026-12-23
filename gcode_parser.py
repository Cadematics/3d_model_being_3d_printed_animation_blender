"""Drop-in G-code parser supporting M82/M83, G2/G3 arcs, and auto-centering."""

import math
import re

TOKEN_RE = re.compile(r"([A-Za-z])([+-]?\d*\.?\d+)")


def _parse_tokens(line: str):
    """Strip comments and return (command, dict_of_params)."""
    clean = line.split(";", 1)[0].strip()
    if not clean:
        return None, {}
    tokens = TOKEN_RE.findall(clean)
    if not tokens:
        return None, {}
    cmd = f"{tokens[0][0].upper()}{int(float(tokens[0][1]))}"
    params = {k.upper(): float(v) for k, v in tokens[1:]}
    return cmd, params


def _subdivide_arc(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    i_off: float,
    j_off: float,
    clockwise: bool,
    e_delta: float,
    max_seg_len: float = 0.5,
):
    """Subdivide a G2 (CW) or G3 (CCW) XY arc into linear points."""
    cx = x0 + i_off
    cy = y0 + j_off
    r = math.hypot(x0 - cx, y0 - cy)
    if r < 1e-6:
        return [(x1, y1, z1, e_delta)]

    start_ang = math.atan2(y0 - cy, x0 - cx)
    end_ang = math.atan2(y1 - cy, x1 - cx)

    sweep = end_ang - start_ang
    if clockwise:
        if sweep >= 0.0:
            sweep -= 2.0 * math.pi
    else:
        if sweep <= 0.0:
            sweep += 2.0 * math.pi

    arc_len = abs(sweep) * r
    steps = max(2, int(math.ceil(arc_len / max_seg_len)))
    pts = []
    for s in range(1, steps + 1):
        t = s / steps
        ang = start_ang + sweep * t
        px = cx + r * math.cos(ang)
        py = cy + r * math.sin(ang)
        pz = z0 + (z1 - z0) * t
        pts.append((px, py, pz, e_delta / steps))
    return pts


def parse_gcode_file(filepath: str, auto_center: bool = True, skip_purge_below_x: float = 10.0):
    """Parse a .gcode file into a list of dicts:
    [{'x': mm, 'y': mm, 'z': mm, 'e': cum_mm, 'extrude': bool}, ...]
    """
    raw_moves = []
    abs_xyz = True
    abs_e = True  # Default; updated immediately by M82/M83

    x = y = z = 0.0
    e_abs = 0.0
    cum_e = 0.0

    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            cmd, p = _parse_tokens(line)
            if not cmd:
                continue

            if cmd == "G90":
                abs_xyz = True
                continue
            elif cmd == "G91":
                abs_xyz = False
                continue
            elif cmd == "M82":
                abs_e = True
                continue
            elif cmd == "M83":
                abs_e = False
                continue
            elif cmd == "G92":
                if "X" in p:
                    x = p["X"]
                if "Y" in p:
                    y = p["Y"]
                if "Z" in p:
                    z = p["Z"]
                if "E" in p:
                    e_abs = p["E"]
                continue

            if cmd not in ("G0", "G1", "G2", "G3"):
                continue

            # Target XYZ
            nx = (p["X"] if abs_xyz else x + p["X"]) if "X" in p else x
            ny = (p["Y"] if abs_xyz else y + p["Y"]) if "Y" in p else y
            nz = (p["Z"] if abs_xyz else z + p["Z"]) if "Z" in p else z

            # Extrusion delta
            de = 0.0
            if "E" in p:
                if abs_e:
                    de = p["E"] - e_abs
                    e_abs = p["E"]
                else:
                    de = p["E"]
                    e_abs += p["E"]

            is_extrude = de > 1e-6
            moved_xy = math.hypot(nx - x, ny - y) > 1e-5
            moved_z = abs(nz - z) > 1e-5

            if cmd in ("G2", "G3") and ("I" in p or "J" in p):
                segs = _subdivide_arc(
                    x, y, z, nx, ny, nz,
                    p.get("I", 0.0), p.get("J", 0.0),
                    clockwise=(cmd == "G2"),
                    e_delta=de,
                )
                for sx, sy, sz, sde in segs:
                    if sde > 1e-6:
                        cum_e += sde
                    raw_moves.append({
                        "x": sx, "y": sy, "z": sz,
                        "e": cum_e, "extrude": sde > 1e-6,
                    })
            elif moved_xy or moved_z:
                if is_extrude:
                    cum_e += de
                raw_moves.append({
                    "x": nx, "y": ny, "z": nz,
                    "e": cum_e, "extrude": is_extrude,
                })

            x, y, z = nx, ny, nz

    # Filter startup purge moves (e.g. X <= 10 mm lines near front-left edge on
    # corner-origin beds) and auto-center around (0, 0) for Blender's centered PEI bed.
    extruding = [m for m in raw_moves if m["extrude"]]
    if auto_center and extruding:
        raw_min_x = min(m["x"] for m in extruding)
        if raw_min_x >= 0.0:
            main_pts = [m for m in extruding if m["x"] > skip_purge_below_x] or extruding
        else:
            main_pts = extruding
        min_x = min(m["x"] for m in main_pts)
        max_x = max(m["x"] for m in main_pts)
        min_y = min(m["y"] for m in main_pts)
        max_y = max(m["y"] for m in main_pts)
        cx = 0.5 * (min_x + max_x)
        cy = 0.5 * (min_y + max_y)

        # Keep only moves starting from the first real part move
        if main_pts is not extruding:
            first_idx = raw_moves.index(main_pts[0])
            raw_moves = raw_moves[first_idx:]
            base_e = raw_moves[0]["e"]
            for m in raw_moves:
                m["e"] -= base_e

        for m in raw_moves:
            m["x"] -= cx
            m["y"] -= cy

        print(f"  [gcode_parser] Auto-centered by ({cx:.2f}, {cy:.2f}) mm | Kept {len(raw_moves)} moves")

    return raw_moves


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "test.gcode"
    moves = parse_gcode_file(path)
    ext = [m for m in moves if m["extrude"]]
    print(f"Total moves: {len(moves)} | Extruding: {len(ext)}")
    if ext:
        print(
            f"X: [{min(m['x'] for m in ext):.2f}, {max(m['x'] for m in ext):.2f}] mm | "
            f"Y: [{min(m['y'] for m in ext):.2f}, {max(m['y'] for m in ext):.2f}] mm | "
            f"Z: [{min(m['z'] for m in ext):.2f}, {max(m['z'] for m in ext):.2f}] mm | "
            f"Cum E: {ext[-1]['e']:.2f} mm"
        )

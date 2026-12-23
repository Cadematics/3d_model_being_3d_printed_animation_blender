#!/usr/bin/env python3
"""
gcode_animate.py
Complete Blender scene builder, CoreXY kinematic rigger, G-code parser/animator,
variable-nozzle Geometry Nodes generator, and Eevee studio setup for the
FreeCAD-exported CoreXY 3D printer.

Phases handled:
  1. Import & Rig Hierarchy:
     - Metric units (meters, scale 1.0)
     - Reads ./blender_export/export_manifest.json and imports all 9 .glb files
       preserving exact world origins
     - Sets up CoreXY kinematic parenting:
         Toolhead_X    -> child of Y_Gantry
         Extruder_Gear -> child of Toolhead_X
         Nozzle_Tip    -> distinct child of Toolhead_X (for easy nozzle swaps)
         Frame_Static, Bed_Z, Leadscrew_Left, Leadscrew_Right, Filament_Spool at root
  2. G-Code Parser & Synchronized Animation:
     - Parses G0/G1 (X, Y, Z, E) from a given .gcode path, or generates a built-in
       sculptural fluted spiral vase G-code file if none is provided
     - Maps G-code mm to Blender meters centered on PEI bed (0.0, 0.0, 0.2750)
     - Keyframes Y_Gantry, Toolhead_X, Bed_Z, Leadscrew_Left/Right (8 mm lead),
       Extruder_Gear, Filament_Spool, and Printed_Mesh Trim_End with LINEAR
       arc-length synchronization so the growing filament stays locked to Nozzle_Tip
  3. Artistic / Variable Nozzle Geometry Nodes:
     - Exposed real-time inputs on Printed_Mesh:
         Trim_End (0.0 .. 1.0)
         Nozzle_Diameter (default 0.0004 m, up to 0.005 m)
         Layer_Aspect_Ratio (default 0.5, up to 1.0)
     - Curve -> Trim Curve -> Set Curve Normal (Z_UP) -> Curve to Mesh (parametric oval)
  4. Studio Camera, Soft Key/Rim Lighting, & Eevee Configuration.

Usage inside Blender Text Editor / Scripting tab:
    Run script directly, or call:
        import gcode_animate
        gcode_animate.run_pipeline(gcode_path="/path/to/model.gcode")

Usage from CLI:
    blender --background --python gcode_animate.py -- [optional_file.gcode]
"""

import os
import sys
import json
import math
import bpy
from mathutils import Vector
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gcode_parser import parse_gcode_file
# ==============================================================================
# Paths & Constants
# ==============================================================================
if "__file__" in globals() and os.path.exists(__file__):
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
else:
    BASE_DIR = os.path.dirname(bpy.data.filepath) if bpy.data.filepath else os.getcwd()

EXPORT_DIR = os.path.join(BASE_DIR, "blender_export")
MANIFEST_PATH = os.path.join(EXPORT_DIR, "export_manifest.json")
DEFAULT_GCODE_PATH = os.path.join(BASE_DIR, "test_spiral_vase.gcode")
BLEND_OUTPUT_PATH = os.path.join(BASE_DIR, "CoreXY_3D_Printer.blend")



MM_TO_M = 0.001
PEI_TOP_Z_M = 0.2750          # Verified PEI top surface world Z in meters
LEADSCREW_LEAD_MM = 8.0       # T8x8 leadscrew: 2*pi rad per 8 mm Z travel
EXTRUDER_GEAR_PITCH_DIA = 11.0  # mm effective hobbed gear pitch diameter
SPOOL_MEAN_DIA_MM = 170.0     # mm mean wound filament coil diameter on 1 kg spool
ANIM_START_FRAME = 1
ANIM_END_FRAME = 250
ANIM_FPS = 30


# ==============================================================================
# Phase 1: Scene Reset, GLB Import & CoreXY Kinematic Rig Hierarchy
# ==============================================================================
def clear_scene_and_set_units():
    """Clear default scene cleanly and configure Metric units (meters, scale 1.0)."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 1.0
    scene.unit_settings.length_unit = 'METERS'
    scene.render.fps = ANIM_FPS
    scene.frame_start = ANIM_START_FRAME
    scene.frame_end = ANIM_END_FRAME
    scene.frame_set(ANIM_START_FRAME)


def import_glb_container(glb_path, expected_name):
    """Import a single .glb file and return its root object."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=glb_path)
    after = set(bpy.data.objects)
    new_objs = list(after - before)
    if not new_objs:
        raise RuntimeError(f"No objects imported from {glb_path}")

    # Find root object(s) (no parent among newly imported objects)
    roots = [o for o in new_objs if o.parent is None]
    root = None
    for r in roots:
        if r.name == expected_name or r.name.startswith(expected_name):
            root = r
            break
    if root is None:
        root = roots[0]

    # Ensure exact name and XYZ Euler rotation mode for clean keyframing
    root.name = expected_name
    for o in new_objs:
        o.rotation_mode = 'XYZ'
        # Convert FreeCAD sRGB diffuse colors baked into glTF Base Color -> true linear RGB
        if o.type == 'MESH' and o.data:
            for mat in o.data.materials:
                if mat and mat.use_nodes and not mat.get("_srgb_fixed", False):
                    bsdf = mat.node_tree.nodes.get("Principled BSDF")
                    if bsdf:
                        c = bsdf.inputs["Base Color"].default_value
                        bsdf.inputs["Base Color"].default_value = (
                            pow(max(0.0, c[0]), 2.2),
                            pow(max(0.0, c[1]), 2.2),
                            pow(max(0.0, c[2]), 2.2),
                            c[3],
                        )
                    mat["_srgb_fixed"] = True
    return root, new_objs


def remove_hierarchy(obj):
    """Delete an object and all its descendants cleanly."""
    for ch in list(obj.children):
        remove_hierarchy(ch)
    bpy.data.objects.remove(obj, do_unlink=True)


def parent_keep_world(child, parent):
    """Parent child under parent while preserving exact world-space transform."""
    world_mat = child.matrix_world.copy()
    child.parent = parent
    child.matrix_parent_inverse = parent.matrix_world.inverted()
    child.matrix_world = world_mat


def import_and_rig_printer(manifest_path=MANIFEST_PATH):
    """Read export_manifest.json, import all 9 .glb files, and configure rig hierarchy."""
    if not os.path.exists(manifest_path):
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    # Create clean collections for organization
    scene_coll = bpy.context.scene.collection
    col_printer = bpy.data.collections.new("CoreXY_Printer")
    scene_coll.children.link(col_printer)

    imported = {}
    for entry in manifest["files"]:
        name = entry["container"]
        glb_path = os.path.join(os.path.dirname(manifest_path), entry["file"])
        root, new_objs = import_glb_container(glb_path, name)

        # Avoid duplicate Nozzle_Tip geometry when importing both Toolhead_X.glb and standalone Nozzle_Tip.glb
        if name == "Toolhead_X":
            for o in list(new_objs):
                if o is not root and o.name.startswith("Nozzle_Tip"):
                    remove_hierarchy(o)
                    new_objs.remove(o)

        # Move imported objects into CoreXY_Printer collection
        for o in new_objs:
            if o.name in bpy.data.objects:
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                col_printer.objects.link(o)

        imported[name] = root

    # Ensure view layer matrices are up to date before parenting
    bpy.context.view_layer.update()

    # Phase 1.3: Kinematic Parenting Hierarchy
    # - Toolhead_X    -> child of Y_Gantry
    # - Extruder_Gear -> child of Toolhead_X
    # - Nozzle_Tip    -> distinct child of Toolhead_X
    # - Frame_Static, Bed_Z, Leadscrew_Left, Leadscrew_Right, Filament_Spool stay at root
    y_gantry = imported["Y_Gantry"]
    toolhead_x = imported["Toolhead_X"]
    extruder_gear = imported["Extruder_Gear"]
    nozzle_tip = imported["Nozzle_Tip"]

    parent_keep_world(toolhead_x, y_gantry)
    parent_keep_world(extruder_gear, toolhead_x)
    parent_keep_world(nozzle_tip, toolhead_x)

    bpy.context.view_layer.update()
    return manifest, imported


# ==============================================================================
# Phase 2: Default G-Code Generator & G0/G1 Parser
# ==============================================================================
def generate_test_spiral_vase_gcode(
    out_path=DEFAULT_GCODE_PATH,
    num_layers=60,
    layer_height_mm=0.25,
    base_radius_mm=24.0,
    points_per_layer=24,
    nozzle_dia_mm=0.4,
    filament_dia_mm=1.75,
):
    """
    Generate a clean sculptural fluted spiral vase .gcode file centered around
    G-code (X=0, Y=0) (or standard 250x250 bed center — we output centered X,Y
    with a header comment so the parser detects bed-centered coordinates).
    """
    filament_area = math.pi * (filament_dia_mm / 2.0) ** 2
    bead_area = nozzle_dia_mm * layer_height_mm * 0.85

    lines = [
        "; Generated Sculptural Fluted Spiral Vase Test G-Code",
        "; COORDINATE_CENTER: 0.0, 0.0",
        "G21 ; millimeters",
        "G90 ; absolute positioning",
        "M82 ; absolute extrusion",
        "G92 E0",
    ]

    total_steps = num_layers * points_per_layer
    cum_e = 0.0
    prev = None

    for step in range(total_steps + 1):
        t = step / float(total_steps)          # 0.0 .. 1.0
        layer_f = step / float(points_per_layer)
        theta = 2.0 * math.pi * layer_f

        # Organic sculptural vase profile (gentle hourglass + 8 twisted flutes)
        z = layer_height_mm * 0.5 + layer_f * layer_height_mm
        profile_r = base_radius_mm * (1.0 + 0.18 * math.sin(math.pi * t * 1.4) - 0.08 * math.cos(2.0 * math.pi * t))
        flute = 2.2 * math.sin(8.0 * theta + 1.8 * math.pi * t) * math.sin(math.pi * t)
        r = profile_r + flute

        x = r * math.cos(theta)
        y = r * math.sin(theta)

        if prev is None:
            lines.append(f"G0 X{x:.4f} Y{y:.4f} Z{z:.4f} F6000")
        else:
            dist = math.sqrt((x - prev[0]) ** 2 + (y - prev[1]) ** 2 + (z - prev[2]) ** 2)
            cum_e += (dist * bead_area) / filament_area
            lines.append(f"G1 X{x:.4f} Y{y:.4f} Z{z:.4f} E{cum_e:.5f} F2400")
        prev = (x, y, z)

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return out_path


def parse_gcode(gcode_path, center_offset_xy_mm=None):
    """
    Parse G0/G1 moves (X, Y, Z, E), supporting G90/G91, M82/M83, and G92 resets.
    Automatically detects whether G-code is bed-centered (around 0,0) or
    corner-origin (e.g. PrusaSlicer/OrcaSlicer 0..250 -> centers around 125,125)
    unless center_offset_xy_mm is explicitly provided.

    Returns a list of move dicts:
        {"x": mm, "y": mm, "z": mm, "e_cum": mm, "extruding": bool, "arc_len": mm}
    """
    abs_xyz = True
    abs_e = True
    cur_x = cur_y = cur_z = 0.0
    cur_e = 0.0
    e_origin_offset = 0.0
    explicit_center = center_offset_xy_mm

    raw_moves = []
    with open(gcode_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(";"):
                if "COORDINATE_CENTER:" in line and explicit_center is None:
                    vals = line.split("COORDINATE_CENTER:")[1].strip().split(",")
                    if len(vals) >= 2:
                        explicit_center = (float(vals[0]), float(vals[1]))
                continue

            code_part = line.split(";", 1)[0].strip()
            if not code_part:
                continue
            tokens = code_part.split()
            cmd = tokens[0].upper()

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
                for tok in tokens[1:]:
                    if tok.upper().startswith("E"):
                        new_e = float(tok[1:])
                        e_origin_offset += (cur_e - new_e)
                        cur_e = new_e
                continue
            elif cmd not in ("G0", "G1"):
                continue

            nx, ny, nz = cur_x, cur_y, cur_z
            ne = cur_e
            has_e = False
            has_move = False

            for tok in tokens[1:]:
                axis = tok[0].upper()
                try:
                    val = float(tok[1:])
                except ValueError:
                    continue
                if axis == "X":
                    nx = val if abs_xyz else cur_x + val
                    has_move = True
                elif axis == "Y":
                    ny = val if abs_xyz else cur_y + val
                    has_move = True
                elif axis == "Z":
                    nz = val if abs_xyz else cur_z + val
                    has_move = True
                elif axis == "E":
                    ne = val if abs_e else cur_e + val
                    has_e = True

            delta_e = (ne - cur_e) if has_e else 0.0
            extruding = (cmd == "G1" and delta_e > 1e-7 and has_move)
            if has_move or extruding:
                cur_x, cur_y, cur_z, cur_e = nx, ny, nz, ne
                raw_moves.append({
                    "x": cur_x,
                    "y": cur_y,
                    "z": cur_z,
                    "e_cum": cur_e + e_origin_offset,
                    "extruding": extruding,
                })

    if not raw_moves:
        raise ValueError(f"No G0/G1 moves parsed from {gcode_path}")

    # Determine centering offset (auto-center positive-quadrant slicer G-code onto PEI center (0, 0))
    ext_moves = [m for m in raw_moves if m["extruding"]] or raw_moves
    xs = [m["x"] for m in ext_moves]
    ys = [m["y"] for m in ext_moves]
    if explicit_center is not None:
        cx, cy = explicit_center
    elif min(xs) >= 0.0 and min(ys) >= 0.0 and max(xs) > 50.0:
        cx = 0.5 * (min(xs) + max(xs))
        cy = 0.5 * (min(ys) + max(ys))
    else:
        cx, cy = 0.0, 0.0

    # Apply centering offset and compute exact cumulative extruded 3D arc length
    cum_arc = 0.0
    prev_m = None
    for m in raw_moves:
        m["x"] -= cx
        m["y"] -= cy
        if prev_m is not None and m["extruding"]:
            dx = m["x"] - prev_m["x"]
            dy = m["y"] - prev_m["y"]
            dz = m["z"] - prev_m["z"]
            cum_arc += math.sqrt(dx * dx + dy * dy + dz * dz)
        m["arc_len"] = cum_arc
        prev_m = m

    return raw_moves


def build_printed_curve(moves, bed_z_obj):
    """
    Build the Printed_Mesh CURVE object from all extruding moves, parented to Bed_Z
    so the printed part moves downward cleanly with the heated build plate.
    """
    curve_data = bpy.data.curves.new(name="Printed_Path_Curve", type='CURVE')
    curve_data.dimensions = '3D'
    curve_data.resolution_u = 2

    # Group contiguous extruding segments into polyline splines
    splines_pts = []
    current_pts = []
    for idx, m in enumerate(moves):
        if m["extruding"]:
            if not current_pts:
                # Start spline at the preceding move point (where extrusion began)
                prev = moves[idx - 1] if idx > 0 else m
                current_pts.append((prev["x"] * MM_TO_M, prev["y"] * MM_TO_M, prev["z"] * MM_TO_M))
            current_pts.append((m["x"] * MM_TO_M, m["y"] * MM_TO_M, m["z"] * MM_TO_M))
        else:
            if len(current_pts) >= 2:
                splines_pts.append(current_pts)
            current_pts = []
    if len(current_pts) >= 2:
        splines_pts.append(current_pts)

    for pts in splines_pts:
        sp = curve_data.splines.new('POLY')
        sp.points.add(len(pts) - 1)
        for i, (px, py, pz) in enumerate(pts):
            sp.points[i].co = (px, py, pz, 1.0)

    curve_obj = bpy.data.objects.new("Printed_Mesh", curve_data)
    # Link to same collection as Bed_Z
    target_coll = bed_z_obj.users_collection[0] if bed_z_obj.users_collection else bpy.context.scene.collection
    target_coll.objects.link(curve_obj)

    # Parent to Bed_Z at local (0, 0, 0) = top surface of PEI build plate!
    curve_obj.parent = bed_z_obj
    curve_obj.matrix_parent_inverse.identity()
    curve_obj.location = (0.0, 0.0, 0.0)
    curve_obj.rotation_euler = (0.0, 0.0, 0.0)
    curve_obj.scale = (1.0, 1.0, 1.0)
    return curve_obj


# ==============================================================================
# Phase 3: Artistic / Variable Nozzle Geometry Nodes
# ==============================================================================
def create_filament_material():
    """Vibrant glossy orange/coral PLA filament shader matching Filament_Spool."""
    mat = bpy.data.materials.get("Printed_Filament_PLA")
    if mat is None:
        mat = bpy.data.materials.new("Printed_Filament_PLA")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    # Vibrant glossy Voron-orange PLA filament shader (linear RGB)
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.86, 0.14, 0.012, 1.0)
        bsdf.inputs["Metallic"].default_value = 0.02
        bsdf.inputs["Roughness"].default_value = 0.26
        if "Coat Weight" in bsdf.inputs:
            bsdf.inputs["Coat Weight"].default_value = 0.35
            bsdf.inputs["Coat Roughness"].default_value = 0.18
    return mat


def attach_variable_nozzle_geonodes(curve_obj):
    """
    Attach a Geometry Nodes modifier to Printed_Mesh with exposed real-time inputs:
      - Trim_End (0.0 .. 1.0)
      - Nozzle_Diameter (default 0.0004 m, slider up to 0.005 m)
      - Layer_Aspect_Ratio (default 0.5, up to 1.0)
    Uses Curve to Mesh with a parametric Curve Circle scaled by Nozzle_Diameter
    and Layer_Aspect_Ratio, with Z_UP curve normals so bead width stays horizontal
    and flattened bead height stays vertical.
    """
    ng = bpy.data.node_groups.new("Variable_Nozzle_Bead_GN", 'GeometryNodeTree')

    # Blender 4.0+ Group Interface Sockets
    ng.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')

    s_trim = ng.interface.new_socket("Trim_End", in_out='INPUT', socket_type='NodeSocketFloat')
    s_trim.default_value = 1.0
    s_trim.min_value = 0.0
    s_trim.max_value = 1.0
    s_trim.subtype = 'FACTOR'

    s_noz = ng.interface.new_socket("Nozzle_Diameter", in_out='INPUT', socket_type='NodeSocketFloat')
    s_noz.default_value = 0.0004
    s_noz.min_value = 0.0001
    s_noz.max_value = 0.005
    s_noz.subtype = 'DISTANCE'

    s_asp = ng.interface.new_socket("Layer_Aspect_Ratio", in_out='INPUT', socket_type='NodeSocketFloat')
    s_asp.default_value = 0.5
    s_asp.min_value = 0.1
    s_asp.max_value = 1.0

    nodes = ng.nodes
    links = ng.links

    n_in = nodes.new("NodeGroupInput")
    n_in.location = (-750, 0)

    n_out = nodes.new("NodeGroupOutput")
    n_out.location = (750, 0)

    # 1. Trim Curve (Factor 0.0 -> Trim_End)
    n_trim = nodes.new("GeometryNodeTrimCurve")
    n_trim.mode = 'FACTOR'
    n_trim.location = (-450, 140)
    n_trim.inputs["Start"].default_value = 0.0

    # 2. Set Curve Normal = Z_UP so profile X aligns with World +Z (vertical height)
    #    and profile Y aligns with horizontal bead width!
    n_norm = nodes.new("GeometryNodeSetCurveNormal")
    n_norm.mode = 'Z_UP'
    n_norm.location = (-220, 140)

    # 3. Parametric Profile Circle (Radius = 0.5 -> Diameter = 1.0 m before scaling)
    n_circ = nodes.new("GeometryNodeCurvePrimitiveCircle")
    n_circ.mode = 'RADIUS'
    n_circ.inputs["Resolution"].default_value = 12
    n_circ.inputs["Radius"].default_value = 0.5
    n_circ.location = (-450, -180)

    # Compute vertical bead height = Nozzle_Diameter * Layer_Aspect_Ratio
    n_mul = nodes.new("ShaderNodeMath")
    n_mul.operation = 'MULTIPLY'
    n_mul.location = (-450, -360)

    # Combine Scale vector for Profile Circle:
    # With Z_UP curve normal in Blender 4.0 Curve to Mesh:
    #   Profile X -> Horizontal bead width  => scaled by Nozzle_Diameter
    #   Profile Y -> Vertical bead height   => scaled by Nozzle_Diameter * Layer_Aspect_Ratio
    n_comb = nodes.new("ShaderNodeCombineXYZ")
    n_comb.inputs["Z"].default_value = 1.0
    n_comb.location = (-220, -320)

    n_xform = nodes.new("GeometryNodeTransform")
    n_xform.location = (0, -180)

    # 4. Curve to Mesh (with Fill Caps)
    n_c2m = nodes.new("GeometryNodeCurveToMesh")
    n_c2m.inputs["Fill Caps"].default_value = True
    n_c2m.location = (220, 40)

    # 5. Shade Smooth + Filament Material
    n_smooth = nodes.new("GeometryNodeSetShadeSmooth")
    n_smooth.inputs["Shade Smooth"].default_value = True
    n_smooth.location = (400, 40)

    n_mat = nodes.new("GeometryNodeSetMaterial")
    n_mat.inputs["Material"].default_value = create_filament_material()
    n_mat.location = (570, 40)

    # Wire up node graph
    links.new(n_in.outputs["Geometry"], n_trim.inputs["Curve"])
    links.new(n_in.outputs["Trim_End"], n_trim.inputs["End"])
    links.new(n_trim.outputs["Curve"], n_norm.inputs["Curve"])
    links.new(n_norm.outputs["Curve"], n_c2m.inputs["Curve"])

    links.new(n_in.outputs["Nozzle_Diameter"], n_mul.inputs[0])
    links.new(n_in.outputs["Layer_Aspect_Ratio"], n_mul.inputs[1])
    links.new(n_in.outputs["Nozzle_Diameter"], n_comb.inputs["X"])  # Horizontal bead width
    links.new(n_mul.outputs["Value"], n_comb.inputs["Y"])           # Vertical bead height

    links.new(n_circ.outputs["Curve"], n_xform.inputs["Geometry"])
    links.new(n_comb.outputs["Vector"], n_xform.inputs["Scale"])
    links.new(n_xform.outputs["Geometry"], n_c2m.inputs["Profile Curve"])

    links.new(n_c2m.outputs["Mesh"], n_smooth.inputs["Geometry"])
    links.new(n_smooth.outputs["Geometry"], n_mat.inputs["Geometry"])
    links.new(n_mat.outputs["Geometry"], n_out.inputs["Geometry"])

    # Attach modifier to Printed_Mesh and set explicit defaults
    mod = curve_obj.modifiers.new(name="Variable_Nozzle_Bead", type='NODES')
    mod.node_group = ng
    mod[s_trim.identifier] = 1.0
    mod[s_noz.identifier] = 0.0004
    mod[s_asp.identifier] = 0.5

    return mod, {
        "Trim_End": s_trim.identifier,
        "Nozzle_Diameter": s_noz.identifier,
        "Layer_Aspect_Ratio": s_asp.identifier,
    }


def set_all_fcurves_linear(obj):
    """Set every keyframe interpolation on obj to LINEAR for exact arc-length sync."""
    if obj.animation_data and obj.animation_data.action:
        for fc in obj.animation_data.action.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = 'LINEAR'


def animate_printer_from_moves(
    moves,
    imported,
    curve_obj,
    mod,
    socket_ids,
    start_frame=ANIM_START_FRAME,
    end_frame=ANIM_END_FRAME,
):
    """
    Keyframe Y_Gantry, Toolhead_X, Bed_Z, Leadscrew_Left/Right, Extruder_Gear,
    Filament_Spool, and Printed_Mesh Trim_End in exact linear arc-length sync!
    """
    y_gantry = imported["Y_Gantry"]
    toolhead_x = imported["Toolhead_X"]
    bed_z = imported["Bed_Z"]
    ls_left = imported["Leadscrew_Left"]
    ls_right = imported["Leadscrew_Right"]
    ext_gear = imported["Extruder_Gear"]
    spool = imported["Filament_Spool"]

    total_arc = moves[-1]["arc_len"]
    if total_arc <= 1e-9:
        raise ValueError("G-code has zero extruded path length.")

    # Pre-compute frame timing proportional to 3D move distance (constant print feedrate feel)
    cum_motion = [0.0]
    for i in range(1, len(moves)):
        dx = moves[i]["x"] - moves[i - 1]["x"]
        dy = moves[i]["y"] - moves[i - 1]["y"]
        dz = moves[i]["z"] - moves[i - 1]["z"]
        d = math.sqrt(dx * dx + dy * dy + dz * dz)
        # Travel moves run 3x faster than printing moves
        weight = d if moves[i]["extruding"] else (d / 3.0)
        cum_motion.append(cum_motion[-1] + max(weight, 1e-6))

    total_motion = cum_motion[-1]
    frame_span = float(end_frame - start_frame)
    trim_data_path = f'modifiers["{mod.name}"]["{socket_ids["Trim_End"]}"]'

    # Ensure clean XYZ Euler rotation mode on all animated parts
    for obj in (y_gantry, toolhead_x, bed_z, ls_left, ls_right, ext_gear, spool):
        obj.rotation_mode = 'XYZ'

    for i, m in enumerate(moves):
        frame = start_frame + (cum_motion[i] / total_motion) * frame_span

        x_m = m["x"] * MM_TO_M
        y_m = m["y"] * MM_TO_M
        z_mm = m["z"]
        z_m = z_mm * MM_TO_M
        e_mm = m["e_cum"]
        trim_factor = m["arc_len"] / total_arc

        # 1. CoreXY XY Kinematics
        y_gantry.location.y = y_m
        y_gantry.keyframe_insert(data_path="location", index=1, frame=frame)

        toolhead_x.location.x = x_m
        toolhead_x.keyframe_insert(data_path="location", index=0, frame=frame)

        # 2. Z-Axis Bed Drop (Bed_Z.location.z = 0.2750 - Z)
        bed_z.location.z = PEI_TOP_Z_M - z_m
        bed_z.keyframe_insert(data_path="location", index=2, frame=frame)

        # 3. Rotating T8x8 Leadscrews (8 mm lead = 2*pi rad per 8 mm Z travel)
        ls_rot = (z_mm / LEADSCREW_LEAD_MM) * 2.0 * math.pi
        ls_left.rotation_euler.z = ls_rot
        ls_left.keyframe_insert(data_path="rotation_euler", index=2, frame=frame)
        ls_right.rotation_euler.z = ls_rot
        ls_right.keyframe_insert(data_path="rotation_euler", index=2, frame=frame)

        # 4. Rotating Extruder Gear & Filament Spool proportional to cumulative E
        gear_rot = (e_mm / (math.pi * EXTRUDER_GEAR_PITCH_DIA)) * 2.0 * math.pi
        ext_gear.rotation_euler.y = gear_rot
        ext_gear.keyframe_insert(data_path="rotation_euler", index=1, frame=frame)

        spool_rot = -(e_mm / (math.pi * SPOOL_MEAN_DIA_MM)) * 2.0 * math.pi
        spool.rotation_euler.y = spool_rot
        spool.keyframe_insert(data_path="rotation_euler", index=1, frame=frame)

        # 5. Synchronized Trim_End on Printed_Mesh Geometry Nodes
        mod[socket_ids["Trim_End"]] = trim_factor
        curve_obj.keyframe_insert(data_path=trim_data_path, frame=frame)

    # Set LINEAR interpolation everywhere so sub-frame positions stay 100% locked
    for obj in (y_gantry, toolhead_x, bed_z, ls_left, ls_right, ext_gear, spool, curve_obj):
        set_all_fcurves_linear(obj)

    bpy.context.scene.frame_start = start_frame
    bpy.context.scene.frame_end = end_frame
    bpy.context.scene.frame_set(start_frame)


# ==============================================================================
# Phase 4: Studio Camera, Soft Key/Rim Lighting, Backdrop & Eevee Configuration
# ==============================================================================
def setup_studio_and_eevee(imported=None):
    """Configure clean studio lighting, multi-camera rig (studio, macro, nozzle-follow, bed-corner, bed-front), and Eevee."""
    scene = bpy.context.scene
    col_studio = bpy.data.collections.new("Studio_Setup")
    scene.collection.children.link(col_studio)

    # Eevee render engine (compatible with Blender 4.0/4.1 BLENDER_EEVEE & 4.2+ BLENDER_EEVEE_NEXT)
    try:
        scene.render.engine = 'BLENDER_EEVEE_NEXT'
    except TypeError:
        scene.render.engine = 'BLENDER_EEVEE'

    if hasattr(scene, "eevee"):
        eevee = scene.eevee
        if hasattr(eevee, "taa_render_samples"):
            eevee.taa_render_samples = 32
        if hasattr(eevee, "taa_samples"):
            eevee.taa_samples = 16
        if hasattr(eevee, "use_gtao"):
            eevee.use_gtao = True
        if hasattr(eevee, "use_ssr"):
            eevee.use_ssr = True
        if hasattr(eevee, "use_bloom"):
            eevee.use_bloom = False

    scene.render.resolution_x = 1280
    scene.render.resolution_y = 720
    scene.render.resolution_percentage = 100

    # Color management (AgX if available in Blender 4.0+, else Filmic)
    try:
        scene.view_settings.view_transform = 'AgX'
    except TypeError:
        scene.view_settings.view_transform = 'Filmic'
    scene.view_settings.exposure = 0.0

    # Clean dark studio world environment
    world = bpy.data.worlds.new("Studio_World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.030, 0.034, 0.042, 1.0)
        bg.inputs["Strength"].default_value = 0.75

    # Ground tabletop plane right at Z = -0.100 m (bottom of rubber feet!)
    bpy.ops.mesh.primitive_plane_add(size=3.0, location=(0.0, 0.0, -0.100))
    floor = bpy.context.active_object
    floor.name = "Studio_Tabletop"
    for c in list(floor.users_collection):
        c.objects.unlink(floor)
    col_studio.objects.link(floor)
    mat_floor = bpy.data.materials.new("Studio_Tabletop_Mat")
    mat_floor.use_nodes = True
    bsdf_f = mat_floor.node_tree.nodes.get("Principled BSDF")
    if bsdf_f:
        bsdf_f.inputs["Base Color"].default_value = (0.045, 0.048, 0.055, 1.0)
        bsdf_f.inputs["Roughness"].default_value = 0.45
    floor.data.materials.append(mat_floor)

    def aim_at(obj, target_vec):
        direction = Vector(target_vec) - obj.location
        obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()

    # Soft Key Light (front-left-high warm-white Area light)
    key_data = bpy.data.lights.new("Key_Light", type='AREA')
    key_data.shape = 'RECTANGLE'
    key_data.size = 0.85
    key_data.size_y = 0.65
    key_data.energy = 42.0
    key_data.color = (1.0, 0.96, 0.92)
    key_obj = bpy.data.objects.new("Key_Light", key_data)
    key_obj.location = (-0.65, -0.75, 0.72)
    aim_at(key_obj, (0.0, 0.0, 0.24))
    col_studio.objects.link(key_obj)

    # Cool Rim Light (rear-right edge separation for black 2020 extrusions & brass nozzle)
    rim_data = bpy.data.lights.new("Rim_Light", type='AREA')
    rim_data.shape = 'RECTANGLE'
    rim_data.size = 0.70
    rim_data.size_y = 0.50
    rim_data.energy = 38.0
    rim_data.color = (0.76, 0.88, 1.0)
    rim_obj = bpy.data.objects.new("Rim_Light", rim_data)
    rim_obj.location = (0.68, 0.62, 0.60)
    aim_at(rim_obj, (0.0, 0.0, 0.26))
    col_studio.objects.link(rim_obj)

    # Soft Fill Light (front-right low fill to illuminate nozzle tip, heater block & PEI sheet)
    fill_data = bpy.data.lights.new("Fill_Light", type='AREA')
    fill_data.shape = 'DISK'
    fill_data.size = 0.55
    fill_data.energy = 16.0
    fill_data.color = (0.92, 0.95, 1.0)
    fill_obj = bpy.data.objects.new("Fill_Light", fill_data)
    fill_obj.location = (0.52, -0.58, 0.28)
    aim_at(fill_obj, (0.0, 0.0, 0.265))
    col_studio.objects.link(fill_obj)

    # Hero Studio Camera angled cleanly at Nozzle_Tip & PEI build plate (clear of top front bar!)
    cam_data = bpy.data.cameras.new("Studio_Camera")
    cam_data.lens = 45.0
    cam_data.clip_start = 0.005
    cam_data.clip_end = 50.0
    cam_obj = bpy.data.objects.new("Studio_Camera", cam_data)
    cam_obj.location = (0.34, -0.56, 0.31)
    aim_at(cam_obj, (0.0, 0.0, 0.250))
    col_studio.objects.link(cam_obj)
    scene.camera = cam_obj

    # Secondary Macro Nozzle Camera for tight verification of bead emerging from Nozzle_Tip
    macro_data = bpy.data.cameras.new("Nozzle_Macro_Camera")
    macro_data.lens = 85.0
    macro_data.clip_start = 0.002
    macro_obj = bpy.data.objects.new("Nozzle_Macro_Camera", macro_data)
    macro_obj.location = (0.11, -0.19, 0.315)
    aim_at(macro_obj, (0.0, 0.0, 0.270))
    col_studio.objects.link(macro_obj)

    cameras = [cam_obj, macro_obj]

    if imported:
        # 3. Nozzle-Follow Camera — parented to Toolhead_X so it tracks every XY move with the nozzle
        toolhead_x = imported.get("Toolhead_X")
        if toolhead_x is not None:
            nf_data = bpy.data.cameras.new("Nozzle_Follow_Camera")
            nf_data.lens = 42.0
            nf_data.clip_start = 0.002
            nf_data.clip_end = 50.0
            nf_obj = bpy.data.objects.new("Nozzle_Follow_Camera", nf_data)
            nf_obj.parent = toolhead_x
            nf_obj.matrix_parent_inverse.identity()
            nf_obj.location = (-0.055, -0.095, 0.282)
            aim_at(nf_obj, (0.0, 0.0, 0.268))
            col_studio.objects.link(nf_obj)
            cameras.append(nf_obj)

        # 4 & 5. Bed-Mounted Cameras — parented to Bed_Z so they ride downward with the build plate
        bed_z = imported.get("Bed_Z")
        if bed_z is not None:
            # Bed Corner Camera (front-left corner of the 250x250 mm PEI bed)
            bc_data = bpy.data.cameras.new("Bed_Corner_Camera")
            bc_data.lens = 26.0
            bc_data.clip_start = 0.002
            bc_data.clip_end = 50.0
            bc_obj = bpy.data.objects.new("Bed_Corner_Camera", bc_data)
            bc_obj.parent = bed_z
            bc_obj.matrix_parent_inverse.identity()
            bc_obj.location = (-0.112, -0.112, 0.024)
            aim_at(bc_obj, (0.0, 0.0, 0.036))
            col_studio.objects.link(bc_obj)
            cameras.append(bc_obj)

            # Bed Front Camera (front-center edge of the PEI bed looking straight at the print)
            bf_data = bpy.data.cameras.new("Bed_Front_Camera")
            bf_data.lens = 28.0
            bf_data.clip_start = 0.002
            bf_data.clip_end = 50.0
            bf_obj = bpy.data.objects.new("Bed_Front_Camera", bf_data)
            bf_obj.parent = bed_z
            bf_obj.matrix_parent_inverse.identity()
            bf_obj.location = (0.0, -0.122, 0.026)
            aim_at(bf_obj, (0.0, 0.0, 0.036))
            col_studio.objects.link(bf_obj)
            cameras.append(bf_obj)

    return tuple(cameras)


def embed_script_in_blend():
    """Embed this script in Blender's Text Editor so it travels with the .blend file."""
    if "__file__" in globals() and os.path.exists(__file__):
        name = os.path.basename(__file__)
        if name in bpy.data.texts:
            bpy.data.texts.remove(bpy.data.texts[name])
        txt = bpy.data.texts.new(name)
        with open(__file__, "r", encoding="utf-8") as f:
            txt.write(f.read())


# ==============================================================================
# Main Entrypoint
# ==============================================================================
def run_pipeline(gcode_path=None, save_blend_path=BLEND_OUTPUT_PATH):
    print("=== Phase 1: Scene Reset, GLB Import & CoreXY Rig Hierarchy ===")
    clear_scene_and_set_units()
    manifest, imported = import_and_rig_printer(MANIFEST_PATH)

    print("=== Phase 2: G-Code Generation / Parsing & Synchronized Animation ===")
    if gcode_path is None:
        gcode_path = generate_test_spiral_vase_gcode(DEFAULT_GCODE_PATH)
        print(f"  Generated default spiral vase G-code: {gcode_path}")
    else:
        print(f"  Parsing provided G-code: {gcode_path}")

    raw_moves = parse_gcode_file(gcode_path)
    moves = []
    cum_arc = 0.0
    prev = None
    for m in raw_moves:
        if prev is not None and m["extrude"]:
            cum_arc += math.sqrt(
                (m["x"] - prev["x"]) ** 2
                + (m["y"] - prev["y"]) ** 2
                + (m["z"] - prev["z"]) ** 2
            )
        moves.append({
            "x": m["x"],
            "y": m["y"],
            "z": m["z"],
            "e_cum": m["e"],
            "extruding": m["extrude"],
            "arc_len": cum_arc,
        })
        prev = m
    print(f"  Parsed {len(moves)} moves | Total extruded length: {moves[-1]['arc_len']:.1f} mm | Max Z: {max(m['z'] for m in moves):.2f} mm | Cum E: {moves[-1]['e_cum']:.2f} mm")

    curve_obj = build_printed_curve(moves, imported["Bed_Z"])

    print("=== Phase 3: Variable-Nozzle Geometry Nodes Setup ===")
    mod, socket_ids = attach_variable_nozzle_geonodes(curve_obj)
    animate_printer_from_moves(moves, imported, curve_obj, mod, socket_ids)

    print("=== Phase 4: Studio Multi-Camera Rig, Lighting & Eevee Setup ===")
    setup_studio_and_eevee(imported)
    embed_script_in_blend()

    # Park playhead at frame 150 (60% printed) for immediate visual inspection when opened!
    bpy.context.scene.frame_set(150)
    bpy.context.view_layer.update()

    if save_blend_path:
        bpy.ops.wm.save_as_mainfile(filepath=save_blend_path)
        print(f"Saved complete rigged & animated Blender scene -> {save_blend_path}")

    return imported, curve_obj, mod, socket_ids


if __name__ == "__main__":
  cli_gcode = None
  if "--" in sys.argv:
    extra = sys.argv[sys.argv.index("--") + 1 :]
    if extra and not extra[0].startswith("-"):
      cli_gcode = extra[0]

  if cli_gcode:
    stem = os.path.splitext(os.path.basename(cli_gcode))[0]
    out_blend = os.path.join(BASE_DIR, f"{stem}.blend")
  else:
    out_blend = BLEND_OUTPUT_PATH

  run_pipeline(gcode_path=cli_gcode, save_blend_path=out_blend)
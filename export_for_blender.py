#!/usr/bin/env python3
"""
export_for_blender.py
FreeCAD Python export script for the CoreXY 3D Printer assembly.

Exports each rigid App::Part container as a separate binary glTF 2.0 (.glb)
file (falling back to .obj if GLB export fails) into ./blender_export/ while
preserving:
  - Exact global positions (converted cleanly to glTF Y-up meters so Blender's
    glTF importer restores exact Z-up coordinates at 1 mm = 0.001 m).
  - Exact rigid-body / rotation-axis origins on every container root node
    (e.g., Leadscrew_Left/Right on their Z rotation axes, Extruder_Gear and
    Filament_Spool on their Y rotation axes, Bed_Z on the PEI print surface).
  - Distinct child mesh nodes (including Nozzle_Tip inside Toolhead_X, plus a
    standalone Nozzle_Tip.glb for effortless sculptural nozzle swapping).
  - PBR materials derived directly from FreeCAD's assigned colors/shininess.

Usage inside FreeCAD Python console / Macro:
    exec(open("export_for_blender.py").read())

Or headless via FreeCADCmd:
    FreeCADCmd CoreXY_3D_Printer.FCStd -c "exec(open('export_for_blender.py').read())"
"""

import os
import json
import math
import struct
import FreeCAD as App
import MeshPart

DOC_NAME = "CoreXY_3D_Printer"
BASE_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
FCSTD_PATH = os.path.join(BASE_DIR, f"{DOC_NAME}.FCStd")
EXPORT_DIR = os.path.join(BASE_DIR, "blender_export")

RIGID_CONTAINERS = [
    "Frame_Static",
    "Bed_Z",
    "Y_Gantry",
    "Toolhead_X",
    "Leadscrew_Left",
    "Leadscrew_Right",
    "Extruder_Gear",
    "Filament_Spool",
]

# Tessellation quality (mm / rad) — clean curved surfaces while keeping Blender scenes lightweight
LINEAR_DEFLECTION = 0.12
ANGULAR_DEFLECTION = 0.30
MM_TO_M = 0.001


def get_document():
    if DOC_NAME in App.listDocuments():
        return App.getDocument(DOC_NAME)
    if App.ActiveDocument is not None:
        return App.ActiveDocument
    if os.path.exists(FCSTD_PATH):
        return App.openDocument(FCSTD_PATH)
    raise RuntimeError(f"Could not find open document '{DOC_NAME}' or file '{FCSTD_PATH}'.")


def fc_to_gltf_vec(x_mm, y_mm, z_mm):
    """Map FreeCAD Z-up (mm) -> glTF 2.0 Y-up (m), det=+1 (preserves winding)."""
    return (x_mm * MM_TO_M, z_mm * MM_TO_M, -y_mm * MM_TO_M)


def extract_pbr_material(obj):
    """Extract (r, g, b, metallic, roughness) from a FreeCAD Part::Feature ViewObject."""
    rgb = (0.72, 0.74, 0.78)
    shininess = 0.65
    vo = getattr(obj, "ViewObject", None)
    if vo is not None:
        if hasattr(vo, "ShapeAppearance") and vo.ShapeAppearance:
            mat = vo.ShapeAppearance[0]
            dc = mat.DiffuseColor
            rgb = (float(dc[0]), float(dc[1]), float(dc[2]))
            if hasattr(mat, "Shininess"):
                shininess = float(mat.Shininess)
        elif hasattr(vo, "ShapeColor"):
            sc = vo.ShapeColor
            rgb = (float(sc[0]), float(sc[1]), float(sc[2]))

    # Heuristic metallic/roughness tuned for realistic Blender Principled BSDF materials
    r, g, b = rgb
    is_neutral = (max(rgb) - min(rgb)) < 0.09
    is_brass = (r > 0.75 and g > 0.55 and b < 0.30)
    if is_brass and shininess >= 0.75:
        metallic = 0.90
        roughness = 0.24
    elif is_neutral and r > 0.60:
        metallic = 0.85
        roughness = max(0.18, min(0.45, 1.0 - shininess * 0.8))
    elif is_neutral and r < 0.30 and shininess >= 0.65:
        # Black anodized aluminum
        metallic = 0.65
        roughness = 0.38
    else:
        # Matte printed plastics, rubber, PCB, PEI, silicone
        metallic = 0.05
        roughness = max(0.28, min(0.85, 1.0 - shininess * 0.65))

    return (round(r, 3), round(g, 3), round(b, 3), round(metallic, 2), round(roughness, 2))


def collect_local_solids(root_obj):
    """
    Collect solid leaf Part::Features under root_obj with shapes expressed in
    root_obj's LOCAL coordinate system (so root_obj's own Placement becomes the
    exact glTF root node transform!).
    """
    items = []
    seen = set()

    def walk(obj, rel_pl):
        if obj.TypeId == "App::Part":
            for child in obj.Group:
                child_rel = rel_pl.multiply(child.Placement) if child.TypeId == "App::Part" else rel_pl
                walk(child, child_rel)
        elif hasattr(obj, "Shape") and not obj.Shape.isNull() and obj.Shape.Volume > 0:
            if obj.Name not in seen:
                seen.add(obj.Name)
                # Keep child's own origin if it has a meaningful local Placement (e.g. Nozzle_Tip!)
                # Otherwise bake rel_pl + obj.Placement into local space relative to root_obj.
                sh = obj.Shape.copy()
                if not rel_pl.isIdentity():
                    sh.transformShape(rel_pl.toMatrix(), False)
                items.append((obj.Name, obj, sh))

    if root_obj.TypeId == "App::Part":
        walk(root_obj, App.Placement())
        root_origin_mm = root_obj.getGlobalPlacement().Base
    else:
        # Standalone Part::Feature (e.g. Nozzle_Tip): place vertices in its own local frame around (0,0,0)!
        gp = root_obj.getGlobalPlacement()
        sh_local = root_obj.Shape.copy()
        inv = root_obj.Placement.inverse()
        if not inv.isIdentity():
            sh_local.transformShape(inv.toMatrix(), False)
        items.append((root_obj.Name, root_obj, sh_local))
        root_origin_mm = gp.Base

    return root_origin_mm, items


def export_glb(root_obj, out_path):
    """
    Write a valid binary glTF 2.0 (.glb) preserving exact root origin,
    distinct child mesh nodes (including Nozzle_Tip with its own child origin),
    outward vertex normals, and PBR materials.
    """
    root_origin_mm, items = collect_local_solids(root_obj)
    if not items:
        raise ValueError(f"No solid geometry found under '{root_obj.Name}'.")

    bin_chunks = bytearray()
    buffer_views = []
    accessors = []
    meshes = []
    nodes = []
    materials = []
    mat_index_map = {}

    def pad4(buf):
        rem = len(buf) % 4
        if rem:
            buf.extend(b"\x00" * (4 - rem))

    def get_material_idx(pbr_key):
        if pbr_key in mat_index_map:
            return mat_index_map[pbr_key]
        r, g, b, met, rough = pbr_key
        idx = len(materials)
        materials.append({
            "name": f"Mat_{idx:02d}",
            "pbrMetallicRoughness": {
                "baseColorFactor": [r, g, b, 1.0],
                "metallicFactor": met,
                "roughnessFactor": rough,
            },
            "doubleSided": False,
        })
        mat_index_map[pbr_key] = idx
        return idx

    # Node 0 = container root with exact world translation (exact rotation/translation pivot in Blender!)
    rx, ry, rz = fc_to_gltf_vec(root_origin_mm.x, root_origin_mm.y, root_origin_mm.z)
    child_node_indices = []
    nodes.append({
        "name": root_obj.Name,
        "translation": [rx, ry, rz],
        "children": child_node_indices,
    })

    for name, obj, sh in items:
        # If exporting Toolhead_X and child is Nozzle_Tip, give Nozzle_Tip its own exact local translation node!
        child_offset_mm = App.Vector(0, 0, 0)
        sh_use = sh
        if root_obj.Name == "Toolhead_X" and name == "Nozzle_Tip":
            child_offset_mm = obj.Placement.Base
            sh_use = sh.copy()
            sh_use.translate(-child_offset_mm)

        mesh = MeshPart.meshFromShape(
            Shape=sh_use,
            LinearDeflection=LINEAR_DEFLECTION,
            AngularDeflection=ANGULAR_DEFLECTION,
            Relative=False,
        )
        pts, facets = mesh.Topology
        if not pts or not facets:
            continue

        # Convert vertices to glTF Y-up meters & compute smooth-ish vertex normals (area-weighted)
        g_pts = [fc_to_gltf_vec(p.x, p.y, p.z) for p in pts]
        n_verts = len(g_pts)
        nx = [0.0] * n_verts
        ny = [0.0] * n_verts
        nz = [0.0] * n_verts

        for i0, i1, i2 in facets:
            x0, y0, z0 = g_pts[i0]
            x1, y1, z1 = g_pts[i1]
            x2, y2, z2 = g_pts[i2]
            ux, uy, uz = x1 - x0, y1 - y0, z1 - z0
            vx, vy, vz = x2 - x0, y2 - y0, z2 - z0
            cx = uy * vz - uz * vy
            cy = uz * vx - ux * vz
            cz = ux * vy - uy * vx
            nx[i0] += cx; ny[i0] += cy; nz[i0] += cz
            nx[i1] += cx; ny[i1] += cy; nz[i1] += cz
            nx[i2] += cx; ny[i2] += cy; nz[i2] += cz

        g_norms = []
        for i in range(n_verts):
            l = math.sqrt(nx[i]*nx[i] + ny[i]*ny[i] + nz[i]*nz[i])
            if l > 1e-12:
                g_norms.append((nx[i]/l, ny[i]/l, nz[i]/l))
            else:
                g_norms.append((0.0, 1.0, 0.0))

        # Pack POSITION buffer
        pad4(bin_chunks)
        pos_off = len(bin_chunks)
        min_v = [float("inf")] * 3
        max_v = [float("-inf")] * 3
        pos_bytes = bytearray()
        for px, py, pz in g_pts:
            if px < min_v[0]: min_v[0] = px
            if py < min_v[1]: min_v[1] = py
            if pz < min_v[2]: min_v[2] = pz
            if px > max_v[0]: max_v[0] = px
            if py > max_v[1]: max_v[1] = py
            if pz > max_v[2]: max_v[2] = pz
            pos_bytes.extend(struct.pack("<fff", px, py, pz))
        bin_chunks.extend(pos_bytes)
        pos_bv = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": pos_off,
            "byteLength": len(pos_bytes),
            "target": 34962,  # ARRAY_BUFFER
        })
        pos_acc = len(accessors)
        accessors.append({
            "bufferView": pos_bv,
            "componentType": 5126,  # FLOAT
            "count": n_verts,
            "type": "VEC3",
            "min": min_v,
            "max": max_v,
        })

        # Pack NORMAL buffer
        pad4(bin_chunks)
        nrm_off = len(bin_chunks)
        nrm_bytes = bytearray()
        for vx, vy, vz in g_norms:
            nrm_bytes.extend(struct.pack("<fff", vx, vy, vz))
        bin_chunks.extend(nrm_bytes)
        nrm_bv = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": nrm_off,
            "byteLength": len(nrm_bytes),
            "target": 34962,
        })
        nrm_acc = len(accessors)
        accessors.append({
            "bufferView": nrm_bv,
            "componentType": 5126,
            "count": n_verts,
            "type": "VEC3",
        })

        # Pack INDICES buffer
        pad4(bin_chunks)
        idx_off = len(bin_chunks)
        use_u32 = n_verts > 65535
        idx_fmt = "<III" if use_u32 else "<HHH"
        idx_ctype = 5125 if use_u32 else 5123  # UNSIGNED_INT / UNSIGNED_SHORT
        idx_bytes = bytearray()
        for i0, i1, i2 in facets:
            idx_bytes.extend(struct.pack(idx_fmt, i0, i1, i2))
        bin_chunks.extend(idx_bytes)
        idx_bv = len(buffer_views)
        buffer_views.append({
            "buffer": 0,
            "byteOffset": idx_off,
            "byteLength": len(idx_bytes),
            "target": 34963,  # ELEMENT_ARRAY_BUFFER
        })
        idx_acc = len(accessors)
        accessors.append({
            "bufferView": idx_bv,
            "componentType": idx_ctype,
            "count": len(facets) * 3,
            "type": "SCALAR",
        })

        mat_idx = get_material_idx(extract_pbr_material(obj))
        mesh_idx = len(meshes)
        meshes.append({
            "name": name,
            "primitives": [{
                "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc},
                "indices": idx_acc,
                "material": mat_idx,
                "mode": 4,  # TRIANGLES
            }],
        })

        node_dict = {"name": name, "mesh": mesh_idx}
        if child_offset_mm.Length > 1e-6:
            cx, cy, cz = fc_to_gltf_vec(child_offset_mm.x, child_offset_mm.y, child_offset_mm.z)
            node_dict["translation"] = [cx, cy, cz]
        node_idx = len(nodes)
        nodes.append(node_dict)
        child_node_indices.append(node_idx)

    pad4(bin_chunks)
    gltf = {
        "asset": {"version": "2.0", "generator": "FreeCAD CoreXY Blender Exporter"},
        "scene": 0,
        "scenes": [{"name": root_obj.Name, "nodes": [0]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_chunks)}],
    }

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_chunks)
    with open(out_path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total_len))  # 'glTF', version 2
        f.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))  # JSON chunk
        f.write(json_bytes)
        f.write(struct.pack("<II", len(bin_chunks), 0x004E4942))  # BIN chunk
        f.write(bin_chunks)

    return {
        "nodes": len(nodes),
        "meshes": len(meshes),
        "materials": len(materials),
        "root_translation_gltf_m": [round(rx, 6), round(ry, 6), round(rz, 6)],
        "node_names": [n["name"] for n in nodes],
    }


def export_obj_fallback(root_obj, out_path):
    """Fallback OBJ export preserving exact world coordinates (mm) and object names."""
    root_origin_mm, items = collect_local_solids(root_obj)
    if not items:
        return False
    vertex_offset = 1
    lines = [f"# FreeCAD OBJ Export: {root_obj.Name} (units: mm, exact world coordinates)\n"]
    for name, _, sh in items:
        sh_w = sh.copy()
        sh_w.translate(root_origin_mm)
        mesh = MeshPart.meshFromShape(
            Shape=sh_w,
            LinearDeflection=LINEAR_DEFLECTION,
            AngularDeflection=ANGULAR_DEFLECTION,
            Relative=False,
        )
        lines.append(f"o {name}\n")
        for pt in mesh.Topology[0]:
            lines.append(f"v {pt.x:.6f} {pt.y:.6f} {pt.z:.6f}\n")
        for tri in mesh.Topology[1]:
            i0, i1, i2 = tri[0] + vertex_offset, tri[1] + vertex_offset, tri[2] + vertex_offset
            lines.append(f"f {i0} {i1} {i2}\n")
        vertex_offset += len(mesh.Topology[0])
    with open(out_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return True


def export_container(doc, obj_name, out_dir):
    obj = doc.getObject(obj_name)
    if obj is None:
        raise KeyError(f"Object '{obj_name}' not found in document '{doc.Name}'.")
    glb_path = os.path.join(out_dir, f"{obj_name}.glb")
    obj_path = os.path.join(out_dir, f"{obj_name}.obj")
    try:
        info = export_glb(obj, glb_path)
        return glb_path, "GLB", info
    except Exception as exc:
        print(f"  [WARN] GLB export failed for {obj_name} ({exc}); falling back to OBJ.")
        export_obj_fallback(obj, obj_path)
        return obj_path, "OBJ", None


def export_all():
    doc = get_document()
    doc.recompute()
    os.makedirs(EXPORT_DIR, exist_ok=True)

    # Remove any stale fallback .obj files before fresh .glb export
    for f in os.listdir(EXPORT_DIR):
        if f.endswith(".obj") or f.endswith(".glb"):
            os.remove(os.path.join(EXPORT_DIR, f))

    results = []
    for name in RIGID_CONTAINERS:
        path, fmt, info = export_container(doc, name, EXPORT_DIR)
        size_kb = os.path.getsize(path) / 1024.0
        results.append((name, path, fmt, size_kb, info))
        print(f"Exported {name:18s} -> {os.path.basename(path):22s} ({fmt}, {size_kb:7.1f} KB, {info['meshes']} meshes, {info['materials']} mats)")

    # Also export Nozzle_Tip standalone for effortless sculptural nozzle swapping in Blender
    noz = doc.getObject("Nozzle_Tip")
    if noz is not None:
        th_info = next((r[4] for r in results if r[0] == "Toolhead_X"), None)
        has_distinct = bool(th_info and "Nozzle_Tip" in th_info.get("node_names", []))
        print(f"Toolhead_X.glb contains distinct child node 'Nozzle_Tip': {has_distinct}")
        path, fmt, info = export_container(doc, "Nozzle_Tip", EXPORT_DIR)
        size_kb = os.path.getsize(path) / 1024.0
        results.append(("Nozzle_Tip", path, fmt, size_kb, info))
        print(f"Exported {'Nozzle_Tip':18s} -> {os.path.basename(path):22s} ({fmt}, {size_kb:7.1f} KB) [standalone swap asset]")

    sheet = doc.getObject("Params")
    manifest = {
        "document": doc.Name,
        "format": "glTF 2.0 Binary (.glb)",
        "scale_note": "glTF coordinates are in meters (1 mm = 0.001 m), Y-up. Blender's built-in glTF importer automatically restores Z-up at 1:1 exact world coordinates.",
        "homing_coordinates_mm": {
            "nozzle_tip_bottom_world": [0.0, 0.0, float(sheet.get("Nozzle_Tip_Z"))],
            "pei_top_surface_z": float(sheet.get("Bed_Top_Z")),
            "gcode_origin_center_world": [0.0, 0.0, float(sheet.get("Bed_Top_Z"))],
            "gcode_origin_front_left_world": [
                -float(sheet.get("Build_X")) / 2.0,
                -float(sheet.get("Build_Y")) / 2.0,
                float(sheet.get("Bed_Top_Z")),
            ],
            "build_volume_mm": [
                float(sheet.get("Build_X")),
                float(sheet.get("Build_Y")),
                float(sheet.get("Build_Z")),
            ],
        },
        "homing_coordinates_blender_m": {
            "nozzle_tip_bottom_world": [0.0, 0.0, round(float(sheet.get("Nozzle_Tip_Z")) * MM_TO_M, 6)],
            "pei_top_surface_z": round(float(sheet.get("Bed_Top_Z")) * MM_TO_M, 6),
            "gcode_origin_center_world": [0.0, 0.0, round(float(sheet.get("Bed_Top_Z")) * MM_TO_M, 6)],
            "gcode_origin_front_left_world": [
                round(-float(sheet.get("Build_X")) / 2.0 * MM_TO_M, 6),
                round(-float(sheet.get("Build_Y")) / 2.0 * MM_TO_M, 6),
                round(float(sheet.get("Bed_Top_Z")) * MM_TO_M, 6),
            ],
        },
        "part_origins_mm": {},
        "files": [],
    }
    for name in RIGID_CONTAINERS:
        o = doc.getObject(name)
        if o:
            b = o.Placement.Base
            manifest["part_origins_mm"][name] = [round(b.x, 4), round(b.y, 4), round(b.z, 4)]
    if noz:
        gp = noz.getGlobalPlacement().Base
        manifest["part_origins_mm"]["Nozzle_Tip"] = [round(gp.x, 4), round(gp.y, 4), round(gp.z, 4)]

    for name, path, fmt, size_kb, info in results:
        manifest["files"].append({
            "container": name,
            "file": os.path.basename(path),
            "format": fmt,
            "size_kb": round(size_kb, 2),
            "meshes": info["meshes"] if info else None,
            "materials": info["materials"] if info else None,
        })

    manifest_path = os.path.join(EXPORT_DIR, "export_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print(f"Wrote Blender alignment manifest -> {manifest_path}")
    return results


if __name__ == "__main__":
    export_all()

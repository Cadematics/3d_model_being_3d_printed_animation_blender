<div align="center">

# CoreXY 3D Printer — CAD-to-G-Code Digital Twin

**Parametric FreeCAD Hardware Assembly · Automated glTF Kinematic Rig · Real-Time G-Code Simulation in Blender**

[![FreeCAD](https://img.shields.io/badge/CAD-FreeCAD_Parametric-blue?style=for-the-badge)](CoreXY_3D_Printer.FCStd)
[![Blender](https://img.shields.io/badge/Simulation-Blender_4.0+_Eevee-orange?style=for-the-badge)](gcode_animate.py)
[![G-Code](https://img.shields.io/badge/Toolpaths-Any_Standard_G--Code-00b894?style=for-the-badge)](gcode_parser.py)
[![Collisions](https://img.shields.io/badge/Sweep_Check-0_Collisions_%2F_154_Solids-2ecc71?style=for-the-badge)](#engineering--architecture)
[![License: MIT](https://img.shields.io/badge/License-MIT-lightgrey?style=for-the-badge)](#license)

<br/>

<img src="media/hero_printing.gif" alt="CoreXY 3D Printer live G-code printing animation of twisted_vase.stl" width="100%"/>

*Real G-code (`twisted_vase.gcode`, 17,647 moves) driving the full CoreXY kinematics — synchronized Y-gantry, X-toolhead, descending PEI build plate, dual T8×8 leadscrews, extruder gear, and filament spool.*

</div>

---

## From 3D Model to Live Print — Step by Step

Drop **any `.gcode` file** (from your slicer of choice or custom toolpath generator) into a single command to build a physically synchronized Blender digital twin — then open the `.blend` file to customize camera angles, lighting, and nozzle size, and render your own 3D printing animations.

### 1. Input 3D Model → Sliced G-Code Toolpath

| **1. Raw 3D Model (`twisted_vase.stl`)** | **2. Sliced G-Code Toolpath (`twisted_vase.gcode`)** |
| :---: | :---: |
| <img src="media/stage1_stl_model.png" alt="Parametric twisted vase STL mesh" width="100%"/> | <img src="media/stage2_toolpath_gcode.png" alt="Sliced G-code toolpath rendered by layer height" width="100%"/> |
| Watertight parametric mesh · **9,360 triangles** · `64 × 64 × 64 mm` | Continuous spiral toolpath · **17,647 moves** · **28.3 m** extruded bead |

### 2. Generate the Animated Blender Scene (1 Command)

Pass any `.gcode` file to `gcode_animate.py` — it automatically imports the 9 rigid-body `.glb` assemblies, rigs the CoreXY kinematics, parses & centers the toolpath, and saves a render-ready `.blend` file:

```bash
# Build the fully rigged & animated Blender scene from any .gcode file
blender --background --python gcode_animate.py -- twisted_vase.gcode

# Open in Blender to preview, animate cameras, tweak lighting/nozzle, and render
blender twisted_vase.blend
```

```text
  [gcode_parser] Auto-centered by (0.00, 0.00) mm | Kept 17647 moves
  Parsed 17647 moves | Total extruded length: 28339.5 mm | Max Z: 64.00 mm | Cum E: 4718.94 mm
Saved complete rigged & animated Blender scene -> twisted_vase.blend
```

> Once open in Blender, press **Spacebar** to watch the print live, switch between `Studio_Camera` and `Nozzle_Macro_Camera` (or keyframe your own camera orbit), and hit **Render Animation** (`Ctrl + F12`).

### 3. Synchronized Extrusion & Final Print Output

| **Live Nozzle-to-Bead Sync (`≤ 0.0024 mm` XY error)** | **Completed Print on PEI Build Plate** |
| :---: | :---: |
| <img src="media/nozzle_macro.gif" alt="Macro close-up of brass nozzle extruding glossy filament" width="100%"/> | <img src="media/stage4_final_print.png" alt="Completed 3D printed twisted vase under toolhead" width="100%"/> |
| Linear arc-length keyframing locks `Printed_Mesh` growth directly to the brass nozzle orifice with zero lag. | Full `64 mm` Z-travel completed with descending `Bed_Z`, dual leadscrew rotation (`8 mm/rev`), and spool feed. |

---

## Live Variable-Nozzle Geometry Nodes

Without re-slicing a single line of G-code, adjust **`Nozzle_Diameter`** (`0.1–5.0 mm`) and **`Layer_Aspect_Ratio`** (`0.1–1.0`) directly on `Printed_Mesh` in Blender to preview fine FDM, rapid draft, or oversized sculptural/clay extrusions in real time:

<div align="center">
<img src="media/variable_nozzle_compare.png" alt="Same G-code rendered at 0.4mm fine precision, 1.0mm standard FDM, and 3.8mm sculptural clay mode" width="100%"/>
</div>

---

## Engineering & Architecture

Designed as an end-to-end mechanical CAD and computational simulation pipeline — bridging parametric hardware engineering, automated rigid-body asset export, CAM toolpath parsing, and real-time procedural geometry.

<div align="center">
<img src="media/stage3_kinematic_rig.png" alt="Complete CoreXY 3D printer CAD assembly rendered in Blender" width="85%"/>
</div>

### System Pipeline

```mermaid
flowchart LR
    A["FreeCAD Master Assembly<br/>CoreXY_3D_Printer.FCStd<br/>(154 Solids · 0 Collisions)"] -->|export_for_blender.py| B["9 Rigid-Body .glb Meshes<br/>+ export_manifest.json<br/>(Exact Pivot Origins)"]
    C["3D Model (.stl)"] -->|Any Slicer or<br/>Toolpath Script| D["Any G-Code (.gcode)<br/>G0/G1 · G2/G3 · M82/M83"]
    B --> E["Blender Scene Builder<br/>gcode_animate.py"]
    D -->|gcode_parser.py| E
    E --> F["Synchronized CoreXY Rig<br/>+ Variable-Nozzle GeoNodes<br/>+ Eevee Studio Scene"]
```

### Technical Specifications & Verification

| Subsystem | Implementation Details |
| :--- | :--- |
| **Parametric Hardware BOM** | Built from off-the-shelf components in [`CoreXY_3D_Printer.FCStd`](CoreXY_3D_Printer.FCStd): `2020` aluminum extrusions (`7.116 m` total), `MGN12H` linear rails, `4× NEMA 17` + `1× NEMA 14` pancake steppers, dual `T8×8` leadscrews, direct-drive toolhead, and Mean Well `LRS-350-24` PSU + controller electronics. |
| **Collision Verification** | Verified full `250 × 250 × 250 mm` build-volume sweep via 9-point 3D Boolean intersection checks across all **154 solids** — **0 collisions**. |
| **Rigid-Body Export (`glTF 2.0`)** | [`export_for_blender.py`](export_for_blender.py) converts FreeCAD `App::Part` assemblies directly into binary `.glb` files (mm → m, Z-up → Y-up) while preserving exact rotation-axis pivots for leadscrews, extruder gear, spool, and a standalone swappable `Nozzle_Tip.glb`. |
| **G-Code Parser** | [`gcode_parser.py`](gcode_parser.py) supports absolute/relative positioning (`G90`/`G91`), absolute/relative extrusion (`M82`/`M83`), `G92` resets, `G2`/`G3` arc subdivision, startup purge filtering, and automatic bed centering. |
| **Kinematic Synchronization** | [`gcode_animate.py`](gcode_animate.py) couples `Y_Gantry`, `Toolhead_X`, `Bed_Z`, `Leadscrew_Left/Right` (`8 mm/rev`), `Extruder_Gear`, `Filament_Spool`, and Geometry Nodes `Trim_End` using exact cumulative 3D arc-length linear keyframes (**≤ 0.0024 mm** XY sync error). |

---

## Quick Start

### Requirements

- **Blender 4.0+** *(tested on 4.0.2 — runs smoothly on CPU/integrated graphics with Eevee)*
- **FreeCAD** *(optional — only needed if editing `CoreXY_3D_Printer.FCStd` or re-exporting `.glb` parts)*

### Usage

```bash
# 1. Generate a rigged & animated .blend file from any .gcode file
blender --background --python gcode_animate.py -- path/to/your_model.gcode

# 2. Open the generated .blend file in Blender
blender your_model.blend
```

Inside Blender you can:
- **Play & scrub** the synchronized print timeline (`Frames 1–250`)
- **Move or animate cameras** (`Studio_Camera`, `Nozzle_Macro_Camera`, or add your own orbit/dolly shots)
- **Adjust extrusion live** — select **`Printed_Mesh`** → **Modifier Properties** → **`Variable_Nozzle_Bead`** and drag `Nozzle_Diameter` or `Layer_Aspect_Ratio`
- **Render** stills (`F12`) or full animations (`Ctrl + F12`) using the pre-configured Eevee studio lighting

---

## Repository Map

| File / Directory | Purpose |
| :--- | :--- |
| [`CoreXY_3D_Printer.FCStd`](CoreXY_3D_Printer.FCStd) | Parametric FreeCAD master assembly (154 collision-checked solids) |
| [`export_for_blender.py`](export_for_blender.py) | Custom FreeCAD → glTF 2.0 (`.glb`) rigid-body exporter + alignment manifest |
| [`blender_export/`](blender_export/) | Pre-exported kinematic `.glb` assemblies and [`export_manifest.json`](blender_export/export_manifest.json) |
| [`gcode_parser.py`](gcode_parser.py) | Standalone G-code parser (`M82`/`M83`, `G2`/`G3` arcs, auto-centering) |
| [`gcode_animate.py`](gcode_animate.py) | Blender rig builder, CoreXY animator, Variable-Nozzle Geometry Nodes, and studio lighting |
| [`corexy_blender.ini`](corexy_blender.ini) | Optional slicer config profile for a centered `250 × 250 mm` build plate |
| [`twisted_vase.stl`](twisted_vase.stl) / [`twisted_vase.gcode`](twisted_vase.gcode) | Demo 3D model and sliced toolpath featured above (also includes `curved_iga_test.gcode` & `test_spiral_vase.gcode`) |

---

## License

MIT

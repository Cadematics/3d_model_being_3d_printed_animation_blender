CoreXY 3D Printer — FreeCAD to Blender G-Code Digital Twin

A parametric, collision-verified CoreXY FDM 3D printer modeled from off-the-shelf hardware in FreeCAD, exported as kinematic rigid bodies (.glb), and rigged in Blender to animate real G-code with an interactive variable-nozzle Geometry Nodes bead.

Highlights

Real-world BOM CAD (CoreXY_3D_Printer.FCStd): 2020 aluminum extrusions (7.116 m total), MGN12H linear rails, 4× NEMA 17 + 1× NEMA 14 pancake steppers, T8×8 leadscrews, and Mean Well LRS-350-24 PSU.

Collision-Verified 250 × 250 mm Sweep: 9-point 3D Boolean check across 154 solids with 0 collisions.

Synchronized CoreXY Kinematics (gcode_animate.py): Drives Y_Gantry, Toolhead_X, Bed_Z, Leadscrew_Left/Right (8 mm/rev), Extruder_Gear, and Filament_Spool directly from G-code (≤ 0.0024 mm XY sync error).

Variable-Nozzle Geometry Nodes: Adjust Nozzle_Diameter (0.1–5.0 mm) and Layer_Aspect_Ratio (0.1–1.0) live on Printed_Mesh to preview standard FDM or oversized sculptural/clay-style extrusions.

Project Structure

CoreXY_3D_Printer.FCStd — Parametric FreeCAD master assembly

export_for_blender.py — Exports rigid sub-assemblies into blender_export/ (.glb + export_manifest.json)

blender_export/ — Ready-to-import .glb meshes and alignment manifest

gcode_animate.py — Blender scene builder, rig hierarchy, G-code animator, Geometry Nodes, and Eevee setup

gcode_parser.py — G-code parser supporting M82/M83, G2/G3 arc subdivision, and auto-centering

corexy_blender.ini — PrusaSlicer CLI config (250×250 centered bed, M82, no arcs)

make_twisted_star.py — Generates a sculptural twisted star .stl + .gcode and runs Blender

test_spiral_vase.gcode, twisted_star.gcode, curved_iga_test.gcode — Sample toolpaths

Quick Start

1. Generate a Sample Print & Animation

python3 make_twisted_star.py


2. Run Blender with Any G-Code File

blender --background --python gcode_animate.py -- test_spiral_vase.gcode


3. Slice Your Own STL with PrusaSlicer (Flatpak)

flatpak run com.prusa3d.PrusaSlicer \
  --load corexy_blender.ini \
  --export-gcode \
  --output my_part.gcode \
  my_part.stl


Requirements

Blender 4.0+ (tested on 4.0.2)

FreeCAD (only needed if modifying CoreXY_3D_Printer.FCStd or re-exporting .glbs)

PrusaSlicer (optional, for slicing custom .stl files)

License

MIT

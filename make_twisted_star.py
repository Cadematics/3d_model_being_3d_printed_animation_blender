import math
import subprocess
from pathlib import Path

OUT_GCODE = Path(__file__).parent / "twisted_star.gcode"

# Geometry parameters (mm)
layers = 80
layer_height = 0.5          # Chunky 0.5 mm layers for dramatic look
pts_per_layer = 96
base_radius = 22.0
flute_amp = 4.5             # Depth of the star lobes
lobes = 6                   # 6-point sculptural star
twist_per_layer = math.radians(2.5)
filament_per_mm = 0.045     # Standard E ratio

lines = [
    "; Twisted 6-Lobe Sculptural Star Vase (blender-ready)",
    "G21 ; millimeters",
    "G90 ; absolute positioning",
    "M82 ; absolute extrusion",
    "G92 E0",
]

cum_e = 0.0
prev_x = prev_y = None

for layer in range(layers):
    z = (layer + 1) * layer_height
    # Subtle hourglass waist profile
    waist = 1.0 - 0.18 * math.sin(math.pi * layer / (layers - 1))
    twist = layer * twist_per_layer

    for i in range(pts_per_layer):
        t = i / pts_per_layer
        theta = 2.0 * math.pi * t
        r = waist * (base_radius + flute_amp * math.cos(lobes * (theta + twist)))
        x = r * math.cos(theta)
        y = r * math.sin(theta)
        z_cur = z + t * layer_height  # Continuous spiral

        if prev_x is None:
            lines.append(f"G0 X{x:.4f} Y{y:.4f} Z{z_cur:.4f} F6000")
        else:
            dist = math.hypot(x - prev_x, y - prev_y)
            cum_e += dist * filament_per_mm
            lines.append(f"G1 X{x:.4f} Y{y:.4f} Z{z_cur:.4f} E{cum_e:.5f} F2400")

        prev_x, prev_y = x, y

OUT_GCODE.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"Generated {OUT_GCODE.name} | {layers} layers | Max Z: {layers * layer_height:.2f} mm | Cum E: {cum_e:.2f} mm")

# Run Blender animation pipeline immediately
subprocess.run([
    "blender", "--background",
    "--python", "gcode_animate.py",
    "--", str(OUT_GCODE),
], check=True)
print("Done! Open CoreXY_3D_Printer.blend to inspect.")


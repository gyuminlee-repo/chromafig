"""Draws src-tauri/icons/icon-source.png, the source of the app icon set.

Regenerate the set with:
    .venv/bin/python src-tauri/icons/make_icon.py
    npx tauri icon src-tauri/icons/icon-source.png -o <tmp> then copy the desktop files
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import numpy as np
from matplotlib.figure import Figure
from matplotlib.patches import FancyBboxPatch

OUT = Path(__file__).with_name("icon-source.png")

fig = Figure(figsize=(10.24, 10.24), dpi=100)
fig.patch.set_alpha(0)
ax = fig.add_axes((0, 0, 1, 1))
ax.set_xlim(0, 1)
ax.set_ylim(0, 1)
ax.axis("off")
ax.add_patch(
    FancyBboxPatch(
        (0.06, 0.06),
        0.88,
        0.88,
        boxstyle="round,pad=0,rounding_size=0.18",
        facecolor="#1f3a5f",
        edgecolor="none",
    )
)

x = np.linspace(0.14, 0.86, 800)


def peak(c, h, w):
    return h * np.exp(-0.5 * ((x - c) / w) ** 2)


base = 0.24
y = base + peak(0.30, 0.18, 0.018) + peak(0.50, 0.52, 0.030) + peak(0.70, 0.28, 0.022)
ax.fill_between(x, base, y, color="#f2a541", alpha=0.35, linewidth=0)
ax.plot(
    x, y, color="#f2a541", linewidth=26, solid_capstyle="round", solid_joinstyle="round"
)
ax.plot(
    [0.14, 0.86],
    [base - 0.035, base - 0.035],
    color="#e8eef5",
    linewidth=14,
    solid_capstyle="round",
)
fig.savefig(OUT, transparent=True)
print(OUT)

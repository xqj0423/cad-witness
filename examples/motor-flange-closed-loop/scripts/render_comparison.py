"""Optional comparison image renderer from real STEP geometry and CAD Witness reports.

Demo-only optional dependencies: build123d, matplotlib, numpy, vtk.
Produces two PNG figures in --artifacts-dir (default: ../artifacts):
  1. comparison_isometric.png - Clean side-by-side 3D shaded renders (no callouts).
  2. comparison_overview.png  - Engineering inspection sheet with top overlay,
     zoomed H2 detail, and before/after CAD Witness five-check scorecard.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import build123d as bd
import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np

DEMO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPEC_PATH = DEMO_ROOT / "specs" / "motor_flange_100x15_6x8_pcd80.spec.json"
DEFAULT_ARTIFACTS_DIR = DEMO_ROOT / "artifacts"


def extract_cylinders(shape: bd.Shape) -> tuple[tuple[float, float, float], list[tuple[float, float, float]]]:
    """Read real outer cylinder and inner hole cylinders from an imported STEP B-Rep."""
    outer = None
    holes: list[tuple[float, float, float]] = []
    seen: list[tuple[float, float, float]] = []
    for face in shape.faces():
        if face.geom_type != bd.GeomType.CYLINDER:
            continue
        radius = float(face.radius)
        pos = face.axis_of_rotation.position
        cx, cy = float(pos.X), float(pos.Y)
        key = (cx, cy, radius)
        if any(math.hypot(cx - s[0], cy - s[1]) < 1e-4 and abs(radius - s[2]) < 1e-4 for s in seen):
            continue
        seen.append(key)
        if radius > 20.0:
            outer = key
        else:
            holes.append(key)
    if outer is None:
        raise RuntimeError("Could not find outer cylinder in STEP shape")
    return outer, holes


def render_step_vtk_image(
    step_path: Path,
    *,
    width: int = 1200,
    height: int = 900,
    elev_deg: float = 38.0,
    azim_deg: float = -42.0,
    bg_rgb: tuple[float, float, float] = (0.9725, 0.9804, 0.9882),
    part_rgb: tuple[float, float, float] = (0.64, 0.71, 0.79),
) -> np.ndarray:
    """Render an exact STEP B-Rep offscreen using VTK with true Z-buffering and crisp edges."""
    import vtk
    from vtk.util.numpy_support import vtk_to_numpy

    shape = bd.import_step(str(step_path))
    verts, tris = shape.tessellate(0.03, 0.06)

    pts = vtk.vtkPoints()
    for p in verts:
        pts.InsertNextPoint(float(p.X), float(p.Y), float(p.Z))

    cells = vtk.vtkCellArray()
    for i0, i1, i2 in tris:
        tri = vtk.vtkTriangle()
        tri.GetPointIds().SetId(0, int(i0))
        tri.GetPointIds().SetId(1, int(i1))
        tri.GetPointIds().SetId(2, int(i2))
        cells.InsertNextCell(tri)

    poly = vtk.vtkPolyData()
    poly.SetPoints(pts)
    poly.SetPolys(cells)

    normals = vtk.vtkPolyDataNormals()
    normals.SetInputData(poly)
    normals.SetFeatureAngle(35.0)
    normals.SplittingOn()
    normals.ComputePointNormalsOn()
    normals.Update()

    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputConnection(normals.GetOutputPort())

    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    prop = actor.GetProperty()
    prop.SetColor(*part_rgb)
    prop.SetAmbient(0.28)
    prop.SetDiffuse(0.66)
    prop.SetSpecular(0.32)
    prop.SetSpecularPower(26.0)
    prop.SetInterpolationToPhong()

    edge_pts = vtk.vtkPoints()
    edge_lines = vtk.vtkCellArray()
    for edge in shape.edges():
        if edge.geom_type == bd.GeomType.CIRCLE:
            sampled = edge.positions(np.linspace(0.0, 1.0, 129))
            start_idx = edge_pts.GetNumberOfPoints()
            for p in sampled:
                edge_pts.InsertNextPoint(float(p.X), float(p.Y), float(p.Z))
            line = vtk.vtkPolyLine()
            line.GetPointIds().SetNumberOfIds(len(sampled))
            for k in range(len(sampled)):
                line.GetPointIds().SetId(k, start_idx + k)
            edge_lines.InsertNextCell(line)

    edge_poly = vtk.vtkPolyData()
    edge_poly.SetPoints(edge_pts)
    edge_poly.SetLines(edge_lines)
    edge_mapper = vtk.vtkPolyDataMapper()
    edge_mapper.SetInputData(edge_poly)
    edge_mapper.SetResolveCoincidentTopologyToPolygonOffset()
    edge_mapper.SetRelativeCoincidentTopologyPolygonOffsetParameters(-1.0, -1.0)
    edge_actor = vtk.vtkActor()
    edge_actor.SetMapper(edge_mapper)
    edge_actor.GetProperty().SetColor(0.14, 0.20, 0.28)
    edge_actor.GetProperty().SetLineWidth(1.8)

    renderer = vtk.vtkRenderer()
    renderer.SetBackground(*bg_rgb)
    renderer.AddActor(actor)
    renderer.AddActor(edge_actor)

    for pos, color, intensity in (
        ((160.0, -190.0, 240.0), (1.0, 1.0, 1.0), 0.90),
        ((-200.0, 130.0, 140.0), (0.86, 0.92, 1.0), 0.42),
        ((0.0, 220.0, -80.0), (1.0, 1.0, 1.0), 0.20),
    ):
        light = vtk.vtkLight()
        light.SetPosition(*pos)
        light.SetFocalPoint(0.0, 0.0, 7.5)
        light.SetColor(*color)
        light.SetIntensity(intensity)
        renderer.AddLight(light)

    cam = renderer.GetActiveCamera()
    dist = 205.0
    elev = math.radians(elev_deg)
    azim = math.radians(azim_deg)
    cx = dist * math.cos(elev) * math.cos(azim)
    cy = dist * math.cos(elev) * math.sin(azim)
    cz = 7.5 + dist * math.sin(elev)
    cam.SetPosition(cx, cy, cz)
    cam.SetFocalPoint(0.0, 0.0, 7.5)
    cam.SetViewUp(0.0, 0.0, 1.0)
    cam.SetViewAngle(38.0)
    renderer.ResetCameraClippingRange()

    rw = vtk.vtkRenderWindow()
    rw.SetOffScreenRendering(1)
    rw.SetSize(width, height)
    rw.SetMultiSamples(4)
    rw.AddRenderer(renderer)
    rw.Render()

    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(rw)
    w2i.SetInputBufferTypeToRGB()
    w2i.ReadFrontBufferOff()
    w2i.Update()

    img = w2i.GetOutput()
    w, h, _ = img.GetDimensions()
    arr = vtk_to_numpy(img.GetPointData().GetScalars()).reshape(h, w, 3)
    return np.flipud(arr)


def build_isometric_comparison(
    def_shape_path: Path,
    fix_shape_path: Path,
    def_report: dict,
    fix_report: dict,
    out_path: Path,
) -> None:
    """Create side-by-side clean 3D render without error markers."""
    img_def = render_step_vtk_image(def_shape_path)
    img_fix = render_step_vtk_image(fix_shape_path)
    version = def_report.get("tool_version", "")

    fig = plt.figure(figsize=(13.6, 6.4), dpi=180, facecolor="#F8FAFC")
    fig.suptitle(
        "Motor Mounting Flange (OD 100 x 15 mm, 6x Ø8 on PCD 80) — Raw 3D Views Without Overlays",
        fontsize=13.5,
        fontweight="bold",
        color="#0F172A",
        y=0.955,
    )
    fig.text(
        0.5,
        0.898,
        (
            "Can you spot the 2.00 mm radial shift on one hole by eye alone?  |  "
            f"CAD Witness v{version} checks the exact B-Rep STEP geometry."
        ),
        ha="center",
        fontsize=9.6,
        color="#475569",
    )

    fig.text(
        0.26,
        0.825,
        "Defective STEP  (01_flange_defective.step)",
        ha="center",
        fontsize=11.0,
        fontweight="bold",
        color="#1E293B",
    )
    fig.text(
        0.74,
        0.825,
        "Rebuilt STEP  (02_flange_fixed.step)",
        ha="center",
        fontsize=11.0,
        fontweight="bold",
        color="#1E293B",
    )

    ax1 = fig.add_subplot(1, 2, 1, facecolor="#F8FAFC")
    ax1.imshow(img_def)
    ax1.set_axis_off()

    ax2 = fig.add_subplot(1, 2, 2, facecolor="#F8FAFC")
    ax2.imshow(img_fix)
    ax2.set_axis_off()

    h2_before = next(it for it in def_report["checks"]["hole_positions"]["holes"] if it["hole_id"] == "H2")
    h2_after = next(it for it in fix_report["checks"]["hole_positions"]["holes"] if it["hole_id"] == "H2")
    fig.text(
        0.26,
        0.075,
        f"CAD Witness Verdict: {def_report['verdict']} (exit {def_report['exit_code']})\n"
        f"H2 radial delta = {h2_before['radial_delta_mm']:.3f} mm  (tol ±{h2_before['position_tolerance_mm']:.3f} mm)",
        ha="center",
        va="center",
        fontsize=9.1,
        fontweight="bold",
        color="#991B1B",
        linespacing=1.4,
        bbox=dict(boxstyle="round,pad=0.5", facecolor="#FEE2E2", edgecolor="#DC2626", linewidth=1.2),
    )
    fig.text(
        0.74,
        0.075,
        f"CAD Witness Verdict: {fix_report['verdict']} (exit {fix_report['exit_code']})\n"
        f"All 5 checks PASS  (H2 radial delta = {h2_after['radial_delta_mm']:.2e} mm)",
        ha="center",
        va="center",
        fontsize=9.1,
        fontweight="bold",
        color="#166534",
        linespacing=1.4,
        bbox=dict(boxstyle="round,pad=0.5", facecolor="#DCFCE7", edgecolor="#16A34A", linewidth=1.2),
    )

    plt.subplots_adjust(left=0.02, right=0.98, top=0.80, bottom=0.14, wspace=0.03)
    fig.savefig(out_path, dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)


def build_overview_comparison(
    spec: dict,
    def_step: Path,
    fix_step: Path,
    def_report: dict,
    fix_report: dict,
    out_path: Path,
) -> None:
    """Create engineering inspection sheet with top overlay, H2 zoom, and scorecard."""
    def_outer, def_holes = extract_cylinders(bd.import_step(str(def_step)))
    _, fix_holes = extract_cylinders(bd.import_step(str(fix_step)))
    version = def_report.get("tool_version", "")

    fig = plt.figure(figsize=(15.2, 6.7), dpi=180, facecolor="#F8FAFC")
    gs = fig.add_gridspec(
        1,
        3,
        width_ratios=[1.15, 1.0, 1.12],
        left=0.045,
        right=0.975,
        top=0.825,
        bottom=0.19,
        wspace=0.26,
    )

    fig.suptitle(
        f"CAD Witness v{version} — Motor Mounting Flange Closed-Loop Verification Report",
        fontsize=14.5,
        fontweight="bold",
        color="#0F172A",
        y=0.95,
    )
    fig.text(
        0.5,
        0.895,
        (
            "Independent Spec: OD 100 mm | T 15 mm | 6x Ø8 mm through holes on PCD 80 mm | "
            "Tolerance ±0.100 mm  (spec SHA-256 unchanged)"
        ),
        ha="center",
        fontsize=9.6,
        color="#475569",
    )

    ax_top = fig.add_subplot(gs[0, 0], facecolor="#FFFFFF")
    ax_top.set_aspect("equal")
    ax_top.set_title(
        "A. Top View Overlay (Real STEP Geometry)",
        fontsize=11.0,
        fontweight="bold",
        color="#0F172A",
        pad=10,
    )

    od_r = def_outer[2]
    ax_top.add_patch(
        mpatches.Circle(
            (def_outer[0], def_outer[1]),
            od_r,
            facecolor="#E2E8F0",
            edgecolor="#1E293B",
            linewidth=1.6,
            zorder=1,
        )
    )
    ax_top.add_patch(
        mpatches.Circle(
            (0.0, 0.0),
            40.0,
            facecolor="none",
            edgecolor="#64748B",
            linestyle="--",
            linewidth=1.0,
            zorder=2,
            label="Nominal PCD Ø80",
        )
    )
    ax_top.axhline(0, color="#94A3B8", linestyle=":", linewidth=0.8, zorder=1)
    ax_top.axvline(0, color="#94A3B8", linestyle=":", linewidth=0.8, zorder=1)

    for h in spec["holes"]:
        hx, hy = h["x_mm"], h["y_mm"]
        ang = math.atan2(hy, hx)
        lx, ly = (40.0 - 11.5) * math.cos(ang), (40.0 - 11.5) * math.sin(ang)
        ax_top.text(
            lx,
            ly,
            h["id"],
            ha="center",
            va="center",
            fontsize=8.8,
            fontweight="bold",
            color="#334155",
            zorder=6,
        )

    for i, (cx, cy, r) in enumerate(def_holes):
        ax_top.add_patch(
            mpatches.Circle(
                (cx, cy),
                r,
                facecolor="none",
                edgecolor="#DC2626",
                linewidth=1.8,
                linestyle="-",
                zorder=4,
                label="Defective STEP" if i == 0 else None,
            )
        )

    for i, (cx, cy, r) in enumerate(fix_holes):
        ax_top.add_patch(
            mpatches.Circle(
                (cx, cy),
                r,
                facecolor="#BBF7D0",
                edgecolor="#16A34A",
                linewidth=1.5,
                alpha=0.85,
                zorder=3,
                label="Rebuilt STEP" if i == 0 else None,
            )
        )

    h2_spec = next(h for h in spec["holes"] if h["id"] == "H2")
    hx, hy = h2_spec["x_mm"], h2_spec["y_mm"]
    rect = mpatches.Rectangle(
        (hx - 7.5, hy - 7.5),
        16.5,
        16.5,
        fill=False,
        edgecolor="#D97706",
        linewidth=1.6,
        linestyle="--",
        zorder=7,
    )
    ax_top.add_patch(rect)
    ax_top.text(hx + 9.8, hy + 5.0, "Zoom B", fontsize=8.2, fontweight="bold", color="#B45309")

    ax_top.set_xlim(-60, 60)
    ax_top.set_ylim(-60, 60)
    ax_top.set_xlabel("X (mm)", fontsize=9.2, color="#334155")
    ax_top.set_ylabel("Y (mm)", fontsize=9.2, color="#334155")
    ax_top.tick_params(labelsize=8.2, colors="#475569")
    ax_top.legend(loc="upper center", bbox_to_anchor=(0.5, -0.145), ncol=3, fontsize=7.8, frameon=False)
    for sp in ax_top.spines.values():
        sp.set_color("#CBD5E1")

    ax_zoom = fig.add_subplot(gs[0, 1], facecolor="#FFFFFF")
    ax_zoom.set_aspect("equal")
    ax_zoom.set_title(
        "B. Zoom on H2 (Radial Shift = +2.000 mm)",
        fontsize=11.0,
        fontweight="bold",
        color="#991B1B",
        pad=10,
    )

    h2_def = min(def_holes, key=lambda c: math.hypot(c[0] - (hx + 1.0), c[1] - (hy + math.sqrt(3))))
    h2_fix = min(fix_holes, key=lambda c: math.hypot(c[0] - hx, c[1] - hy))

    thetas = np.linspace(math.radians(40), math.radians(80), 80)
    ax_zoom.plot(
        40.0 * np.cos(thetas),
        40.0 * np.sin(thetas),
        color="#64748B",
        linestyle="--",
        linewidth=1.1,
        label="PCD R=40.0 mm",
    )
    ax_zoom.plot(
        42.0 * np.cos(thetas),
        42.0 * np.sin(thetas),
        color="#FCA5A5",
        linestyle=":",
        linewidth=1.1,
        label="R=42.0 mm",
    )
    ax_zoom.plot(50.0 * np.cos(thetas), 50.0 * np.sin(thetas), color="#334155", linewidth=1.8)

    ax_zoom.add_patch(
        mpatches.Circle(
            (hx, hy),
            0.1,
            facecolor="#16A34A",
            edgecolor="#14532D",
            linewidth=1.0,
            zorder=6,
            label="±0.100 mm tol zone",
        )
    )
    ax_zoom.add_patch(
        mpatches.Circle(
            (h2_fix[0], h2_fix[1]),
            h2_fix[2],
            facecolor="#DCFCE7",
            edgecolor="#16A34A",
            linewidth=1.8,
            alpha=0.8,
            zorder=3,
            label="Rebuilt H2 (PASS)",
        )
    )
    ax_zoom.plot(h2_fix[0], h2_fix[1], marker="+", markersize=9, color="#15803D", markeredgewidth=1.8, zorder=7)

    ax_zoom.add_patch(
        mpatches.Circle(
            (h2_def[0], h2_def[1]),
            h2_def[2],
            facecolor="#FEE2E2",
            edgecolor="#DC2626",
            linewidth=2.0,
            alpha=0.55,
            zorder=4,
            label="Defective H2 (FAIL)",
        )
    )
    ax_zoom.plot(h2_def[0], h2_def[1], marker="x", markersize=8, color="#B91C1C", markeredgewidth=2.0, zorder=7)

    ax_zoom.annotate(
        "",
        xy=(h2_def[0], h2_def[1]),
        xytext=(hx, hy),
        arrowprops=dict(arrowstyle="-|>", color="#B91C1C", lw=2.0, mutation_scale=13),
        zorder=8,
    )
    ax_zoom.text(
        hx - 0.1,
        hy + 2.45,
        "2.000 mm\n(20x tol!)",
        fontsize=8.3,
        fontweight="bold",
        color="#991B1B",
        ha="right",
        bbox=dict(boxstyle="round,pad=0.22", facecolor="#FEF2F2", edgecolor="#DC2626", lw=0.8),
        zorder=9,
    )

    ax_zoom.set_xlim(hx - 6.6, hx + 7.6)
    ax_zoom.set_ylim(hy - 6.0, hy + 8.2)
    ax_zoom.set_xlabel("X (mm)", fontsize=9.2, color="#334155")
    ax_zoom.set_ylabel("Y (mm)", fontsize=9.2, color="#334155")
    ax_zoom.tick_params(labelsize=8.2, colors="#475569")
    ax_zoom.grid(True, linestyle=":", color="#E2E8F0", linewidth=0.7)
    ax_zoom.legend(loc="upper center", bbox_to_anchor=(0.5, -0.145), ncol=2, fontsize=7.5, frameon=False)
    for sp in ax_zoom.spines.values():
        sp.set_color("#CBD5E1")

    ax_card = fig.add_subplot(gs[0, 2], facecolor="#FFFFFF")
    ax_card.set_xlim(0, 1)
    ax_card.set_ylim(0, 1)
    ax_card.set_axis_off()
    ax_card.set_title(
        f"C. CAD Witness v{version} Check Results",
        fontsize=11.0,
        fontweight="bold",
        color="#0F172A",
        pad=10,
    )

    ax_card.add_patch(
        mpatches.FancyBboxPatch(
            (0.0, 0.0),
            1.0,
            1.0,
            boxstyle="round,pad=0.01,rounding_size=0.02",
            facecolor="#FFFFFF",
            edgecolor="#CBD5E1",
            linewidth=1.2,
            clip_on=False,
        )
    )

    headers = [("Check", 0.04, "left"), ("Before", 0.56, "center"), ("After", 0.81, "center")]
    ax_card.add_patch(mpatches.Rectangle((0.01, 0.88), 0.98, 0.10, facecolor="#F1F5F9", edgecolor="none"))
    for text, xp, ha in headers:
        ax_card.text(xp, 0.93, text, ha=ha, va="center", fontsize=9.0, fontweight="bold", color="#1E293B")

    rows = [
        ("dimensions", "OD 100 / T 15 / CXY"),
        ("hole_positions", "6 holes, ±0.100 mm"),
        ("hole_diameters", "6x Ø8, ±0.100 mm"),
        ("topology", "1 solid, closed shell"),
        ("solid_validity", "OCCT valid, vol > 0"),
    ]

    for idx, (key, subtitle) in enumerate(rows):
        y_top = 0.86 - idx * 0.118
        if idx % 2 == 1:
            ax_card.add_patch(
                mpatches.Rectangle((0.01, y_top - 0.10), 0.98, 0.108, facecolor="#F8FAFC", edgecolor="none")
            )
        st_b = def_report["checks"][key]["status"].upper()
        st_a = fix_report["checks"][key]["status"].upper()

        ax_card.text(0.04, y_top - 0.028, key, ha="left", va="center", fontsize=8.8, fontweight="bold", color="#0F172A")
        ax_card.text(0.04, y_top - 0.068, subtitle, ha="left", va="center", fontsize=7.5, color="#64748B")

        for xp, st in ((0.56, st_b), (0.81, st_a)):
            is_pass = st == "PASS"
            fc = "#DCFCE7" if is_pass else "#FEE2E2"
            ec = "#16A34A" if is_pass else "#DC2626"
            tc = "#166534" if is_pass else "#991B1B"
            ax_card.text(
                xp,
                y_top - 0.046,
                st,
                ha="center",
                va="center",
                fontsize=8.2,
                fontweight="bold",
                color=tc,
                bbox=dict(boxstyle="round,pad=0.28", facecolor=fc, edgecolor=ec, lw=1.0),
            )

    h2_before = next(it for it in def_report["checks"]["hole_positions"]["holes"] if it["hole_id"] == "H2")
    h2_after = next(it for it in fix_report["checks"]["hole_positions"]["holes"] if it["hole_id"] == "H2")
    ax_card.add_patch(
        mpatches.FancyBboxPatch(
            (0.04, 0.05),
            0.92,
            0.215,
            boxstyle="round,pad=0.015,rounding_size=0.02",
            facecolor="#F8FAFC",
            edgecolor="#CBD5E1",
            linewidth=1.0,
        )
    )
    evidence = (
        "Hole H2 Position Evidence (Nominal: 20.000, 34.641 mm)\n"
        f"• Before: ({h2_before['actual_xy_mm'][0]:.4f}, {h2_before['actual_xy_mm'][1]:.4f}) mm\n"
        f"   Radial delta = {h2_before['radial_delta_mm']:.4f} mm  "
        f"[FAIL, tol ±{h2_before['position_tolerance_mm']:.3f}]\n"
        f"• After:  ({h2_after['actual_xy_mm'][0]:.4f}, {h2_after['actual_xy_mm'][1]:.4f}) mm\n"
        f"   Radial delta = {h2_after['radial_delta_mm']:.2e} mm  "
        f"[PASS, tol ±{h2_after['position_tolerance_mm']:.3f}]\n"
        f"Overall: {def_report['verdict']} (exit {def_report['exit_code']})  →  "
        f"{fix_report['verdict']} (exit {fix_report['exit_code']})"
    )
    ax_card.text(
        0.065,
        0.158,
        evidence,
        ha="left",
        va="center",
        fontsize=7.65,
        family="monospace",
        color="#0F172A",
        linespacing=1.42,
    )

    fig.savefig(out_path, dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render comparison PNGs from real flange STEP files and reports.")
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC_PATH)
    parser.add_argument("--artifacts-dir", type=Path, default=DEFAULT_ARTIFACTS_DIR)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    artifacts = args.artifacts_dir.resolve()
    spec = json.loads(args.spec.resolve().read_text(encoding="utf-8"))
    def_step = artifacts / "01_flange_defective.step"
    fix_step = artifacts / "02_flange_fixed.step"
    def_report = json.loads((artifacts / "01_report_defective.json").read_text(encoding="utf-8"))
    fix_report = json.loads((artifacts / "02_report_fixed.json").read_text(encoding="utf-8"))
    out_iso = artifacts / "comparison_isometric.png"
    out_overview = artifacts / "comparison_overview.png"

    build_isometric_comparison(def_step, fix_step, def_report, fix_report, out_iso)
    build_overview_comparison(spec, def_step, fix_step, def_report, fix_report, out_overview)
    print(f"Saved: {out_iso.name}")
    print(f"Saved: {out_overview.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

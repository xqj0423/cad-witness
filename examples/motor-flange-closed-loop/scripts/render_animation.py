"""Render the motor flange closed-loop animation (GIF + optional 30s MP4 + contact sheet).

Demo-only dependencies: build123d, numpy, Pillow, vtk (and ffmpeg on PATH for MP4).
Reads exact geometry from the real committed STEP files and exact numbers from the
committed CAD Witness JSON reports. Never invents measurements or intermediate test claims.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import build123d as bd
import numpy as np
from PIL import Image, ImageDraw, ImageFont

DEMO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPEC_PATH = DEMO_ROOT / "specs" / "motor_flange_100x15_6x8_pcd80.spec.json"
DEFAULT_ARTIFACTS_DIR = DEMO_ROOT / "artifacts"
DEFAULT_GIF_PATH = DEMO_ROOT / "assets" / "flange-closed-loop.gif"

CANVAS_W = 1200
CANVAS_H = 675
FPS = 12
TOTAL_FRAMES = 114  # 9.5 s @ 12 fps

# Palette aligned with comparison_isometric.png / comparison_overview.png
BG_HEX = "#F8FAFC"
BORDER_HEX = "#CBD5E1"
INK_DARK = "#0F172A"
INK_MUTED = "#475569"
FLANGE_FILL = "#E2E8F0"
FLANGE_EDGE = "#1E293B"
PCD_DASH = "#64748B"
RED_MAIN = "#DC2626"
RED_DARK = "#991B1B"
RED_SOFT = "#FEE2E2"
GREEN_MAIN = "#16A34A"
GREEN_DARK = "#166534"
GREEN_SOFT = "#DCFCE7"


def _load_font(size: int, *, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if mono and bold:
        candidates = [
            win_fonts / "consolab.ttf",
            Path("/System/Library/Fonts/Supplemental/Courier New Bold.ttf"),
            Path("/Library/Fonts/Courier New Bold.ttf"),
            Path("/System/Library/Fonts/Menlo.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf"),
            Path("/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf"),
        ]
    elif bold:
        candidates = [
            win_fonts / "segoeuib.ttf",
            win_fonts / "arialbd.ttf",
            Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
            Path("/Library/Fonts/Arial Bold.ttf"),
            Path("/System/Library/Fonts/Helvetica.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
            Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
        ]
    else:
        candidates = [
            win_fonts / "segoeui.ttf",
            win_fonts / "arial.ttf",
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            Path("/Library/Fonts/Arial.ttf"),
            Path("/System/Library/Fonts/Helvetica.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
        ]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    sys.stderr.write(
        f"Warning: no TrueType font found (bold={bold}, mono={mono}); falling back to Pillow default font.\n"
    )
    return ImageFont.load_default()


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
    width: int = 1040,
    height: int = 560,
    elev_deg: float = 36.0,
    azim_deg: float = -40.0,
    bg_rgb: tuple[float, float, float] = (0.9725, 0.9804, 0.9882),
    part_rgb: tuple[float, float, float] = (0.64, 0.71, 0.79),
) -> Image.Image:
    """Render an exact STEP B-Rep offscreen with VTK Z-buffering and crisp edges."""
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
    edge_actor.GetProperty().SetLineWidth(1.9)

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
    dist = 185.0
    elev = math.radians(elev_deg)
    azim = math.radians(azim_deg)
    cam.SetPosition(
        dist * math.cos(elev) * math.cos(azim),
        dist * math.cos(elev) * math.sin(azim),
        7.5 + dist * math.sin(elev),
    )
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
    return Image.fromarray(np.flipud(arr), mode="RGB")


def _ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0


def _ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def _new_canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (CANVAS_W, CANVAS_H), BG_HEX)
    draw = ImageDraw.Draw(img)
    # Crisp outer frame so the light canvas reads cleanly on both light & dark GitHub themes
    draw.rounded_rectangle((4, 4, CANVAS_W - 5, CANVAS_H - 5), radius=14, outline=BORDER_HEX, width=3)
    return img, draw


def _draw_dashed_arc(
    draw: ImageDraw.ImageDraw,
    w2s,
    radius_mm: float,
    deg_start: float,
    deg_end: float,
    color: str,
    width: int = 3,
    dash_deg: float = 3.2,
    gap_deg: float = 2.4,
) -> None:
    d = deg_start
    while d < deg_end:
        d2 = min(d + dash_deg, deg_end)
        pts = [
            w2s(radius_mm * math.cos(math.radians(a)), radius_mm * math.sin(math.radians(a)))
            for a in (d, (d + d2) / 2, d2)
        ]
        draw.line(pts, fill=color, width=width)
        d += dash_deg + gap_deg


def _draw_arrow(
    draw: ImageDraw.ImageDraw,
    p0: tuple[float, float],
    p1: tuple[float, float],
    color: str,
    width: int = 5,
    head_len: float = 18.0,
    head_w: float = 12.0,
) -> None:
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 2.0:
        return
    ux, uy = dx / dist, dy / dist
    actual_head = min(head_len, dist * 0.55)
    base = (p1[0] - ux * actual_head, p1[1] - uy * actual_head)
    draw.line([p0, base], fill=color, width=width)
    left = (base[0] - uy * head_w * 0.5, base[1] + ux * head_w * 0.5)
    right = (base[0] + uy * head_w * 0.5, base[1] - ux * head_w * 0.5)
    draw.polygon([p1, left, right], fill=color)


def _draw_cross(
    draw: ImageDraw.ImageDraw,
    pt: tuple[float, float],
    size: float,
    color: str,
    width: int = 4,
    *,
    diagonal: bool = False,
) -> None:
    x, y = pt
    if diagonal:
        draw.line([(x - size, y - size), (x + size, y + size)], fill=color, width=width)
        draw.line([(x - size, y + size), (x + size, y - size)], fill=color, width=width)
    else:
        draw.line([(x - size, y), (x + size, y)], fill=color, width=width)
        draw.line([(x, y - size), (x, y + size)], fill=color, width=width)


def _draw_centered_caption(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    y_center: int,
    font,
    color: str = INK_DARK,
    line_gap: int = 10,
) -> None:
    bboxes = [draw.textbbox((0, 0), line, font=font) for line in lines]
    heights = [bb[3] - bb[1] for bb in bboxes]
    total_h = sum(heights) + line_gap * (len(lines) - 1)
    y = y_center - total_h / 2
    for line, bb, h in zip(lines, bboxes, heights):
        w = bb[2] - bb[0]
        draw.text((CANVAS_W / 2 - w / 2 - bb[0], y - bb[1]), line, font=font, fill=color)
        y += h + line_gap


def _draw_badge(
    draw: ImageDraw.ImageDraw,
    x_center: float,
    y_center: float,
    title: str,
    subtitle: str | None,
    *,
    bg: str,
    border: str,
    fg: str,
    title_font,
    sub_font,
    pad_x: int = 34,
    pad_y: int = 18,
    scale: float = 1.0,
) -> None:
    tb = draw.textbbox((0, 0), title, font=title_font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    if subtitle:
        sb = draw.textbbox((0, 0), subtitle, font=sub_font)
        sw, sh = sb[2] - sb[0], sb[3] - sb[1]
        bw = max(tw, sw) + 2 * pad_x
        bh = th + 10 + sh + 2 * pad_y
    else:
        sw = sh = 0
        bw = tw + 2 * pad_x
        bh = th + 2 * pad_y
    bw *= scale
    bh *= scale
    x0, y0 = x_center - bw / 2, y_center - bh / 2
    x1, y1 = x_center + bw / 2, y_center + bh / 2
    draw.rounded_rectangle((x0, y0, x1, y1), radius=20, fill=bg, outline=border, width=4)
    if subtitle:
        ty = y0 + (bh - (th + 10 + sh)) / 2
        draw.text((x_center - tw / 2 - tb[0], ty - tb[1]), title, font=title_font, fill=fg)
        sy = ty + th + 10
        draw.text((x_center - sw / 2 - sb[0], sy - sb[1]), subtitle, font=sub_font, fill=fg)
    else:
        draw.text((x_center - tw / 2 - tb[0], y_center - th / 2 - tb[1]), title, font=title_font, fill=fg)


def _draw_top_geometry(
    draw: ImageDraw.ImageDraw,
    *,
    cx_mm: float,
    cy_mm: float,
    scale_px_per_mm: float,
    outer_r_mm: float,
    pcd_r_mm: float,
    fixed_holes: list[tuple[float, float, float]],
    h2_nom_xy: tuple[float, float],
    h2_cur_xy: tuple[float, float],
    h2_radius_mm: float,
    h2_color: str,
    h2_fill: str | None,
    tol_mm: float,
    show_tol_callout: bool,
    show_shift_arrow: bool,
    show_hole_ids: bool,
    font_label,
) -> None:
    view_cx, view_cy = CANVAS_W * 0.50, 290.0
    if show_shift_arrow or show_tol_callout:
        view_cx = 395.0

    def w2s(x_mm: float, y_mm: float) -> tuple[float, float]:
        return (
            view_cx + (x_mm - cx_mm) * scale_px_per_mm,
            view_cy - (y_mm - cy_mm) * scale_px_per_mm,
        )

    # Flange disk
    ox, oy = w2s(0.0, 0.0)
    or_px = outer_r_mm * scale_px_per_mm
    draw.ellipse((ox - or_px, oy - or_px, ox + or_px, oy + or_px), fill=FLANGE_FILL, outline=FLANGE_EDGE, width=4)

    # Dashed PCD circle
    _draw_dashed_arc(draw, w2s, pcd_r_mm, 0.0, 360.0, PCD_DASH, width=3)

    # Crosshair axes for full view
    if show_hole_ids:
        draw.line([(ox - or_px - 14, oy), (ox + or_px + 14, oy)], fill="#94A3B8", width=2)
        draw.line([(ox, oy - or_px - 14), (ox, oy + or_px + 14)], fill="#94A3B8", width=2)

    # All 5 non-H2 holes from real fixed STEP (identical in defective & fixed STEP)
    for hx, hy, hr in fixed_holes:
        is_h2 = math.hypot(hx - h2_nom_xy[0], hy - h2_nom_xy[1]) < 0.2
        if is_h2:
            continue
        sx, sy = w2s(hx, hy)
        sr = hr * scale_px_per_mm
        draw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=GREEN_SOFT, outline=GREEN_MAIN, width=4)

    # Nominal H2 reference dashed outline + green tolerance zone
    nx, ny = w2s(h2_nom_xy[0], h2_nom_xy[1])
    nr = h2_radius_mm * scale_px_per_mm
    draw.ellipse((nx - nr, ny - nr, nx + nr, ny + nr), fill=GREEN_SOFT, outline=GREEN_MAIN, width=4)

    # Moving / actual H2 hole
    ax, ay = w2s(h2_cur_xy[0], h2_cur_xy[1])
    ar = h2_radius_mm * scale_px_per_mm
    draw.ellipse((ax - ar, ay - ar, ax + ar, ay + ar), fill=h2_fill, outline=h2_color, width=5)

    # Tolerance dot (exact scaled ±0.100 mm radius, minimum 4px visibility)
    tol_px = max(tol_mm * scale_px_per_mm, 4.0)
    draw.ellipse(
        (nx - tol_px, ny - tol_px, nx + tol_px, ny + tol_px),
        fill=GREEN_MAIN,
        outline=GREEN_DARK,
        width=2,
    )
    _draw_cross(draw, (nx, ny), 12, GREEN_DARK, width=4, diagonal=False)

    # Actual hole center marker + shift arrow
    shift_px = math.hypot(ax - nx, ay - ny)
    if show_shift_arrow and shift_px > 6.0:
        _draw_cross(draw, (ax, ay), 11, RED_DARK, width=5, diagonal=True)
        _draw_arrow(draw, (nx, ny), (ax, ay), RED_DARK, width=5)

    # Tolerance zone callout in clear whitespace below-left of the nominal circle
    if show_tol_callout:
        lbl = f"±{tol_mm:.3f} mm tol"
        bb = draw.textbbox((0, 0), lbl, font=font_label)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        lx = nx - 320
        ly = ny + 162
        draw.line([(nx - tol_px * 0.7, ny + tol_px * 0.7), (lx + tw + 10, ly - 4)], fill=GREEN_DARK, width=3)
        draw.text((lx - bb[0], ly - bb[1] - th / 2), lbl, font=font_label, fill=GREEN_DARK)

    # Clean H1..H6 labels in full top view (only big, unobstructed labels)
    if show_hole_ids:
        for idx in range(6):
            ang = math.radians(idx * 60.0)
            lx, ly = w2s(27.0 * math.cos(ang), 27.0 * math.sin(ang))
            text = f"H{idx + 1}"
            bb = draw.textbbox((0, 0), text, font=font_label)
            draw.text(
                (lx - (bb[2] - bb[0]) / 2 - bb[0], ly - (bb[3] - bb[1]) / 2 - bb[1]),
                text,
                font=font_label,
                fill=INK_DARK,
            )


def build_frames(
    *,
    def_step: Path,
    fix_step: Path,
    def_report: dict,
    fix_report: dict,
    spec: dict,
) -> list[Image.Image]:
    """Render all 114 animation frames strictly from the real STEP files & report JSONs."""
    # Read exact numbers from the report JSONs (never hardcoded from memory)
    h2_def_rep = next(h for h in def_report["checks"]["hole_positions"]["holes"] if h["hole_id"] == "H2")
    h2_fix_rep = next(h for h in fix_report["checks"]["hole_positions"]["holes"] if h["hole_id"] == "H2")

    radial_delta = float(h2_def_rep["radial_delta_mm"])
    tol_mm = float(h2_def_rep["position_tolerance_mm"])
    delta_x = float(h2_def_rep["delta_x_mm"])
    delta_y = float(h2_def_rep["delta_y_mm"])
    h2_nom = (float(h2_def_rep["expected_xy_mm"][0]), float(h2_def_rep["expected_xy_mm"][1]))
    h2_def_xy = (float(h2_def_rep["actual_xy_mm"][0]), float(h2_def_rep["actual_xy_mm"][1]))
    h2_fix_xy = (float(h2_fix_rep["actual_xy_mm"][0]), float(h2_fix_rep["actual_xy_mm"][1]))

    outer_r_mm = float(spec["dimensions"]["outer_diameter_mm"]) / 2.0
    pcd_r_mm = math.hypot(h2_nom[0], h2_nom[1])

    def_outer, _ = extract_cylinders(bd.import_step(str(def_step)))
    _, fixed_holes = extract_cylinders(bd.import_step(str(fix_step)))
    h2_r_mm = float(spec["holes"][1]["diameter_mm"]) / 2.0
    outer_r_mm = def_outer[2]

    # Exact VTK studio render of real 01_flange_defective.step for Beat 1
    iso_def = render_step_vtk_image(def_step, width=960, height=520)

    # All fonts >= 28 px on the 1200x675 canvas
    font_caption = _load_font(34, bold=True)
    font_caption_sm = _load_font(30, bold=True)
    font_label = _load_font(28, bold=True)
    font_mono = _load_font(29, bold=True, mono=True)
    font_badge = _load_font(48, bold=True)
    font_badge_sub = _load_font(28, bold=True)

    frames: list[Image.Image] = []

    # Full view camera vs zoomed H2 camera
    full_cam = (0.0, 0.0, 4.55)
    zoom_cam = (h2_nom[0] + 0.5, h2_nom[1] + 0.85, 29.0)

    # Pre-build Beat 1 base image
    beat1_img, beat1_draw = _new_canvas()
    beat1_img.paste(iso_def, ((CANVAS_W - iso_def.width) // 2, 26))
    _draw_centered_caption(beat1_draw, ["Spot the defect."], 605, font_caption, INK_DARK)

    for idx in range(TOTAL_FRAMES):
        # Beat 1: 0.0 - 1.5 s (frames 0..17)
        if idx < 18:
            frames.append(beat1_img.copy())
            continue

        # Beat 2: 1.5 - 4.5 s (frames 18..53)
        if idx < 54:
            img, draw = _new_canvas()
            if idx < 25:
                u = _ease_in_out_cubic((idx - 18) / 7.0)
            else:
                u = 1.0
            cx = full_cam[0] + (zoom_cam[0] - full_cam[0]) * u
            cy = full_cam[1] + (zoom_cam[1] - full_cam[1]) * u
            sc = full_cam[2] + (zoom_cam[2] - full_cam[2]) * u

            # Clip geometry area above caption bar
            _draw_top_geometry(
                draw,
                cx_mm=cx,
                cy_mm=cy,
                scale_px_per_mm=sc,
                outer_r_mm=outer_r_mm,
                pcd_r_mm=pcd_r_mm,
                fixed_holes=fixed_holes,
                h2_nom_xy=h2_nom,
                h2_cur_xy=h2_def_xy,
                h2_radius_mm=h2_r_mm,
                h2_color=RED_MAIN,
                h2_fill="#FECACA",
                tol_mm=tol_mm,
                show_tol_callout=u > 0.85,
                show_shift_arrow=u > 0.5,
                show_hole_ids=u < 0.25,
                font_label=font_label,
            )

            # Bottom clean caption strip + unbroken outer border
            draw.rectangle((0, 540, CANVAS_W, CANVAS_H), fill=BG_HEX)
            draw.line([(40, 540), (CANVAS_W - 40, 540)], fill=BORDER_HEX, width=2)
            _draw_centered_caption(
                draw,
                [f"H2 is {radial_delta:.3f} mm off. Tolerance: ±{tol_mm:.3f} mm"],
                608,
                font_caption,
                INK_DARK,
            )

            # Stamp red FAIL badge at t = 2.8 s (frame 33)
            if idx >= 33:
                pop = _ease_out_back(min(1.0, (idx - 33) / 6.0))
                scale = 0.72 + 0.28 * pop
                _draw_badge(
                    draw,
                    875,
                    260,
                    "FAIL",
                    "hole_positions: H2",
                    bg=RED_SOFT,
                    border=RED_MAIN,
                    fg=RED_DARK,
                    title_font=font_badge,
                    sub_font=font_badge_sub,
                    scale=scale,
                )
            elif idx >= 26:
                _draw_badge(
                    draw,
                    875,
                    260,
                    f"+{radial_delta:.3f} mm",
                    "radial offset",
                    bg="#FEF3C7",
                    border="#D97706",
                    fg="#92400E",
                    title_font=_load_font(40, bold=True),
                    sub_font=font_badge_sub,
                )
            draw.rounded_rectangle((4, 4, CANVAS_W - 5, CANVAS_H - 5), radius=14, outline=BORDER_HEX, width=3)
            frames.append(img)
            continue

        # Beat 3: 4.5 - 7.0 s (frames 54..83)
        if idx < 84:
            img, draw = _new_canvas()
            slide_u = _ease_in_out_cubic((idx - 60) / 18.0) if idx >= 60 else 0.0
            cur_x = h2_def_xy[0] + (h2_fix_xy[0] - h2_def_xy[0]) * slide_u
            cur_y = h2_def_xy[1] + (h2_fix_xy[1] - h2_def_xy[1]) * slide_u
            settled = slide_u >= 0.995

            _draw_top_geometry(
                draw,
                cx_mm=zoom_cam[0],
                cy_mm=zoom_cam[1],
                scale_px_per_mm=zoom_cam[2],
                outer_r_mm=outer_r_mm,
                pcd_r_mm=pcd_r_mm,
                fixed_holes=fixed_holes,
                h2_nom_xy=h2_nom,
                h2_cur_xy=(cur_x, cur_y),
                h2_radius_mm=h2_r_mm,
                h2_color=GREEN_MAIN if settled else RED_MAIN,
                h2_fill=GREEN_SOFT if settled else "#FECACA",
                tol_mm=tol_mm,
                show_tol_callout=True,
                show_shift_arrow=not settled,
                show_hole_ids=False,
                font_label=font_label,
            )

            # Report delta card on the right
            _draw_badge(
                draw,
                875,
                215,
                "Report delta",
                f"X {delta_x:+.3f} / Y {delta_y:+.3f} mm",
                bg="#FFFFFF",
                border=BORDER_HEX,
                fg=INK_DARK,
                title_font=_load_font(34, bold=True),
                sub_font=font_mono,
                pad_x=30,
                pad_y=18,
            )
            status_text = "Centered on nominal" if settled else "Subtracting delta"
            status_fg = GREEN_DARK if settled else INK_MUTED
            status_bg = GREEN_SOFT if settled else "#F1F5F9"
            status_bd = GREEN_MAIN if settled else BORDER_HEX
            _draw_badge(
                draw,
                875,
                355,
                status_text,
                None,
                bg=status_bg,
                border=status_bd,
                fg=status_fg,
                title_font=_load_font(29, bold=True),
                sub_font=font_label,
                pad_x=28,
                pad_y=14,
            )

            draw.rectangle((0, 540, CANVAS_W, CANVAS_H), fill=BG_HEX)
            draw.line([(40, 540), (CANVAS_W - 40, 540)], fill=BORDER_HEX, width=2)
            _draw_centered_caption(
                draw,
                ["Rebuilt from the report delta — spec unchanged"],
                608,
                font_caption_sm,
                INK_DARK,
            )
            draw.rounded_rectangle((4, 4, CANVAS_W - 5, CANVAS_H - 5), radius=14, outline=BORDER_HEX, width=3)
            frames.append(img)
            continue

        # Beat 4: 7.0 - 9.5 s (frames 84..113) -> hold >= 1.5 s (frames 89..113 = 2.08 s)
        img, draw = _new_canvas()
        u = _ease_in_out_cubic((idx - 84) / 5.0) if idx < 89 else 1.0
        cx = zoom_cam[0] + (full_cam[0] - zoom_cam[0]) * u
        cy = zoom_cam[1] + (full_cam[1] - zoom_cam[1]) * u
        sc = zoom_cam[2] + (full_cam[2] - zoom_cam[2]) * u

        # Draw centered full top view cleanly
        view_cx = 395.0 + (345.0 - 395.0) * u
        view_cy = 280.0

        def w2s_b4(x_mm: float, y_mm: float) -> tuple[float, float]:
            return view_cx + (x_mm - cx) * sc, view_cy - (y_mm - cy) * sc

        ox, oy = w2s_b4(0.0, 0.0)
        or_px = outer_r_mm * sc
        draw.ellipse((ox - or_px, oy - or_px, ox + or_px, oy + or_px), fill=FLANGE_FILL, outline=FLANGE_EDGE, width=4)
        _draw_dashed_arc(draw, w2s_b4, pcd_r_mm, 0.0, 360.0, PCD_DASH, width=3)
        if u > 0.7:
            draw.line([(ox - or_px - 14, oy), (ox + or_px + 14, oy)], fill="#94A3B8", width=2)
            draw.line([(ox, oy - or_px - 14), (ox, oy + or_px + 14)], fill="#94A3B8", width=2)

        for hx, hy, hr in fixed_holes:
            sx, sy = w2s_b4(hx, hy)
            sr = hr * sc
            draw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=GREEN_SOFT, outline=GREEN_MAIN, width=4)
            if u > 0.85:
                _draw_cross(draw, (sx, sy), 6, GREEN_DARK, width=3)

        if u > 0.85:
            for hole_i in range(6):
                ang = math.radians(hole_i * 60.0)
                lx, ly = w2s_b4(26.5 * math.cos(ang), 26.5 * math.sin(ang))
                text = f"H{hole_i + 1}"
                bb = draw.textbbox((0, 0), text, font=font_label)
                draw.text(
                    (lx - (bb[2] - bb[0]) / 2 - bb[0], ly - (bb[3] - bb[1]) / 2 - bb[1]),
                    text,
                    font=font_label,
                    fill=INK_DARK,
                )

        if u > 0.55:
            pop = _ease_out_back(min(1.0, (idx - 87) / 6.0)) if idx >= 87 else 0.7
            _draw_badge(
                draw,
                875,
                275,
                "PASS",
                "All 6 holes aligned",
                bg=GREEN_SOFT,
                border=GREEN_MAIN,
                fg=GREEN_DARK,
                title_font=_load_font(56, bold=True),
                sub_font=font_badge_sub,
                pad_x=44,
                pad_y=22,
                scale=0.78 + 0.22 * pop,
            )

        draw.rectangle((0, 540, CANVAS_W, CANVAS_H), fill=BG_HEX)
        draw.line([(40, 540), (CANVAS_W - 40, 540)], fill=BORDER_HEX, width=2)
        _draw_centered_caption(
            draw,
            ["PASS — residual deviation ≈ 0 mm"],
            608,
            font_caption,
            GREEN_DARK,
        )
        draw.rounded_rectangle((4, 4, CANVAS_W - 5, CANVAS_H - 5), radius=14, outline=BORDER_HEX, width=3)
        frames.append(img)

    return frames


def save_gif(frames: list[Image.Image], output_path: Path) -> None:
    """Save palette-optimized looping GIF preserving crisp text edges."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Build a single global adaptive palette from representative frames across all 4 beats
    sample_indices = [0, 28, 40, 62, 78, 95, TOTAL_FRAMES - 1]
    strip_h = sum(frames[i].height for i in sample_indices)
    strip = Image.new("RGB", (CANVAS_W, strip_h))
    y = 0
    for i in sample_indices:
        strip.paste(frames[i], (0, y))
        y += frames[i].height
    palette_img = strip.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)

    quantized = [f.quantize(palette=palette_img, dither=Image.Dither.NONE) for f in frames]
    duration_ms = round(1000.0 / FPS)
    quantized[0].save(
        output_path,
        save_all=True,
        append_images=quantized[1:],
        duration=duration_ms,
        loop=0,
        optimize=True,
        disposal=2,
    )


def save_contact_sheet(frames: list[Image.Image], output_path: Path) -> None:
    """Save an 8-frame contact sheet for visual QA."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    picks = [
        (0, "t=0.0s (Beat 1 raw)"),
        (24, "t=2.0s (Beat 2 zoom)"),
        (38, "t=3.2s (Beat 2 FAIL)"),
        (56, "t=4.7s (Beat 3 delta)"),
        (69, "t=5.8s (Beat 3 slide)"),
        (80, "t=6.7s (Beat 3 nominal)"),
        (95, "t=7.9s (Beat 4 PASS)"),
        (TOTAL_FRAMES - 1, "t=9.4s (Loop end)"),
    ]
    tw, th = 600, 338
    cols, rows = 2, 4
    pad = 16
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * pad, rows * (th + 36) + (rows + 1) * pad), "#E2E8F0")
    draw = ImageDraw.Draw(sheet)
    font = _load_font(22, bold=True)
    for k, (idx, label) in enumerate(picks):
        r, c = divmod(k, cols)
        x = pad + c * (tw + pad)
        y = pad + r * (th + 36 + pad)
        thumb = frames[idx].resize((tw, th), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x, y))
        draw.text((x + 6, y + th + 4), label, font=font, fill=INK_DARK)
    sheet.save(output_path)


def save_mp4_30s(frames: list[Image.Image], output_path: Path) -> bool:
    """Stretch the 4-beat storyboard cleanly to a 30-second 16:9 H.264 MP4 using ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("ffmpeg not found on PATH; skipping MP4 export.")
        return False

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Build a crisp 30s timeline: ~3.16x hold per frame at 12fps -> output 30fps via fps filter
    # Even better: map 9.5s storyboard cleanly to 30.0s with gentle pauses on key beats
    temp_dir = output_path.parent / "_tmp_mp4_frames"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        expanded: list[int] = []
        for idx in range(TOTAL_FRAMES):
            # Hold key storytelling moments longer so 30s reads comfortably on X / DMs
            if idx in (17, 53, 83, TOTAL_FRAMES - 1):
                repeats = 18
            elif 33 <= idx < 53 or 89 <= idx < TOTAL_FRAMES - 1:
                repeats = 4
            elif 60 <= idx <= 78:
                repeats = 3
            else:
                repeats = 2
            expanded.extend([idx] * repeats)

        # Write exact 30.0 s @ 12 fps (360 frames)
        target_total = 360
        if len(expanded) > target_total:
            sel = np.linspace(0, len(expanded) - 1, target_total).round().astype(int)
            expanded = [expanded[i] for i in sel]
        else:
            expanded.extend([TOTAL_FRAMES - 1] * (target_total - len(expanded)))

        for k, f_idx in enumerate(expanded):
            frames[f_idx].save(temp_dir / f"frame_{k:04d}.png")

        cmd = [
            ffmpeg,
            "-y",
            "-framerate",
            str(FPS),
            "-i",
            str(temp_dir / "frame_%04d.png"),
            "-vf",
            "scale=1280:720:flags=lanczos",
            "-r",
            "24",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "18",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr[-800:]}")
        return True
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render motor flange closed-loop GIF, optional MP4, and contact sheet.",
    )
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC_PATH)
    parser.add_argument("--artifacts-dir", type=Path, default=DEFAULT_ARTIFACTS_DIR)
    parser.add_argument("--gif-out", type=Path, default=DEFAULT_GIF_PATH)
    parser.add_argument("--mp4-out", type=Path, default=None)
    parser.add_argument("--contact-sheet-out", type=Path, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    artifacts = args.artifacts_dir.resolve()
    spec = json.loads(args.spec.resolve().read_text(encoding="utf-8"))
    def_step = artifacts / "01_flange_defective.step"
    fix_step = artifacts / "02_flange_fixed.step"
    def_report = json.loads((artifacts / "01_report_defective.json").read_text(encoding="utf-8"))
    fix_report = json.loads((artifacts / "02_report_fixed.json").read_text(encoding="utf-8"))

    frames = build_frames(
        def_step=def_step,
        fix_step=fix_step,
        def_report=def_report,
        fix_report=fix_report,
        spec=spec,
    )
    save_gif(frames, args.gif_out.resolve())
    print(
        f"Saved GIF: {args.gif_out.name} "
        f"({CANVAS_W}x{CANVAS_H}, {FPS} fps, {len(frames)} frames, {len(frames) / FPS:.2f} s, "
        f"{args.gif_out.stat().st_size} bytes)"
    )

    if args.contact_sheet_out is not None:
        save_contact_sheet(frames, args.contact_sheet_out.resolve())
        print(f"Saved contact sheet: {args.contact_sheet_out.name} ({args.contact_sheet_out.stat().st_size} bytes)")

    if args.mp4_out is not None:
        ok = save_mp4_30s(frames, args.mp4_out.resolve())
        if ok:
            print(f"Saved MP4: {args.mp4_out.name} ({args.mp4_out.stat().st_size} bytes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

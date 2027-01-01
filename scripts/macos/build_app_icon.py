#!/usr/bin/env python3
"""Render Rivo's vector SVG app icon into Retina PNGs and a native macOS `.icns` bundle icon.

Uses PySide6's `QSvgRenderer` (no external Cairo/Inkscape dependencies) + Apple's `iconutil`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ICONSET_SPECS: tuple[tuple[str, int], ...] = (
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
)


def render_svg_to_png(svg_path: Path, png_path: Path, size: int) -> None:
    renderer = QSvgRenderer(str(svg_path))
    if not renderer.isValid():
        raise RuntimeError(f"Invalid SVG asset: {svg_path}")
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter, QRectF(0, 0, float(size), float(size)))
    painter.end()
    png_path.parent.mkdir(parents=True, exist_ok=True)
    if not img.save(str(png_path)):
        raise RuntimeError(f"Failed to write PNG: {png_path}")


def build_icns(svg_path: Path, icns_out: Path, png_preview: Path | None = None) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    _ = app

    if png_preview is not None:
        render_svg_to_png(svg_path, png_preview, 512)

    iconutil = shutil.which("iconutil")
    if not iconutil:
        raise RuntimeError("macOS `iconutil` not found on PATH.")

    with tempfile.TemporaryDirectory() as tmp:
        iconset_dir = Path(tmp) / "Rivo.iconset"
        iconset_dir.mkdir(parents=True)
        for filename, px in ICONSET_SPECS:
            render_svg_to_png(svg_path, iconset_dir / filename, px)

        icns_out.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [iconutil, "-c", "icns", str(iconset_dir), "-o", str(icns_out)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"iconutil failed: {proc.stderr.strip()}")


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Build Rivo.icns and preview PNG from brand SVG.")
    parser.add_argument(
        "--svg",
        type=Path,
        default=repo / "assets" / "brand" / "rivo-app-icon.svg",
    )
    parser.add_argument(
        "--icns",
        type=Path,
        default=repo / "assets" / "brand" / "Rivo.icns",
    )
    parser.add_argument(
        "--png",
        type=Path,
        default=repo / "assets" / "brand" / "rivo-icon-512.png",
    )
    args = parser.parse_args()
    build_icns(args.svg, args.icns, png_preview=args.png)
    print(f"Built macOS icon: {args.icns} (preview: {args.png})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

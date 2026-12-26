"""双平台应用图标构建管线：生成原创高清源图 -> Windows 多尺寸 .ico -> macOS 标准 .icns。

不依赖任何重量级外部图形工具：仅使用 Pillow 生成 1024x1024 源图与多尺寸 .ico，
在 macOS 上调用系统自带 sips + iconutil 打包标准 .icns。
"""
from __future__ import annotations

import argparse
import math
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
ICONSET_SPECS = [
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
]


def render_master_icon(size: int = 1024) -> Image.Image:
    """绘制原创 1024x1024 星空知识大脑几何图标（深靛石板圆角底 + 知识星轨与四角星核）。"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    margin = int(size * 0.085)
    radius = int(size * 0.215)
    box = [margin, margin, size - margin, size - margin]

    # 1. 圆角底板遮罩与垂直柔和深蓝石板渐变
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)

    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    top_rgb = (29, 43, 74)      # #1D2B4A
    bot_rgb = (15, 23, 42)      # #0F172A
    span = max(1, (size - margin) - margin)
    for y in range(margin, size - margin + 1):
        t = (y - margin) / span
        r = int(top_rgb[0] + (bot_rgb[0] - top_rgb[0]) * t)
        g = int(top_rgb[1] + (bot_rgb[1] - top_rgb[1]) * t)
        b = int(top_rgb[2] + (bot_rgb[2] - top_rgb[2]) * t)
        gdraw.line([(margin, y), (size - margin, y)], fill=(r, g, b, 255))

    img.paste(grad, (0, 0), mask)

    # 2. 极细内高光描边，提升浅/深桌面背景下的层次感
    draw.rounded_rectangle(
        [margin + 4, margin + 4, size - margin - 4, size - margin - 4],
        radius=max(1, radius - 4),
        outline=(148, 184, 255, 70),
        width=max(2, size // 256),
    )

    cx = cy = size / 2.0

    # 3. 外环知识轨道与四个节点点位
    orbit_r = size * 0.285
    draw.ellipse(
        [cx - orbit_r, cy - orbit_r, cx + orbit_r, cy + orbit_r],
        outline=(125, 178, 255, 115),
        width=max(4, size // 92),
    )

    node_r = size * 0.032
    for deg in (45, 135, 225, 315):
        rad = math.radians(deg)
        nx = cx + orbit_r * math.cos(rad)
        ny = cy + orbit_r * math.sin(rad)
        draw.ellipse(
            [nx - node_r, ny - node_r, nx + node_r, ny + node_r],
            fill=(147, 197, 253, 235),
        )

    # 4. 居中四角星核（外层辉光 + 亮蓝主体 + 温白中心点）
    def star_points(outer_r: float, inner_r: float):
        pts = []
        for i in range(8):
            angle = math.radians(i * 45 - 90)
            rad_len = outer_r if i % 2 == 0 else inner_r
            pts.append((cx + rad_len * math.cos(angle), cy + rad_len * math.sin(angle)))
        return pts

    draw.polygon(star_points(size * 0.275, size * 0.088), fill=(59, 130, 246, 95))
    draw.polygon(star_points(size * 0.245, size * 0.072), fill=(96, 165, 250, 255))
    draw.polygon(star_points(size * 0.145, size * 0.044), fill=(219, 234, 254, 255))

    core_r = size * 0.042
    draw.ellipse(
        [cx - core_r, cy - core_r, cx + core_r, cy + core_r],
        fill=(255, 255, 255, 255),
    )
    return img


def build_icns_macos(master_png: Path, out_icns: Path) -> bool:
    """在 macOS 上使用系统自带 sips + iconutil 构建标准 .icns 文件。"""
    if platform.system() != "Darwin":
        return False
    sips_bin = shutil.which("sips")
    iconutil_bin = shutil.which("iconutil")
    if not sips_bin or not iconutil_bin:
        raise RuntimeError("macOS 系统工具 sips 或 iconutil 不可用，无法生成 .icns")

    with tempfile.TemporaryDirectory(prefix="starsky_iconset_") as td:
        iconset_dir = Path(td) / "brain.iconset"
        iconset_dir.mkdir(parents=True, exist_ok=True)
        for fname, px in ICONSET_SPECS:
            dest = iconset_dir / fname
            res = subprocess.run(
                [sips_bin, "-z", str(px), str(px), str(master_png), "--out", str(dest)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise RuntimeError(f"sips 缩放 {fname} 失败：{res.stderr}")

        out_icns.parent.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            [iconutil_bin, "-c", "icns", str(iconset_dir), "-o", str(out_icns)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"iconutil 生成 .icns 失败：{res.stderr}")
    return True


def build_all_icons(output_dir: Path, sync_root_ico: bool = False) -> Dict[str, str]:
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    master_png = output_dir / "brain_icon_1024.png"
    ico_path = output_dir / "brain.ico"
    icns_path = output_dir / "brain.icns"

    img = render_master_icon(1024)
    img.save(master_png, format="PNG")
    img.save(ico_path, format="ICO", sizes=ICO_SIZES)

    result = {
        "png": str(master_png),
        "ico": str(ico_path),
        "icns": "",
    }

    if sync_root_ico:
        root_ico = REPO_ROOT / "brain.ico"
        shutil.copyfile(ico_path, root_ico)
        result["root_ico"] = str(root_ico)

    if platform.system() == "Darwin":
        if build_icns_macos(master_png, icns_path):
            result["icns"] = str(icns_path)

    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="构建星空本地知识大脑双平台图标 (.ico / .icns)")
    parser.add_argument(
        "--output-dir",
        type=str,
        default=str(REPO_ROOT / "assets"),
        help="图标产物输出目录（默认 assets/）",
    )
    parser.add_argument(
        "--sync-root-ico",
        action="store_true",
        help="同步覆盖仓库根目录的 brain.ico（兼容旧 Windows 快捷方式脚本）",
    )
    args = parser.parse_args(argv)
    out = build_all_icons(Path(args.output_dir), sync_root_ico=args.sync_root_ico)
    for k, v in out.items():
        if v:
            print(f"[OK] {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Build the 6-project cinematic cross-engine verification showcase (1 screenshot per game) for README."""

import os
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH_V2 = os.path.join(ROOT, "docs", "images", "verification-showcase-v2.png")
OUT_PATH_LEGACY = os.path.join(ROOT, "docs", "images", "verification-showcase.png")

FONT_ZH_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_ZH_REG = r"C:\Windows\Fonts\msyh.ttc"
FONT_EN_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"


def load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def rounded_mask(size, radius: int) -> Image.Image:
    w, h = size
    scale = 4
    mask = Image.new("L", (w * scale, h * scale), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle(
        (0, 0, w * scale - 1, h * scale - 1),
        radius=radius * scale,
        fill=255,
    )
    return mask.resize((w, h), Image.Resampling.LANCZOS)


def paste_rounded(canvas: Image.Image, img: Image.Image, xy, radius: int, border_color=None, border_width: int = 1):
    w, h = img.size
    mask = rounded_mask((w, h), radius)
    canvas.paste(img, xy, mask)
    if border_color:
        draw = ImageDraw.Draw(canvas)
        x, y = xy
        draw.rounded_rectangle(
            (x, y, x + w - 1, y + h - 1),
            radius=radius,
            outline=border_color,
            width=border_width,
        )


def draw_badge(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, font, bg, fg, pad_x=10, pad_y=4):
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    bw = tw + pad_x * 2
    bh = th + pad_y * 2 + 2
    draw.rounded_rectangle((x, y, x + bw, y + bh), radius=bh // 2, fill=bg)
    draw.text((x + pad_x, y + pad_y - bbox[1] + 1), text, font=font, fill=fg)
    return bw, bh


def fit_cover(img: Image.Image, target_w: int, target_h: int, anchor=(0.5, 0.5)) -> Image.Image:
    return ImageOps.fit(img, (target_w, target_h), method=Image.Resampling.LANCZOS, centering=anchor)


def load_crop(path: str, crop_box=None, rotate_90=False) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    if rotate_90 and im.height > im.width:
        im = im.transpose(Image.Transpose.ROTATE_90)
    if crop_box is not None:
        x0, y0, x1, y1 = crop_box
        x1 = im.width if x1 is None else x1
        y1 = im.height if y1 is None else y1
        im = im.crop((x0, y0, x1, y1))
    return im


def main():
    os.makedirs(os.path.dirname(OUT_PATH_V2), exist_ok=True)

    W = 2160
    PAD_X = 36
    INNER_W = W - PAD_X * 2  # 2088 px
    GAP = 20
    HEADER_H = 118
    IMG_PAD = 10
    CW = (INNER_W - GAP * 2) // 3  # 682
    IW = CW - IMG_PAD * 2  # 662
    IH = round(IW * 9 / 16)  # 372
    CARD_H = IMG_PAD + IH + 88  # 470
    ROW_GAP = 20
    FOOTER_H = 50
    H = HEADER_H + CARD_H + ROW_GAP + CARD_H + FOOTER_H  # 1128

    canvas = Image.new("RGBA", (W, H), (13, 17, 23, 255))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-240, -320, 1040, 300), fill=(31, 111, 235, 34))
    gdraw.ellipse((1160, -280, 2400, 320), fill=(137, 87, 229, 28))
    gdraw.ellipse((620, H - 320, 1640, H + 240), fill=(46, 160, 67, 20))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=95))
    canvas = Image.alpha_composite(canvas, glow)
    draw = ImageDraw.Draw(canvas)

    f_title = load_font(FONT_ZH_BOLD, 33)
    f_sub = load_font(FONT_ZH_REG, 17)
    f_badge = load_font(FONT_EN_BOLD, 13)
    f_badge_sm = load_font(FONT_EN_BOLD, 12)
    f_card_title = load_font(FONT_ZH_BOLD, 19)
    f_card_sub = load_font(FONT_ZH_REG, 14)
    f_footer = load_font(FONT_ZH_REG, 14)

    draw.text((PAD_X, 18), "XCodeCross — 纯 Windows 交叉编译与实机运行精选画廊", font=f_title, fill=(240, 246, 252, 255))
    draw.text(
        (PAD_X, 66),
        "6 款高颜值独立工程实机截图（原生 Metal Universal / Unity Built-in / Unity URP / UE 5.5.1 C++，一游一图零重复）· TigerVNC 实拍",
        font=f_sub,
        fill=(139, 148, 158, 255),
    )

    TAG_METAL = ((22, 51, 92, 255), (121, 192, 255, 255))
    TAG_UNITY = ((22, 67, 46, 255), (86, 211, 100, 255))
    TAG_UNITY_URP = ((22, 51, 92, 255), (121, 192, 255, 255))
    TAG_UE5 = ((77, 45, 20, 255), (255, 166, 87, 255))

    header_badges = [
        ("Xcode 26.6 SDK", TAG_METAL),
        ("Native Metal Universal", TAG_METAL),
        ("Unity 2022", TAG_UNITY),
        ("UE 5.5.1 C++", TAG_UE5),
        ("TigerVNC Capture", ((56, 36, 92, 255), (210, 168, 255, 255))),
    ]
    b_widths = []
    for t, _ in header_badges:
        bb = draw.textbbox((0, 0), t, font=f_badge)
        b_widths.append(bb[2] - bb[0] + 22)
    cur_x = W - PAD_X - (sum(b_widths) + 10 * (len(header_badges) - 1))
    for (txt, (bg, fg)), bw in zip(header_badges, b_widths):
        draw_badge(draw, cur_x, 28, txt, f_badge, bg, fg, pad_x=11, pad_y=5)
        cur_x += bw + 10

    draw.line((PAD_X, HEADER_H - 12, W - PAD_X, HEADER_H - 12), fill=(48, 54, 61, 255), width=1)

    IMG_DIR = os.path.join(ROOT, "docs", "images")
    EV = os.path.join(ROOT, ".ultragamestudio", "tests", "parallel_sim", "evidence")

    specs = [
        (
            os.path.join(IMG_DIR, "apple-deferred-lighting-temple.png"),
            None,
            False,
            (0.5, 0.5),
            "Apple Deferred Lighting 圣殿",
            "多光源延迟渲染与动态阴影 · macOS Universal 实跑",
            "Metal Universal",
            TAG_METAL,
        ),
        (
            os.path.join(IMG_DIR, "unity-3d-game-kit-ruins.png"),
            None,
            False,
            (0.5, 0.5),
            "3D Game Kit 外星遗迹",
            "Ellen 主关卡实机走位 · Built-in RP 光影植被",
            "Unity 2022",
            TAG_UNITY,
        ),
        (
            os.path.join(IMG_DIR, "unity-boss-room-dungeon.png"),
            (0, 0, 1280, 700),
            False,
            (0.0, 0.5),
            "Boss Room 地牢激战",
            "URP 13.1.8 合作 ARPG · 技能与地牢火桥战斗",
            "Unity URP",
            TAG_UNITY_URP,
        ),
        (
            os.path.join(EV, r"U3D-02\screenshots\soak_02_r5psoak2\shot_0011_357s.png"),
            (185, 0, 2332, 1206),
            True,
            (0.5, 0.5),
            "BoatAttack 海湾竞速",
            "URP 实时水面折射与海岛光影 · 3600s 长稳 PASS",
            "Unity URP",
            TAG_UNITY_URP,
        ),
        (
            os.path.join(IMG_DIR, "ue5-actionroguelike-combat.png"),
            None,
            False,
            (0.5, 0.5),
            "ActionRogueLike 法术战斗",
            "UE 5.5.1 C++ 工程交叉编译 · 法术特效实机场景",
            "UE 5.5.1 C++",
            TAG_UE5,
        ),
        (
            os.path.join(IMG_DIR, "ue5-content-examples-showroom.png"),
            None,
            False,
            (0.5, 0.5),
            "Content Examples 材质展厅",
            "Reflections 光照/材质反射展台 · PBR 质感",
            "UE 5.5.1",
            TAG_UE5,
        ),
    ]

    total_grid_w = CW * 3 + GAP * 2
    start_x = (W - total_grid_w) // 2
    for idx, (path, cbox, rot90, anchor, title, sub, tag, tag_style) in enumerate(specs):
        row = idx // 3
        col = idx % 3
        cx = start_x + col * (CW + GAP)
        cy = HEADER_H + row * (CARD_H + ROW_GAP)
        tbg, tfg = tag_style

        draw.rounded_rectangle(
            (cx, cy, cx + CW - 1, cy + CARD_H - 1),
            radius=14,
            fill=(22, 27, 34, 255),
            outline=(56, 64, 74, 255),
            width=1,
        )
        raw = load_crop(path, crop_box=cbox, rotate_90=rot90)
        shot = fit_cover(raw, IW, IH, anchor=anchor)
        ix, iy = cx + IMG_PAD, cy + IMG_PAD
        paste_rounded(canvas, shot, (ix, iy), radius=10, border_color=(68, 76, 86, 220), border_width=1)

        tb = draw.textbbox((0, 0), tag, font=f_badge_sm)
        tw = tb[2] - tb[0] + 22
        ty = iy + IH + 18
        draw.text((cx + IMG_PAD + 4, ty), title, font=f_card_title, fill=(230, 237, 243, 255))
        draw_badge(draw, cx + CW - IMG_PAD - tw - 4, ty + 1, tag, f_badge_sm, tbg, tfg, pad_x=11, pad_y=3)
        draw.text((cx + IMG_PAD + 4, ty + 33), sub, font=f_card_sub, fill=(139, 148, 158, 255))

    footer_text = "由 XCodeCross 在纯 Windows 环境交叉编译与打包（AST BuildPlan / Unity Route B / UBT 交叉链），部署至 Apple M4 + iOS 26.5 Simulator 与 macOS arm64 实跑采集"
    fb = draw.textbbox((0, 0), footer_text, font=f_footer)
    fw = fb[2] - fb[0]
    draw.text(((W - fw) // 2, H - 32), footer_text, font=f_footer, fill=(110, 118, 129, 255))

    final_img = canvas.convert("RGB")
    for out in (OUT_PATH_V2, OUT_PATH_LEGACY):
        final_img.save(out, format="PNG", optimize=True)
        size_kb = os.path.getsize(out) / 1024.0
        print(f"Saved: {out} ({final_img.size[0]}x{final_img.size[1]}, {size_kb:.1f} KB)")


if __name__ == "__main__":
    main()

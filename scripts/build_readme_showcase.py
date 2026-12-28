#!/usr/bin/env python3
"""Build the merged 17-project verification showcase (old 12 + new 5, 1 screenshot per game) for README."""

import os
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(ROOT, "docs", "images")
OUT_MAIN = os.path.join(IMG_DIR, "verification-showcase-all.png")
OUT_ALIASES = [
    os.path.join(IMG_DIR, "verification-showcase-v2.png"),
    os.path.join(IMG_DIR, "verification-showcase.png"),
]

FONT_ZH_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_ZH_REG = r"C:\Windows\Fonts\msyh.ttc"
FONT_EN_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"

TAG_METAL = ((22, 51, 92, 255), (121, 192, 255, 255))
TAG_UNITY = ((22, 67, 46, 255), (86, 211, 100, 255))
TAG_UNITY_URP = ((22, 51, 92, 255), (121, 192, 255, 255))
TAG_UE5 = ((77, 45, 20, 255), (255, 166, 87, 255))
TAG_UE4 = ((62, 42, 74, 255), (214, 174, 255, 255))
TAG_LYRA = ((62, 28, 66, 255), (238, 158, 255, 255))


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


def load_crop(path: str, crop_box=None, rotate_90=False) -> Image.Image:
    im = Image.open(path).convert("RGBA")
    im.load()
    if rotate_90 and im.height > im.width:
        im = im.transpose(Image.Transpose.ROTATE_90)
    if crop_box is not None:
        x0, y0, x1, y1 = crop_box
        x1 = im.width if x1 is None else x1
        y1 = im.height if y1 is None else y1
        im = im.crop((x0, y0, x1, y1))
    return im


def draw_card(canvas, draw, spec, cx, cy, cw, iw, ih, card_h, title_font, sub_font, badge_font, pad=10):
    path, cbox, rot90, anchor, title, sub, tag, tag_style = spec[:8]
    mode = spec[8] if len(spec) > 8 else "cover"
    tbg, tfg = tag_style

    draw.rounded_rectangle(
        (cx, cy, cx + cw - 1, cy + card_h - 1),
        radius=14,
        fill=(22, 27, 34, 255),
        outline=(56, 64, 74, 255),
        width=1,
    )
    raw = load_crop(path, crop_box=cbox, rotate_90=rot90)
    if mode == "blur_pad":
        bg = ImageOps.fit(raw, (iw, ih), method=Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(radius=18))
        fg = ImageOps.contain(raw, (int(iw * 0.86), ih - 8), method=Image.Resampling.LANCZOS)
        bg.paste(fg, ((iw - fg.width) // 2, (ih - fg.height) // 2))
        shot = bg
    else:
        shot = ImageOps.fit(raw, (iw, ih), method=Image.Resampling.LANCZOS, centering=anchor)
    ix, iy = cx + pad, cy + pad
    paste_rounded(canvas, shot, (ix, iy), radius=10, border_color=(68, 76, 86, 220), border_width=1)

    tb = draw.textbbox((0, 0), tag, font=badge_font)
    tw = tb[2] - tb[0] + 22
    ty = iy + ih + 18
    draw.text((cx + pad + 4, ty), title, font=title_font, fill=(230, 237, 243, 255))
    draw_badge(draw, cx + cw - pad - tw - 4, ty + 1, tag, badge_font, tbg, tfg, pad_x=11, pad_y=3)
    draw.text((cx + pad + 4, ty + (36 if title_font.size > 22 else 33)), sub, font=sub_font, fill=(139, 148, 158, 255))


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    EV = os.path.join(ROOT, ".ultragamestudio", "tests", "parallel_sim", "evidence")
    LYRA = r"E:\xcr-lanes\workerD\results\UE5-07"

    W = 2160
    PAD_X = 36
    INNER_W = W - PAD_X * 2
    GAP = 22
    HEADER_H = 132
    ROW_GAP = 22
    FOOTER_H = 58

    CW1 = (INNER_W - GAP) // 2
    PAD1 = 12
    IW1 = CW1 - PAD1 * 2
    IH1 = round(IW1 * 9 / 16)
    CARD_H1 = PAD1 + IH1 + 96

    CW3 = (INNER_W - GAP * 2) // 3
    PAD3 = 10
    IW3 = CW3 - PAD3 * 2
    IH3 = round(IW3 * 9 / 16)
    CARD_H3 = PAD3 + IH3 + 88

    H = HEADER_H + CARD_H1 + ROW_GAP + CARD_H3 * 5 + ROW_GAP * 4 + FOOTER_H

    canvas = Image.new("RGBA", (W, H), (13, 17, 23, 255))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((-240, -320, 1040, 360), fill=(31, 111, 235, 38))
    gdraw.ellipse((1160, -280, 2400, 360), fill=(137, 87, 229, 32))
    gdraw.ellipse((520, H - 480, 1720, H + 240), fill=(46, 160, 67, 24))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=110))
    canvas = Image.alpha_composite(canvas, glow)
    draw = ImageDraw.Draw(canvas)

    f_title = load_font(FONT_ZH_BOLD, 36)
    f_sub = load_font(FONT_ZH_REG, 18)
    f_badge = load_font(FONT_EN_BOLD, 13)
    f_badge_sm = load_font(FONT_EN_BOLD, 12)
    f_card_title_lg = load_font(FONT_ZH_BOLD, 25)
    f_card_sub_lg = load_font(FONT_ZH_REG, 17)
    f_card_title = load_font(FONT_ZH_BOLD, 19)
    f_card_sub = load_font(FONT_ZH_REG, 14)
    f_footer = load_font(FONT_ZH_REG, 14)

    draw.text((PAD_X, 20), "XCodeCross — 纯 Windows 跨引擎编译与实机运行全量画廊", font=f_title, fill=(240, 246, 252, 255))
    draw.text(
        (PAD_X, 74),
        "17 款独立游戏与官方工程实机截图（原生 Metal × 1 · Unity × 6 · UE 5.5.1 × 6 · UE 4.27.2 × 4，一游一图零重复）· 新旧实测全收录 · TigerVNC 实拍",
        font=f_sub,
        fill=(150, 160, 172, 255),
    )

    header_badges = [
        ("Xcode 26.6 SDK", TAG_METAL),
        ("Native Metal Universal", TAG_METAL),
        ("Unity 2022", TAG_UNITY),
        ("UE 5.5.1", TAG_UE5),
        ("UE 4.27.2", TAG_UE4),
        ("TigerVNC Capture", ((56, 36, 92, 255), (210, 168, 255, 255))),
    ]
    b_widths = []
    for t, _ in header_badges:
        bb = draw.textbbox((0, 0), t, font=f_badge)
        b_widths.append(bb[2] - bb[0] + 22)
    cur_x = W - PAD_X - (sum(b_widths) + 10 * (len(header_badges) - 1))
    for (txt, (bg, fg)), bw in zip(header_badges, b_widths):
        draw_badge(draw, cur_x, 32, txt, f_badge, bg, fg, pad_x=11, pad_y=5)
        cur_x += bw + 10

    draw.line((PAD_X, HEADER_H - 12, W - PAD_X, HEADER_H - 12), fill=(48, 54, 61, 255), width=1)

    row1_specs = [
        (
            os.path.join(IMG_DIR, "apple-deferred-lighting-temple.png"),
            None,
            False,
            (0.5, 0.5),
            "Apple Deferred Lighting 圣殿（原生 Metal Universal）",
            "多光源延迟渲染、G-Buffer 与动态阴影 · macOS Universal 双架构 M4 原生实跑",
            "Metal Universal",
            TAG_METAL,
        ),
        (
            os.path.join(IMG_DIR, "unity-3d-game-kit-ruins.png"),
            None,
            False,
            (0.5, 0.5),
            "3D Game Kit 外星遗迹（Unity Built-in RP）",
            "Ellen 主关卡实机走位 · 外星遗迹植被光影与动作冒险 · Windows Route B 交叉编译",
            "Unity 2022",
            TAG_UNITY,
        ),
    ]

    row2_specs = [
        (
            os.path.join(IMG_DIR, "unity-boss-room-dungeon.png"),
            (0, 0, 1280, 700),
            False,
            (0.0, 0.5),
            "Boss Room 地牢激战",
            "URP 13.1.8 合作 ARPG · 技能特效与火桥战斗",
            "Unity URP",
            TAG_UNITY_URP,
        ),
        (
            os.path.join(IMG_DIR, "ue5-actionroguelike-combat.png"),
            None,
            False,
            (0.5, 0.5),
            "ActionRogueLike 法术战斗",
            "UE 5.5.1 C++ 工程 · Gideon 法术与场景特效",
            "UE 5.5.1 C++",
            TAG_UE5,
        ),
        (
            os.path.join(IMG_DIR, "ue5-content-examples-showroom.png"),
            None,
            False,
            (0.5, 0.5),
            "Content Examples 材质展厅",
            "Reflections 光照与金属/粗糙度 PBR 展台",
            "UE 5.5.1",
            TAG_UE5,
        ),
    ]

    rest_specs = [
        (
            os.path.join(EV, r"U3D-02\screenshots\soak_02_r5psoak2\shot_0011_357s.png"),
            (185, 0, 2332, 1206),
            True,
            (0.5, 0.5),
            "BoatAttack 海湾竞速",
            "URP 水面折射与彩烟拖尾 · 3600s 长稳 PASS",
            "Unity URP",
            TAG_UNITY_URP,
        ),
        (
            os.path.join(EV, r"UE5-05\screenshots\soak_3600s_01\shot_0041_1283s.png"),
            (0, 1520, 1206, 2198),
            False,
            (0.5, 0.5),
            "UE5 Chaos 跑车（Vehicle）",
            "金属烤漆与车身反射 · 3600s 长稳 PASS",
            "UE 5.5.1",
            TAG_UE5,
        ),
        (
            os.path.join(LYRA, r"soak_3600s_01\shot_0095_2989s.png"),
            (0, 980, 1206, 1658),
            False,
            (0.5, 0.5),
            "Lyra Starter Game 旗舰",
            "科幻全息大厅 · 双源混合 Shader 库修复 · 3600s PASS",
            "UE 5.5 Lyra",
            TAG_LYRA,
        ),
        (
            os.path.join(EV, r"UE5-06\screenshots\soak_2700s_01\shot_0052_2516s.png"),
            (0, 1000, 1206, 1678),
            False,
            (0.5, 0.5),
            "UE5 StarterContent PBR",
            "MobileHDR 折射与黄色桌椅材质 · 2700s PASS",
            "UE 5.5.1",
            TAG_UE5,
        ),
        (
            os.path.join(EV, r"UE5-02\screenshots\screenshots_kept\shot_0003_383s.png"),
            (0, 700, 1206, 1378),
            False,
            (0.5, 0.5),
            "UE5 ThirdPerson (Manny)",
            "Manny 高精度骨骼网格渲染 · 1800s PASS",
            "UE 5.5.1",
            TAG_UE5,
        ),
        (
            os.path.join(EV, r"UE4-06\screenshots\soak_3600_01\shot_0003_102s.png"),
            (0, 980, 1206, 1658),
            False,
            (0.5, 0.5),
            "UE4 Mobile StarterContent",
            "立体云海与阳光 PBR · 3600s 长稳 PASS",
            "UE 4.27.2",
            TAG_UE4,
        ),
        (
            os.path.join(EV, r"U3D-06\screenshots\soak_02_r4psoak\shot_0013_429s.png"),
            (0, 950, 1206, 1628),
            False,
            (0.5, 0.5),
            "Trash Dash 跑酷",
            "URP 3D 街区跑酷关卡 · 3600s 长稳 PASS",
            "Unity 2022",
            TAG_UNITY,
        ),
        (
            os.path.join(EV, r"U3D-03\screenshots\soak_02_r3psoak2\shot_0110_3618s.png"),
            (0, 170, 1206, 848),
            False,
            (0.5, 0.5),
            "Chop Chop 官方冒险",
            "URP 卡通奇幻美术 · 3600s 长稳 PASS",
            "Unity 2022",
            TAG_UNITY,
        ),
        (
            os.path.join(EV, r"U3D-07\screenshots\soak_01_r2soak\shot_0029_1331s.png"),
            (0, 560, 1206, 1238),
            False,
            (0.5, 0.5),
            "2D Lights 动态光影",
            "2D 法线贴图与多色体积光锥 · 2700s PASS",
            "URP 2D",
            TAG_UNITY_URP,
        ),
        (
            os.path.join(EV, r"UE4-01\screenshots\manual_shot_latest.png"),
            (0, 1320, 1206, 1998),
            False,
            (0.5, 0.5),
            "UE4 Paper2D 横版卷轴",
            "2D 精灵与悬浮平台关卡 · 1800s PASS",
            "UE 4.27.2",
            TAG_UE4,
        ),
        (
            os.path.join(EV, r"UE4-04\screenshots\soak_2700_01\shot_0059_1840s.png"),
            (0, 1000, 1206, 1678),
            False,
            (0.5, 0.5),
            "UE4 C++ ThirdPerson",
            "C++ 源码编译第三人称角色 · 2700s PASS",
            "UE 4.27.2",
            TAG_UE4,
        ),
        (
            os.path.join(EV, r"UE4-05\screenshots\soak_2700_01\shot_0001_35s.png"),
            (0, 800, 1206, 1478),
            False,
            (0.5, 0.5),
            "UE4 TopDown 光影",
            "俯视角迷宫与实时阴影 · 2700s PASS",
            "UE 4.27.2",
            TAG_UE4,
        ),
    ]

    for idx, spec in enumerate(row1_specs):
        cx = PAD_X + idx * (CW1 + GAP)
        draw_card(canvas, draw, spec, cx, HEADER_H, CW1, IW1, IH1, CARD_H1,
                  f_card_title_lg, f_card_sub_lg, f_badge, pad=PAD1)

    y2 = HEADER_H + CARD_H1 + ROW_GAP
    for idx, spec in enumerate(row2_specs):
        cx = PAD_X + idx * (CW3 + GAP)
        draw_card(canvas, draw, spec, cx, y2, CW3, IW3, IH3, CARD_H3,
                  f_card_title, f_card_sub, f_badge_sm, pad=PAD3)

    for idx, spec in enumerate(rest_specs):
        r, c = divmod(idx, 3)
        cx = PAD_X + c * (CW3 + GAP)
        cy = y2 + CARD_H3 + ROW_GAP + r * (CARD_H3 + ROW_GAP)
        draw_card(canvas, draw, spec, cx, cy, CW3, IW3, IH3, CARD_H3,
                  f_card_title, f_card_sub, f_badge_sm, pad=PAD3)

    footer_text = "全部 17 款均由 XCodeCross 在纯 Windows 环境交叉编译、打包与 rcodesign 签名（AST BuildPlan / Unity Route B / UBT 交叉链），部署至 Apple M4（iOS 26.5 Simulator / macOS arm64）实跑采集 · 一游一图零重复"
    fb = draw.textbbox((0, 0), footer_text, font=f_footer)
    fw = fb[2] - fb[0]
    draw.text(((W - fw) // 2, H - 34), footer_text, font=f_footer, fill=(120, 130, 142, 255))

    final_img = canvas.convert("RGB")
    for out in [OUT_MAIN] + OUT_ALIASES:
        final_img.save(out, format="PNG", optimize=True)
        size_kb = os.path.getsize(out) / 1024.0
        print(f"Saved: {out} ({final_img.size[0]}x{final_img.size[1]}, {size_kb:.1f} KB)")


if __name__ == "__main__":
    main()

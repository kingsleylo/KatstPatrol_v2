"""Generate a reproducible synthetic photogrammetry fixture. Does not touch user folders."""

import json
from pathlib import Path
import math
import random

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / "data" / "DEMO"
random.seed(21)
rng = np.random.default_rng(21)
first = ROOT / "2026-05-08"
after = ROOT / "2026-05-21"
for f in [
    first / "images",
    after / "images",
    first / "models",
    first / "geometry",
    first / "kml",
    first / "AT",
]:
    f.mkdir(parents=True, exist_ok=True)


def save(path, d):
    path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


save(
    ROOT / "pit.json",
    dict(
        title="青岚天坑",
        region="喀斯特地貌教学样区",
        owner="演示巡护队",
        note="合成教学场景，非实测数据。原始影像、坐标和处置过程均用于功能演练。",
    ),
)
save(
    first / "mission.json", dict(note="初查 / 合成场景", device="虚拟相机", crs="局部米制，Z 向上")
)
save(after / "mission.json", dict(note="复查 / 合成场景", device="虚拟相机"))
(first / "kml" / "boundary.kml").write_text(
    """<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<Placemark><name>示例边界</name><Polygon><outerBoundaryIs><LinearRing><coordinates>110,30 110.001,30.0001 110.0014,30.0009 110.0007,30.0012 109.9999,30.0008 110,30</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>
<Placemark><name>示例航迹</name><LineString><coordinates>110.0002,30.0002 110.0001,30.00075 110.0004,30.00085 110.0005,30.00025 110.0008,30.00035 110.0008,30.00087 110.0011,30.00083 110.001,30.0004</coordinates></LineString></Placemark></Document></kml>""",
    encoding="utf8",
)


def noise(k, n):
    return cv2.resize(rng.normal(size=(k, k)).astype("f"), (n, n), interpolation=cv2.INTER_CUBIC)


N = 1601
v = np.linspace(-32, 32, N, dtype="f")
x, y = np.meshgrid(v, -v)
a = np.arctan2(y, x)
r = np.hypot(x, y * 1.12) * (
    1 + 0.072 * np.sin(4 * a) + 0.046 * np.cos(7 * a) + 0.032 * np.sin(11 * a)
)
r += noise(10, N) * 0.8 + noise(36, N) * 0.36
s = np.clip((r - 9) / 15, 0, 1)
grass = noise(17, N) * 0.65 + noise(58, N) * 0.45 + noise(180, N) * 0.28 + noise(390, N) * 0.18
rough = sum(
    noise(k, N) * m for k, m in [(12, 1.2), (33, 0.70), (80, 0.36), (168, 0.17), (660, 0.06)]
)
z = (
    (s * s * (3 - 2 * s)) * (16 + 0.16 * y + 2 * np.cos(2 * a))
    + 0.5 * np.sin(r * 3) * s
    + rough * (0.10 + 0.8 * s)
)
z += 0.6 * grass.clip(0) * s
z[r < 7] = 0.01 * y[r < 7]
z[(abs(x + 2) < 2) & (abs(y - 1) < 1)] += 0.30
gy, gx = np.gradient(z, 0.04)
shade = np.clip((0.85 - 0.45 * gx - 0.26 * gy) / np.sqrt(1 + gx**2 + gy**2), -0.2, 1)
rock = np.array([141, 133, 115])[None, None, :] + rough[:, :, None] * 7
green = np.array([76, 111, 57])[None, None, :] + grass[:, :, None] * np.array([18, 12, 5])
w = np.clip((grass + 0.24 + (s > 0.91) * 0.75 - (s < 0.2) * 0.72) * 2 + 0.2, 0, 1)
texture = (rock * (1 - w[:, :, None]) + green * w[:, :, None]) * (
    0.68 + 0.51 * shade[:, :, None]
) + rng.normal(0, 8, (N, N, 1))
texture = np.clip(texture, 0, 255).astype("uint8")
field = Image.fromarray(texture)
pen = ImageDraw.Draw(field)
for _ in range(37000):
    i, j = random.randrange(N), random.randrange(N)
    lr = random.uniform(1, 5)
    if w[j, i] < 0.5:
        lr *= 0.4
    col = texture[j, i].astype(int)
    for delta, offset in [(-25, 1), (15, -1)]:
        pen.ellipse(
            (i - lr + offset, j - lr + offset, i + lr + offset, j + lr + offset),
            fill=tuple(np.clip(col + delta, 0, 255)),
        )


def patch(center, kind, clear=False):
    n = 1152
    im = field.crop((center[0] - 135, center[1] - 135, center[0] + 135, center[1] + 135)).resize(
        (n, n), Image.Resampling.BICUBIC
    )
    p = ImageDraw.Draw(im)
    for i in range(3300):
        u = random.randrange(n)
        v = random.randrange(n)
        rr = random.uniform(0.7, 7)
        col = np.array(im.getpixel((u, v)))
        for q, d in [(1, -25), (-1, 12)]:
            p.ellipse(
                (u - rr + q, v - rr + q, u + rr + q, v + rr + q),
                fill=tuple(np.clip(col + d, 0, 255)),
            )
    bare = im.copy()
    for i in range(75):
        u = random.gauss(n / 2, 72)
        v = random.gauss(n / 2, 36)
        if abs(u - n / 2) > 164 or abs(v - n / 2) > 77:
            continue
        size = random.randint(14, 39)
        col = random.choice(
            [
                (211, 225, 219),
                (234, 227, 197),
                (43, 103, 174),
                (24, 126, 167),
                (226, 100, 37),
                (235, 235, 223),
            ]
        )
        if kind == 2:
            col = random.choice([(220, 108, 48), (221, 94, 39), (197, 127, 81), (180, 172, 155)])

        def color(k):
            return tuple(max(0, min(255, j + k)) for j in col)

        t = random.random() * 6.28

        def quad(dx, dy):
            return [
                (
                    u + dx + size * (a * math.cos(t) - b * math.sin(t)),
                    v + dy + size * (a * math.sin(t) + b * math.cos(t)),
                )
                for a, b in [(-1, -0.57), (1, -0.57), (1, 0.57), (-1, 0.57)]
            ]

        p.polygon(quad(6, 9), fill=color(-105))
        q = quad(0, 0)
        p.polygon(q, fill=color(-24))
        p.line(q[:3], fill=color(22), width=3)
        p.line([(q[0][0] + 4, q[0][1] + 5), (q[2][0] - 3, q[2][1] - 3)], fill=color(-46), width=2)

    def process(pic):
        arr = np.asarray(pic).astype("f") + rng.normal(0, 4.5, (n, n, 1))
        return Image.fromarray(np.clip(arr, 0, 255).astype("uint8"))

    im = process(im)
    bare = process(bare)
    field.paste(im.resize((270, 270)), (center[0] - 135, center[1] - 135))
    return im, bare


one, clean = patch((750, 775), 1)
two, _ = patch((941, 895), 2)
for img, file in [
    (one, first / "images" / "01_A.jpg"),
    (one.rotate(26, resample=Image.Resampling.BICUBIC), first / "images" / "02_B.jpg"),
    (two, first / "images" / "03_C.jpg"),
    (clean, after / "images" / "04_D.jpg"),
]:
    img.crop((96, 216, 1056, 936)).save(file, quality=94)
field.save(first / "models" / "surface.jpg", quality=95)
(first / "models" / "pit.mtl").write_text("newmtl rock\nKa 1 1 1\nKd 1 1 1\nmap_Kd surface.jpg\n")
sub = 8
nn = (N - 1) // sub + 1
with (first / "models" / "pit.obj").open("w") as file:
    file.write("mtllib pit.mtl\nusemtl rock\n")
    for j in range(nn):
        for i in range(nn):
            file.write(
                f"v {v[i * sub]:.3f} {-v[j * sub]:.3f} {z[j * sub, i * sub]:.3f}\nvt {i / (nn - 1):.5f} {1 - j / (nn - 1):.5f}\n"
            )
    for j in range(nn - 1):
        for i in range(nn - 1):
            k = j * nn + i + 1
            for triple in [(k, k + nn, k + nn + 1), (k, k + nn + 1, k + 1)]:
                file.write("f " + " ".join(f"{a}/{a}" for a in triple) + "\n")
# Exact test geometry: 4 x 2 x 0.30 m over a 1% slope.
for fn, fill in [("surface", True), ("base", False)]:
    with (first / "geometry" / (fn + ".csv")).open("w") as f:
        f.write("x,y,z\n")
        for i in range(-60, 21):
            for j in range(-20, 41):
                x0 = (i + 0.5) / 10
                y0 = (j + 0.5) / 10
                h = 0.01 * y0 + 0.30 * int(fill and -4 < x0 < 0 and 0 < y0 < 2)
                f.write(f"{x0:.2f},{y0:.2f},{h:.5f}\n")
save(
    first / "AT" / "cameras.json",
    {
        "images/01_A.jpg": dict(
            size=[960, 720],
            model="models/pit.obj",
            K=[[1280, 0, 480], [0, 1280, 360], [0, 0, 1]],
            R=[[1, 0, 0], [0, -1, 0], [0, 0, -1]],
            C=[-2, 1, 12.31],
            dist=[0] * 5,
        )
    },
)

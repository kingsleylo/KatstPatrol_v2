"""Metric geometry only. XY horizontal, Z up. No implicit georeferencing."""

import json
import math
from functools import lru_cache

import cv2
import laspy
import numpy as np
import trimesh

from .store import under, folder, read_json, hashfile

MAX_POINTS = 8_000_000


def asset(m, rel, group="geometry"):
    if rel not in json.loads(m["assets"])[group]:
        raise ValueError("请先扫描并选择可用的三维文件")
    return under(folder(m), rel)


@lru_cache(maxsize=2)
def _load(f, mtime, size):
    ext = f.suffix.lower()
    if ext == ".las":
        with laspy.open(f) as ls:
            if ls.header.point_count > MAX_POINTS:
                raise ValueError("点云超过 800 万点，请先裁切到目标区域")
            a = ls.read().xyz
    elif ext in [".obj", ".ply"]:
        a = np.asarray(
            trimesh.load(str(f), process=False, force="mesh", skip_materials=True).vertices
        )
        if not len(a) and ext == ".ply":
            a = np.asarray(trimesh.load(str(f), process=False).vertices)
    else:
        with f.open(encoding="utf-8-sig") as fp:
            line = fp.readline()
            sep = "," if "," in line else None
            try:
                list(map(float, line.split(sep)[:3]))
                header = 0
            except ValueError:
                header = 1
            fp.seek(0)
            a = np.loadtxt(
                fp,
                delimiter=sep,
                usecols=(0, 1, 2),
                skiprows=header,
                max_rows=MAX_POINTS + 1,
                ndmin=2,
            )
    if len(a) > MAX_POINTS:
        raise ValueError("几何数据超过 800 万点，请裁切后再试")
    a = np.asarray(a, dtype=np.float64)
    a = a[np.isfinite(a).all(axis=1)]
    if len(a) < 3:
        raise ValueError("有效点不足")
    return a


def points(m, rel):
    f = asset(m, rel)
    stat = f.stat()
    return _load(f, stat.st_mtime_ns, stat.st_size)


def preview(m, rel, count=85000):
    a = points(m, rel)
    low, high = a.min(axis=0), a.max(axis=0)
    origin = (low + high) / 2
    sample = a[:: max(1, math.ceil(len(a) / count))]
    return {
        "origin": origin.tolist(),
        "low": low.tolist(),
        "high": high.tolist(),
        "n": len(a),
        "xyz": np.round(sample - origin, 4).tolist(),
    }


def area(poly):
    x, y = poly.T
    return abs(x @ np.roll(y, -1) - y @ np.roll(x, -1)) / 2


def simple(p):
    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    n = len(p)
    for i in range(n):
        a, b = p[i - 1], p[i]
        if np.allclose(a, b, rtol=0, atol=1e-8):
            return False
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = p[j - 1], p[j]
            if np.any(np.maximum(a, b) < np.minimum(c, d)) or np.any(
                np.maximum(c, d) < np.minimum(a, b)
            ):
                continue
            if cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0:
                return False
    return True


def grid(a, x0, y0, nx, ny, step):
    ix = np.floor((a[:, 0] - x0) / step + 1e-8).astype(np.int64)
    iy = np.floor((a[:, 1] - y0) / step + 1e-8).astype(np.int64)
    ok = (ix >= 0) & (ix < nx) & (iy >= 0) & (iy < ny)
    ids = iy[ok] * nx + ix[ok]
    cnt = np.bincount(ids, minlength=nx * ny)
    sums = np.bincount(ids, weights=a[ok, 2], minlength=nx * ny)
    return np.divide(sums, cnt, out=np.full(nx * ny, np.nan), where=cnt > 0).reshape(ny, nx)


def measure(m, surface, base, polygon, step, noise):
    poly = np.array(polygon, dtype=float)
    if not 3 <= len(poly) <= 200 or poly.shape[1:] != (2,) or not np.isfinite(poly).all():
        raise ValueError("请圈选 3 至 200 个有效的平面点")
    if np.abs(poly).max() > 1e10:
        raise ValueError("坐标绝对值过大，请换算为米制局部坐标")
    origin = poly.min(axis=0)
    poly = poly - origin
    if not simple(poly) or area(poly) < 4 * step**2:
        raise ValueError("选区交叉、过小或有重复点，请重画或减小网格")
    nx, ny = (math.ceil(v / step) for v in poly.max(axis=0))
    if nx * ny > 1_000_000:
        raise ValueError("选区网格过多，请增大步长或缩小选区")
    # Use cell centers in a translated local frame to avoid large-coordinate cancellation.
    x0, y0 = origin
    xs = (np.arange(nx) + 0.5) * step
    ys = (np.arange(ny) + 0.5) * step
    inside = np.zeros((ny, nx), bool)
    for (ax, ay), (bx, by) in zip(poly, np.roll(poly, 1, axis=0)):
        if ay == by:
            continue
        where = (ys > min(ay, by)) & (ys <= max(ay, by))
        inside[where] ^= xs[None, :] < (ax + (ys[where, None] - ay) * (bx - ax) / (by - ay))
    if not inside.any():
        raise ValueError("选区没有有效网格中心")
    cloud = points(m, surface)
    z = grid(cloud, x0, y0, nx, ny, step)
    result = dict(
        surface=surface,
        base=base,
        polygon=polygon,
        grid=step,
        noise=noise,
        area=round(float(area(poly)), 5),
        volume=None,
        method="双期高差" if base else "邻域拟合",
        source_sha=hashfile(asset(m, surface)),
    )
    if base:
        result["base_sha"] = hashfile(asset(m, base))
        if result["source_sha"] == result["base_sha"]:
            raise ValueError("底面与表面不能是同一份数据")
        z0 = grid(points(m, base), x0, y0, nx, ny, step)
    else:
        pad = max(3, min(30, int(0.2 * max(nx, ny))))
        full = grid(cloud, x0 - pad * step, y0 - pad * step, nx + 2 * pad, ny + 2 * pad, step)
        ring = np.pad(inside.astype(np.uint8), pad)
        rim = (
            (cv2.dilate(ring, np.ones((2 * pad + 1, 2 * pad + 1), np.uint8)) > 0)
            & (ring == 0)
            & np.isfinite(full)
        )
        iy, ix = np.where(rim)
        if (
            len(ix) < 20
            or ix.min() >= pad
            or ix.max() < nx + pad
            or iy.min() >= pad
            or iy.max() < ny + pad
        ):
            return {**result, "reason": "周边裸地不足，无法从四周拟合参考底面"}
        design = np.column_stack(
            ((ix + 0.5 - pad) * step, (iy + 0.5 - pad) * step, np.ones(len(ix)))
        )
        heights = full[iy, ix]
        use = np.ones(len(ix), bool)
        check = np.arange(len(ix)) % 5 == 0
        use[check] = False
        for _ in range(4):
            if use.sum() < 10 or np.linalg.matrix_rank(design[use]) < 3:
                return {**result, "reason": "邻域支撑点不足"}
            coef = np.linalg.lstsq(design[use], heights[use], rcond=None)[0]
            residual = np.abs(design @ coef - heights)
            use = (residual <= max(noise, 3 * np.median(residual[use]), 1e-7)) & ~check
        err = float(np.sqrt(np.mean(residual[check] ** 2)))
        result.update(check_rmse=round(err, 5), plane=coef.tolist())
        if err > noise:
            return {**result, "reason": "留出裸地点的拟合误差超过设置的高程容差"}
        z0 = coef[0] * xs[None, :] + coef[1] * ys[:, None] + coef[2]
    valid = inside & np.isfinite(z) & np.isfinite(z0)
    coverage = float(valid.sum() / inside.sum())
    result.update(
        coverage=round(coverage, 5),
        cells=int(valid.sum()),
        grid_area=round(float(inside.sum() * step**2), 5),
    )
    if coverage < 0.9:
        return {**result, "reason": "双面有效覆盖低于 90%，请补充几何数据或调整网格"}
    dh = (z - z0)[valid]
    if np.percentile(dh, 90) <= noise:
        return {**result, "reason": "有效高差与噪声相当，无法可靠估量"}
    vol = lambda delta: round(float(np.maximum(0, dh + delta).sum() * step**2), 5)
    return {
        **result,
        "volume": vol(0),
        "range": [vol(-noise), vol(noise)],
        "reason": "仅累计有效网格，范围为底面上下浮动的敏感性结果",
    }


def cast(vertices, faces, origin, direction):
    # Nearest positive two-sided Möller–Trumbore hit, in bounded-memory blocks.
    best = np.inf
    for start in range(0, len(faces), 80000):
        a, b, c = vertices[faces[start : start + 80000]].transpose(1, 0, 2)
        e1, e2 = b - a, c - a
        h = np.cross(direction, e2)
        dot = lambda a, b: np.einsum("ij,ij->i", a, b)
        det = dot(e1, h)
        det[np.abs(det) < 1e-10] = np.nan
        s = origin - a
        u = dot(s, h) / det
        q = np.cross(s, e1)
        v = np.einsum("j,ij->i", direction, q) / det
        t = dot(e2, q) / det
        ok = (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0)
        if ok.any():
            best = min(best, t[ok].min())
    return None if not np.isfinite(best) else origin + best * direction


def project(m, row, box, model):
    file = asset(m, model, "models")
    if file.suffix.lower() not in {".obj", ".ply"}:
        raise ValueError("自动投影需要与相机同坐标的 OBJ / PLY 三角网格")
    cams = read_json(under(folder(m), "AT/cameras.json"), {})
    cam = cams.get(row["path"])
    if not cam or cam.get("size") != [row["w"], row["h"]] or cam.get("model") != model:
        raise ValueError("相机未匹配，请核对 AT/cameras.json 中的路径、宽高、网格")
    if not all(key in cam for key in ("K", "R", "C")):
        raise ValueError("相机缺少 K、R 或 C")
    K = np.asarray(cam["K"], float).reshape(3, 3)
    R = np.asarray(cam["R"], float).reshape(3, 3)
    C = np.asarray(cam["C"], float).reshape(3)
    if (
        not np.allclose(R @ R.T, np.eye(3), atol=1e-4)
        or np.linalg.det(R) < 0.99
        or min(K[0, 0], K[1, 1]) <= 0
    ):
        raise ValueError("相机矩阵无效")
    mesh = trimesh.load(str(file), force="mesh", process=False, skip_materials=True)
    x, y, u, v = box
    pix = np.asarray(
        [
            [(x + u) / 2 + a * (u - x), (y + v) / 2 + b * (v - y)]
            for a, b in [(0, 0), (0.2, 0), (-0.2, 0), (0, 0.2), (0, -0.2)]
        ]
    )
    rays = cv2.undistortPoints(pix, K, np.array(cam.get("dist", [0] * 5), float)).reshape(-1, 2)
    hits = [
        cast(np.asarray(mesh.vertices), np.asarray(mesh.faces), C, R.T @ np.r_[r, 1.0])
        for r in rays
    ]
    if hits[0] is None or sum(h is not None for h in hits) < 3:
        raise ValueError("中心未命中或有效射线不足，请手动落点")
    return {
        "xyz": hits[0].tolist(),
        "hits": [h.tolist() for h in hits if h is not None],
        "max_spread": round(
            float(max(np.linalg.norm(h - hits[0]) for h in hits if h is not None)), 3
        ),
    }

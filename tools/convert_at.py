"""Convert the perspective / XRightYDown / rotation matrix subset of BlocksExchange XML."""

import argparse
from pathlib import Path
from collections import defaultdict
import json
import numpy as np
from defusedxml import ElementTree
from PIL import Image


def calibration(group, tangent):
    if group.findtext("CameraModelType", "Perspective") != "Perspective":
        raise ValueError("仅支持透视相机")
    if group.findtext("CameraOrientation", "XRightYDown") != "XRightYDown":
        raise ValueError("请先按 XRightYDown 重新导出相机")
    if group.find("PrincipalPoint/xmm") is not None:
        raise ValueError("请导出像素主点")
    w = int(group.findtext("ImageDimensions/Width"))
    h = int(group.findtext("ImageDimensions/Height"))
    if group.findtext("FocalLengthPixels"):
        f = float(group.findtext("FocalLengthPixels"))
    elif group.findtext("PixelSize"):
        f = float(group.findtext("FocalLength")) / float(group.findtext("PixelSize"))
    else:
        f = float(group.findtext("FocalLength")) * max(w, h) / float(group.findtext("SensorSize"))
    px = float(group.findtext("PrincipalPoint/x", str((w - 1) / 2)))
    py = float(group.findtext("PrincipalPoint/y", str((h - 1) / 2)))
    k1, k2, p1, p2, k3 = [
        float(group.findtext("Distortion/" + key, "0")) for key in ["K1", "K2", "P1", "P2", "K3"]
    ]
    if (p1 or p2) and tangent is None:
        raise ValueError("存在切向畸变，请在核实标定系数约定后指定 --tangent direct 或 swap")
    if tangent == "swap":
        p1, p2 = p2, p1
    return dict(size=[w, h], K=[[f, 0, px], [0, f, py], [0, 0, 1]], dist=[k1, k2, p1, p2, k3])


def convert(batch, model, origin, tangent=None, xml="AT/BlocksExchange.xml"):
    if not (batch / model).is_file() or not model.startswith("models/"):
        raise ValueError("模型路径应相对于批次目录，以 models/ 开头")
    imgs = defaultdict(list)
    for p in (batch / "images").rglob("*"):
        if p.is_file():
            imgs[p.name.casefold()].append(p)
    result = {}
    skip = 0
    for _, g in ElementTree.iterparse(str(batch / xml), events=["end"]):
        g.tag = g.tag.split("}")[-1]
        if g.tag == "TiePoint":
            g.clear()
        if g.tag != "Photogroup":
            continue
        cal = calibration(g, tangent)
        for photo in g.findall("Photo"):
            txt = photo.findtext("ImagePath", "").replace(chr(92), "/")
            match = imgs.get(txt.split("/")[-1].casefold(), [])
            if not match or photo.find("Pose/Rotation/M_00") is None:
                skip += 1
                continue
            if len(match) != 1:
                raise ValueError(f"重名照片 {txt}")
            path = match[0]
            rel = path.relative_to(batch).as_posix()
            if rel in result:
                raise ValueError(f"重复相机 {rel}")
            with Image.open(path) as im:
                if list(im.size) != cal["size"] or im.getexif().get(274, 1) != 1:
                    raise ValueError("图像方向或尺寸不符 " + rel)
            R = np.array(
                [
                    [float(photo.findtext(f"Pose/Rotation/M_{i}{j}")) for j in range(3)]
                    for i in range(3)
                ]
            )
            C = np.array([float(photo.findtext("Pose/Center/" + k)) for k in "xyz"]) - np.asarray(
                origin
            )
            if not np.allclose(R @ R.T, np.eye(3), atol=1e-4) or np.linalg.det(R) < 0.99:
                raise ValueError("旋转矩阵无效 " + rel)
            result[rel] = dict(**cal, model=model, R=R.tolist(), C=C.tolist())
        g.clear()
    if not result:
        raise ValueError("未匹配相机，请核对文件名、旋转矩阵与照片尺寸")
    dest = batch / "AT" / "cameras.json"
    text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
    with dest.open("x", encoding="utf8") as out:
        out.write(text)
    print(f"转换 {len(result)}，跳过 {skip}。请核对坐标原点与已知点，重新扫描目录。")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("batch", type=Path)
    p.add_argument("--model", required=True)
    p.add_argument(
        "--origin", nargs=3, type=float, required=True, help="mesh origin in AT coordinates"
    )
    p.add_argument("--xml", default="AT/BlocksExchange.xml")
    p.add_argument("--tangent", choices=["direct", "swap"])
    a = p.parse_args()
    convert(**vars(a))

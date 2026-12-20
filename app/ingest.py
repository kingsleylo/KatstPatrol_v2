"""Index files without changing original data. KMZ is read in memory, never extracted."""

import zipfile
import threading
from defusedxml import ElementTree as ET
from PIL import Image, ImageOps
import numpy as np
import cv2
from .store import (
    DATA,
    FOLDERS,
    CLOUD,
    PICTURES,
    get,
    uid,
    dump,
    under,
    name,
    connect,
    hashfile,
    read_json,
    folder,
)

scan_lock = threading.Lock()
MAX_KML = 20_000_000


def parse_map(file):
    if file.suffix.lower() == ".kmz":
        with zipfile.ZipFile(file) as z:
            docs = [i for i in z.infolist() if i.filename.lower().endswith(".kml")]
            if not docs or sum(i.file_size for i in docs) > MAX_KML:
                raise ValueError("KMZ 没有 KML 或文件过大")
            xml = [z.read(i) for i in docs]
    else:
        if file.stat().st_size > MAX_KML:
            raise ValueError("KML 超过 20 MB")
        xml = [file.read_bytes()]
    feats = []
    for content in xml:
        root = ET.fromstring(content)
        for node in root.iter():
            node.tag = node.tag.split("}")[-1]
        for place in root.iter("Placemark"):
            title = place.findtext("name") or file.stem
            for n in place.iter():
                if n.tag == "Model":
                    feats.append(
                        dict(label=title, kind="Model", href=n.findtext("Link/href"), coords=[])
                    )
                elif n.tag in ("Point", "LineString", "Polygon"):
                    coords = []
                    for xyz in (n.findtext(".//coordinates") or "").split():
                        v = list(map(float, xyz.split(",")[:2]))
                        if len(v) == 2 and abs(v[0]) <= 180 and abs(v[1]) <= 90:
                            coords.append(v)
                    if coords:
                        feats.append(dict(label=title, kind=n.tag, coords=coords))
    return feats


def open_img(row, m=None):
    if m is None:
        with connect() as db:
            m = get(db, "missions", row["mid"])
    f = under(folder(m), row["path"])
    if not row["active"] or not f.is_file() or hashfile(f) != row["sha"]:
        raise ValueError("原始影像已移动或更新，请重新扫描，历史文件需从备份还原")
    with Image.open(f) as raw:
        return ImageOps.exif_transpose(raw).convert("RGB")


def inspect_img(f):
    with Image.open(f) as img:
        tags = img.getexif()
        meta = {
            k: str(tags.get(i, ""))
            for i, k in [(272, "camera"), (306, "date"), (274, "orientation"), (37386, "focal")]
        }
        im = ImageOps.exif_transpose(img)
        w, h = im.size
        im.thumbnail((1000, 1000))
        gray = np.asarray(im.convert("L"))
        score = cv2.Laplacian(gray, cv2.CV_64F).var()
        quality = (
            "过暗待查"
            if gray.mean() < 35
            else "偏亮待查"
            if gray.mean() > 235
            else "清晰度待查"
            if score < 18
            else "可预览"
        )
        meta.update(sharp=round(score, 1), light=round(float(gray.mean()), 1))
        return w, h, quality, dump(meta)


def paths(directory):
    return sorted(
        f
        for f in directory.rglob("*")
        if f.is_file()
        and not f.is_symlink()
        and f.resolve().is_relative_to(directory.resolve())
        and not f.name.startswith(".")
    )


def scan_one(db, sub, batch):
    pit = name(sub.name)
    mid = uid(pit, name(batch.name))
    groups = {
        k: paths(batch / k)
        for k in FOLDERS
        if (batch / k).is_dir() and not (batch / k).is_symlink()
    }
    groups = {
        k: [f for f in files if f.suffix.lower() not in {".txt", ".md", ".gitkeep"}]
        for k, files in groups.items()
    }
    if not any(groups.values()) and not (batch / "mission.json").exists():
        return
    attrs = read_json(under(sub, "pit.json"), {})
    meta = read_json(under(batch, "mission.json"), {})
    if not isinstance(attrs, dict) or not isinstance(meta, dict):
        raise ValueError("pit.json 和 mission.json 应为对象")
    db.execute(
        "INSERT OR IGNORE INTO pits VALUES(?,?,?,?,?)",
        (
            pit,
            attrs.get("title", pit),
            attrs.get("region", ""),
            attrs.get("owner", ""),
            attrs.get("note", ""),
        ),
    )
    rel = lambda f: f.relative_to(batch).as_posix()
    assets = {"models": [], "maps": [], "geometry": [], "at": [], "layers": []}
    warnings = []
    for f in groups.get("models", []):
        ext = f.suffix.lower()
        if f.name.lower() == "tileset.json":
            assets["models"].append(rel(f))
            try:
                root = read_json(f, {})["root"]
                stack = [root]
                missing = 0
                while stack:
                    n = stack.pop()
                    stack.extend(n.get("children", []))
                    entry = n.get("content", {})
                    u = entry.get("uri") or entry.get("url", "")
                    if u and not under(batch, f.parent / u).is_file():
                        missing += 1
                if missing:
                    warnings.append(f"{rel(f)} 有 {missing} 个本地子资源找不到")
            except Exception:
                warnings.append(f"{rel(f)} 的索引或资源路径需检查")
        elif ext in (".obj", ".glb", ".gltf", ".ply"):
            assets["models"].append(rel(f))
    assets["models"].sort(key=lambda x: (not x.lower().endswith("tileset.json"), x.count("/"), x))
    assets["textures"] = [rel(f) for f in groups.get("models", []) if f.suffix.lower() == ".mtl"]
    for f in groups.get("kml", []):
        if f.suffix.lower() in {".kml", ".kmz"}:
            try:
                layers = parse_map(f)
                if any(t["kind"] == "Model" for t in layers):
                    warnings.append("KML 引用了外部模型，请另放 3D Tiles 或 OBJ 到 models")
                assets["layers"] += layers
                assets["maps"].append(rel(f))
            except Exception as e:
                warnings.append(f"{f.name} 解析失败 {e}")
    assets["geometry"] = [rel(f) for f in groups.get("geometry", []) if f.suffix.lower() in CLOUD]
    assets["at"] = [rel(f) for f in groups.get("AT", [])]
    if not assets["models"] and not assets["geometry"]:
        warnings.append("缺少三维模型或点云，可先处理照片")
    if not assets["geometry"]:
        warnings.append("缺少估量数据，请放入 geometry")
    if "AT/cameras.json" not in assets["at"]:
        warnings.append("无标准化相机参数，使用手工落点")
    db.execute(
        """INSERT INTO missions VALUES(?,?,?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET
        assets=excluded.assets,meta=excluded.meta,warnings=excluded.warnings,active=1""",
        (mid, pit, batch.name, dump(meta), dump(assets), dump(warnings)),
    )
    hashes = set()
    for f in groups.get("images", []):
        if f.suffix.lower() not in PICTURES:
            continue
        try:
            sha = hashfile(f)
            if sha in hashes:
                warnings.append(f"忽略内容完全相同的影像 {f.name}")
                continue
            imgid = uid(mid, sha)
            if db.execute("SELECT 1 FROM images WHERE id=?", (imgid,)).fetchone():
                db.execute("UPDATE images SET active=1,path=? WHERE id=?", (rel(f), imgid))
            else:
                db.execute(
                    "INSERT INTO images VALUES(?,?,?,?,?,?,?,?,1,NULL)",
                    (imgid, mid, rel(f), sha, *inspect_img(f)),
                )
            hashes.add(sha)
        except Exception as e:
            warnings.append(f"{f.name} 读取失败 {e}")
    if not hashes:
        warnings.append("无可用原始影像")
    db.execute("UPDATE missions SET warnings=? WHERE id=?", (dump(warnings), mid))


def scan():
    errors = []
    with scan_lock, connect(True) as db:
        db.execute("UPDATE images SET active=0")
        db.execute("UPDATE missions SET active=0")
        for pit in sorted(DATA.iterdir()):
            if not pit.is_dir() or pit.is_symlink() or pit.name.startswith("."):
                continue
            for batch in sorted(pit.iterdir()):
                if not batch.is_dir() or batch.is_symlink() or batch.name.startswith("."):
                    continue
                db.execute("SAVEPOINT import_batch")
                try:
                    scan_one(db, pit, batch)
                except Exception as e:
                    db.execute("ROLLBACK TO import_batch")
                    errors.append(f"{pit.name}/{batch.name} {e}")
                db.execute("RELEASE import_batch")
    return errors

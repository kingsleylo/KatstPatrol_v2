"""将图像像素框转换为 YOLO 检测标签；不更改实际推理模型或观测来源。"""

from collections import defaultdict
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from .detect import validate_box
from .store import dump
from .palette import CATEGORIES, swatch


def format_row(index, box, w, h):
    x1, y1, x2, y2 = validate_box(box, w, h)
    coords = ((x1 + x2) / (2 * w), (y1 + y2) / (2 * h), (x2 - x1) / w, (y2 - y1) / h)
    return str(index) + " " + " ".join(f"{x:.9f}" for x in coords)


def label_zip(data):
    images = {
        i["id"]: i for i in data["images"] if i["mid"] == data["mission"]["id"] and i["active"]
    }
    boxes = defaultdict(list)
    extra = set()
    for b in data["boxes"]:
        if b["image"] not in images or b["state"] == "已排除":
            continue
        category = swatch(b["label"])["category"]
        if category not in CATEGORIES:
            extra.add(category)
        boxes[b["image"]].append((category, b))
    names = [*CATEGORIES, *sorted(extra)]
    ids = {n: k for k, n in enumerate(names)}
    buf = BytesIO()
    manifest = {
        "pit": data["pit"]["id"],
        "batch": data["mission"]["batch"],
        "classes": names,
        "images": [],
    }
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as z:
        z.writestr("classes.txt", "\n".join(names) + "\n")
        for key, items in boxes.items():
            im = images[key]
            name = f"labels/{key}.txt"
            lines = [
                format_row(ids[category], b["bbox"], im["w"], im["h"]) for category, b in items
            ]
            z.writestr(name, "\n".join(lines) + "\n")
            manifest["images"].append(
                dict(
                    path=im["path"],
                    sha256=im["sha"],
                    label_file=name,
                    width=im["w"],
                    height=im["h"],
                    records=[
                        {k: b[k] for k in ("id", "label", "state", "source", "issue")}
                        for _, b in items
                    ],
                )
            )
        z.writestr("manifest.json", dump(manifest))
        z.writestr(
            "README.txt",
            "当前批次有效框，含待复核候选。仅适合核对，训练前须完成复核。\n"
            "只导出有有效标注的影像对应的标签文件，不含原图。清单按行对应来源与复核状态。\n"
            "每行依次为类别编号、中心点 x、中心点 y、宽、高。编号从 0 开始，后四项相对于方向校正后的原图归一化。\n"
            "原图匹配见 manifest.json。将方向校正后的原图与标签命名为相同的主文件名。自定义类别编号以本包 classes.txt 为准。\n",
        )
    return buf.getvalue()

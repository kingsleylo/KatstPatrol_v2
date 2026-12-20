"""Independent labels vs unedited predictions. Box metrics only, IoU >= threshold."""

import json
from pathlib import Path
import argparse
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.detect import iou, validate_box


def evaluate(snapshot, truth, source, threshold=0.5):
    if not 0 < threshold <= 1:
        raise ValueError("IoU 阈值必须在 (0,1] 内")
    if not truth:
        raise ValueError("测试集为空")
    index = {r["batch"] + "/" + r["path"]: r for r in snapshot["images"] if r["active"]}
    tp = fp = fn = 0
    details = []
    for name, labels in truth.items():
        im = index[name]
        if not im["last_run"] or im["last_run"]["source"] != source:
            raise ValueError("未完成指定识别方式或最近一次识别不匹配 " + name)
        for lab in labels:
            validate_box(lab["bbox"], im["w"], im["h"])
        predictions = im["last_run"].get("objects")
        if predictions is None:
            raise ValueError("请重新识别以保存原始候选列表")
        matches = []
        for j, b in enumerate(predictions):
            for k, g in enumerate(labels):
                if g["label"] == b["label"]:
                    matches.append((iou(b["bbox"], g["bbox"]), j, k))
        used = set()
        correct = set()
        for value, j, k in sorted(matches, reverse=True):
            if value >= threshold and j not in used and k not in correct:
                used.add(j)
                correct.add(k)
        n = len(used)
        tp += n
        fp += len(predictions) - n
        fn += len(labels) - n
        details.append(dict(image=name, TP=n, FP=len(predictions) - n, FN=len(labels) - n))
    return dict(
        source=source,
        threshold=threshold,
        TP=tp,
        FP=fp,
        FN=fn,
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
        F1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        details=details,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("truth", type=Path)
    cli.add_argument("--source", required=True)
    cli.add_argument("--iou", type=float, default=0.5)
    a = cli.parse_args()
    load = lambda f: json.loads(f.read_text(encoding="utf-8-sig"))
    print(
        json.dumps(
            evaluate(load(a.archive), load(a.truth), a.source, a.iou), ensure_ascii=False, indent=2
        )
    )

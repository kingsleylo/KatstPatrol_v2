from io import BytesIO
from pathlib import Path
import re

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from reportlab.lib.colors import HexColor
from PIL import ImageDraw, ImageFont
from .palette import swatch
from .ingest import open_img
from .store import connect, rows, ROOT, dump

FONT = "STSong-Light"
pdfmetrics.registerFont(UnicodeCIDFont(FONT))
for f in [
    ROOT / "fonts" / "cn.ttf",
    Path("C:/Windows/Fonts/simhei.ttf"),
    Path("C:/Windows/Fonts/simsun.ttc"),
]:
    if f.is_file():
        try:
            pdfmetrics.registerFont(TTFont("PatrolCN", str(f), subfontIndex=0))
            FONT = "PatrolCN"
            break
        except Exception:
            pass


def annotated(im, boxes):
    """以原始像素绘制类别框，在图内为标签寻找尽量不相交的位置。"""
    pic = open_img(im)
    pen = ImageDraw.Draw(pic)
    width, height = pic.size
    unit = max(2, round(max(pic.size) / 340))
    size = max(13, round(max(pic.size) / 49))
    font = ImageFont.truetype(str(ROOT / "fonts" / "cn.ttf"), size)
    visible = [b for b in boxes if b["image"] == im["id"] and b["state"] != "已排除"]
    occupied = []
    for b in visible:
        x, y, r, q = b["bbox"]
        # Pillow 的右下角是闭区间。将边界夹在画面内，包括紧贴右下边缘的目标。
        rect = (x, y, r - 1, q - 1)
        color = swatch(b["label"])["color"]
        pen.rectangle(rect, outline="#172532", width=unit + 2)
        pen.rectangle(rect, outline=color, width=unit)

    def overlap(a, b):
        return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))

    for b in visible:
        x, y, r, q = b["bbox"]
        style = swatch(b["label"])
        name = " ".join(b["label"].split()) or "未知固废"
        prefix = f"W-{b['issue']:03d}" if b["issue"] else f"#{b['id']}"
        text = f"{prefix}  {name}"
        padding = unit * 2
        limit = min(width, max(220, width // 2)) - 2 * padding
        if font.getlength(text) > limit:
            while text and font.getlength(text + "…") > limit:
                text = text[:-1]
            text += "…"
        l, t, right, bottom = font.getbbox(text)
        tw = min(width, right - l + padding * 2)
        th = min(height, max(size, bottom - t) + padding * 2)
        candidates = []
        for ly in (y - th, q, y, q - th):
            if ly < 0 or ly + th > height:
                continue
            for lx in (x, r - tw):
                lx = min(max(0, lx), width - tw)
                candidates.append((lx, ly, lx + tw, ly + th))
        if not candidates:
            lx = min(x, width - tw)
            ly = min(y, height - th)
            candidates.append((lx, ly, lx + tw, ly + th))
        chosen = min(
            candidates,
            key=lambda a: (
                sum(overlap(a, old) for old in occupied),
                sum(overlap(a, other["bbox"]) for other in visible),
            ),
        )
        occupied.append(chosen)
        lx, ly, rx, by = chosen
        pen.rectangle((lx, ly, rx - 1, by - 1), fill=style["color"])
        pen.text(
            (lx + padding - l, ly + (th - bottom + t) // 2 - t), text, fill=style["ink"], font=font
        )
    return pic


def expand(data):
    result = dict(data)
    with connect() as db:
        result["revisions"] = rows(
            db,
            """SELECT e.* FROM box_edits e JOIN boxes b ON b.id=e.box
            JOIN images i ON i.id=b.image JOIN missions m ON m.id=i.mid WHERE m.pit=?""",
            data["pit"]["id"],
        )
    return result


def xlsx(data):
    wb = Workbook()
    wb.remove(wb.active)

    def sheet(title, headers, records):
        sh = wb.create_sheet(title)
        sh.append(headers)
        for r in records:
            line = []
            for x in r:
                if isinstance(x, (list, dict)):
                    x = dump(x)
                if isinstance(x, str):
                    x = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", x)
                    if x.lstrip().startswith(("=", "+", "-", "@")):
                        x = "'" + x
                line.append(x)
            sh.append(line)
        sh.freeze_panes = "A2"
        sh.auto_filter.ref = sh.dimensions
        for col in range(1, sh.max_column + 1):
            sh.column_dimensions[get_column_letter(col)].width = 25
        for cell in sh[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="126458")
        for row in sh.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="center")

    p = data["pit"]
    sheet(
        "天坑主档",
        ["编号", "名称", "区域", "责任单位", "备注"],
        [[p[k] for k in ("id", "title", "region", "owner", "note")]],
    )
    sheet(
        "问题清单",
        [
            "问题",
            "初查任务",
            "类别",
            "状态",
            "责任单位",
            "期限",
            "三维位置",
            "投影面积 m²",
            "体积 m³",
            "覆盖率",
            "估量依据",
            "更新时间",
        ],
        (
            [
                s["id"],
                s["mid"],
                s["label"],
                s["stage"],
                s["owner"],
                s["due"],
                s["point"],
                (s["volume"] or {}).get("area"),
                (s["volume"] or {}).get("volume"),
                (s["volume"] or {}).get("coverage"),
                s["volume"],
                s["updated"],
            ]
            for s in data["issues"]
        ),
    )
    for title, k, labels in [
        ("巡检任务", "history", "编号 批次 属性 在用 缺件"),
        ("影像索引", "images", "影像编号 任务 路径 SHA256 宽 高 质检 属性 在用 最近识别 批次"),
        ("识别记录", "boxes", "编号 影像 类别 像素坐标 理由 来源 状态 关联问题 时间 原始识别"),
        ("处置历史", "logs", "编号 问题 操作 姓名 说明 详细信息 时间"),
        ("标注修订", "revisions", "编号 标注 操作人 操作 类别 框 备注 时间"),
    ]:
        sheet(title, labels.split(), [list(a.values()) for a in data[k]])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def pdf(data):
    out = BytesIO()
    c = canvas.Canvas(out, pagesize=(595, 842))
    p = data["pit"]
    c.setTitle("天坑净眸 " + p["title"])

    def head():
        c.setFillColor(HexColor("#13483F"))
        c.rect(0, 780, 595, 62, fill=1, stroke=0)
        c.setFillColorRGB(1, 1, 1)
        c.setFont(FONT, 18)
        c.drawString(35, 803, "天坑净眸    一坑一档巡护报告")
        c.setFont(FONT, 10)
        c.drawRightString(560, 804, str(c.getPageNumber()))
        c.setFillColor(HexColor("#183D3C"))
        return 750

    y = head()

    def line(t, sz=11):
        nonlocal y
        for part in re.findall(r".{1,60}", str(t).replace("\n", " ")):
            while part:
                n = len(part)
                while n > 1 and pdfmetrics.stringWidth(part[:n], FONT, sz) > 520:
                    n -= 1
                if y < 47:
                    c.showPage()
                    y = head()
                c.setFont(FONT, sz)
                c.drawString(36, y, part[:n])
                part = part[n:]
                y -= sz + 8

    line(p["title"] + "    " + p["id"], 16)
    if p["id"] == "DEMO":
        line("合成教学数据，不能作为现场实测结果。")
    line(f"区域  {p['region']}      管护单位  {p['owner']}")
    line(p["note"])
    line("巡检记录", 14)
    for h in data["history"]:
        line(
            f"{h['batch']}    {len([i for i in data['images'] if i['mid'] == h['id'] and i['active']])} 张在用影像    {h['meta'].get('note', '')}"
        )
        for w in h["warnings"][:4]:
            line("提示  " + w, 9)
    line("问题与处置记录", 14)
    for s in data["issues"]:
        if y < 215:
            c.showPage()
            y = head()
        line(
            f"W-{s['id']:03}   {s['label']}    {s['stage']}    {s['owner'] or '未派单'}   {s['due'] or ''}",
            13,
        )
        pt = s["point"]
        line(
            "位置  "
            + (
                pt["kind"]
                + "    "
                + ", ".join(str(round(n, 5)) for n in pt["xyz"])
                + "    "
                + pt["model"]
                if pt
                else "待定位"
            ),
            10,
        )
        v = s["volume"] or {}
        line(
            f"面积 {v.get('area', '—')} m²    估算体积 {v['volume'] if v.get('volume') is not None else '未估'} m³    {v.get('method', '')}"
        )
        if v:
            coverage = f"{v['coverage']:.1%}" if "coverage" in v else "未知"
            vrange = " 至 ".join(map(str, v["range"])) + " m³" if "range" in v else "未估"
            line(f"有效覆盖 {coverage}    网格步长 {v['grid']} m    底面敏感性范围 {vrange}", 10)
            line(v.get("reason", ""), 9)
        photos = [b["image"] for b in data["boxes"] if b["issue"] == s["id"]]
        after = [
            e["extra"].get("image")
            for e in data["logs"]
            if e["issue"] == s["id"] and e["op"] == "通过"
        ]
        sel = [a[0] for a in (photos, after) if a]
        if sel and y < 185:
            c.showPage()
            y = head()
        for j, key in enumerate(sel):
            im = next((a for a in data["images"] if a["id"] == key), None)
            if not im:
                continue
            x = 36 + j * 265
            try:
                picture = annotated(im, data["boxes"])
                picture.thumbnail((640, 320))
                c.drawImage(
                    ImageReader(picture),
                    x,
                    y - 110,
                    width=245,
                    height=110,
                    preserveAspectRatio=True,
                )
            except Exception:
                c.setFont(FONT, 10)
                c.drawString(x, y - 40, "原始影像不可用")
            c.setFont(FONT, 8)
            c.drawString(
                x, y - 123, ("初查 " if not j else "复查 ") + im["batch"] + " " + im["path"][-25:]
            )
        if sel:
            y -= 144
        for e in reversed(data["logs"]):
            if e["issue"] == s["id"]:
                line(f"{e['at'][:16]}   {e['op']}  {e['actor']}   {e['note']}", 9)
        y -= 10
    line("体积为有效网格的堆积量估计，未估不代表零。详细数据和原图索引见配套工作簿。", 10)
    c.save()
    return out.getvalue()

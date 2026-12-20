"""统一类别色表。颜色是表现层属性，不改观测记录、原图或识别缓存。"""

import colorsys
from hashlib import sha256
import unicodedata

# 键的顺序也用于千问提示词和界面图例。修改色值后重启服务即可。
CATEGORIES = {
    "塑料包装": "#2185FF",
    "袋装混合堆": "#FF922B",
    "建筑碎料": "#FFE047",
    "金属废物": "#9349DF",
    "大件废物": "#00D8AD",
    "疑似容器": "#F03446",
    "未知固废": "#FF75C2",
}
# 原有教学标注与常用同义词，仅映射显示色，保留原始记录用词。
ALIASES = {
    "塑料垃圾": "塑料包装",
    "包装混合堆": "袋装混合堆",
    "混合垃圾": "袋装混合堆",
    "建筑垃圾": "建筑碎料",
    "疑似建筑碎料": "建筑碎料",
    "金属垃圾": "金属废物",
    "废金属": "金属废物",
    "大件垃圾": "大件废物",
    "疑似固废": "未知固废",
    "其他固废": "未知固废",
    "": "未知固废",
}


def swatch(label):
    """已知类固定配色。自定义标签按标准化名称生成颜色，跨进程保持一致。"""
    key = "".join(unicodedata.normalize("NFKC", str(label or "")).casefold().split())
    key = ALIASES.get(key, key)
    if key in CATEGORIES:
        color = CATEGORIES[key]
    elif key == "高饱和色斑":
        color = "#CFD8E2"  # 尚未定类的本地筛查结果
    else:
        digest = sha256(key.encode("utf-8")).digest()
        hue = int.from_bytes(digest[:2], "big") / 65536
        rgb = colorsys.hsv_to_rgb(hue, 0.60 + digest[2] / 900, 0.79 + digest[3] / 1250)
        color = "#" + "".join(f"{round(channel * 255):02X}" for channel in rgb)

    # 在彩色底上取对比度较高的黑色或白色文字。
    def linear(channel):
        s = channel / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = map(linear, bytes.fromhex(color[1:]))
    light = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return {"category": key, "color": color, "ink": "#000000" if light > 0.179 else "#FFFFFF"}

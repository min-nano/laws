"""新旧対照表の PDF から、改正する告示ごとに「改正後」「改正前」の段落を取り出す。"""
import io
import re
from collections import Counter

import pdfplumber

from . import jp
from .pdftext import Flow, drop_page_number, right_margin, group_lines, is_page_number, is_vertical, join_upright, rotate

HEAD = re.compile(r"改[　 ]*正[　 ]*(後|前)[　 ]*(?:欄)?")
TARGET = re.compile(r"[）)]?[^。]{0,20}の(?:一部|全部)を")


def rotate_edge(e, width):
    """罫線を、縦書きの文字と同じ座標に移す。返すのは（縦線か, 位置, 始まり, 終わり）。"""
    if width is None:
        if e["orientation"] == "v":
            return True, e["x0"], e["top"], e["bottom"]
        return False, e["top"], e["x0"], e["x1"]
    if e["orientation"] == "h":
        return True, e["top"], width - e["x1"], width - e["x0"]
    return False, width - e["x0"], e["top"], e["bottom"]


def merge(edges, tol=2):
    """同じ位置の切れ切れの線をつなぐ。→ [(位置, 始まり, 終わり)]"""
    out = []
    for pos, a, b in sorted((round(p), a, b) for p, a, b in edges):
        if out and abs(out[-1][0] - pos) <= tol and a <= out[-1][2] + 4:
            out[-1] = (out[-1][0], out[-1][1], max(out[-1][2], b))
        else:
            out.append((pos, a, b))
    return out


def heading_columns(lines):
    """「改正後」「改正前」の見出しの行 →（行の下端, 後の左端, 後の右端, 前の左端）"""
    for line in lines:
        compact = re.sub(r"[　 ]", "", line["text"])
        if compact in ("改正後改正前", "改正前改正後"):
            chars = sorted(line["chars"], key=lambda c: c["x0"])
            first, second = chars[:3], chars[3:6]
            bottom = max(c["bottom"] for c in chars)
            return bottom, first[-1]["x1"], second[0]["x0"], compact.startswith("改正後")
    return None


def sections(data):
    """→ [{"target": 告示の識別子 or None, "intro": 前置き, "after": [段落], "before": [段落], "complex": bool}]

    complex は、欄の中に表・囲み・画像があり、文字だけでは比べられないもの。
    """
    out = []
    current = None
    split = None
    after_first = True
    text_outside = ""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            chars = page.chars
            if not chars:
                if current and page.images:
                    current["complex"] = True
                continue
            vertical = is_vertical(chars)
            width = page.width if vertical else None
            length = page.width if vertical else page.height
            edges = [rotate_edge(e, width) for e in page.edges]
            upright = merge([(p, a, b) for v, p, a, b in edges if v])
            if vertical:
                chars = [rotate(c, width) for c in join_upright(drop_page_number(chars, page.height)) if 0.04 < c["top"] / page.height < 0.96]
            lines = [l for l in group_lines(chars) if l["text"] and not is_page_number(l, length)]
            head = heading_columns(lines)
            if head:
                near = [u for u in upright if head[1] - 2 <= u[0] <= head[2] + 2]
                split = max(near, key=lambda u: u[2] - u[1])[0] if near else (head[1] + head[2]) / 2
                after_first = head[3]
            # この頁の対照表の範囲（中央の縦線が通っているところ）。
            spans = [(a, b) for p, a, b in upright if split is not None and abs(p - split) <= 5 and b - a > 15]
            spans = [(a, b) for _, a, b in merge([(0, a, b) for a, b in spans])]
            em = Counter(round(c["size"], 1) for c in chars).most_common(1)[0][0]

            def in_table(y, spans=spans):
                return any(a - 1 <= y <= b + 1 for a, b in spans)

            def flush():
                nonlocal current, text_outside
                targets = [
                    m for m in jp.NOTICE_RE.finditer(text_outside) if TARGET.match(text_outside[m.end() : m.end() + 40])
                ]
                if current is None or targets:
                    key = jp.key_from_match(targets[-1]) if targets else None
                    current = {"target": key, "intro": text_outside[-600:], "after": [], "before": [], "complex": False}
                    current["_lines"] = {"after": [], "before": []}
                    current["_em"] = em
                    out.append(current)
                text_outside = ""

            outside = sorted((l for l in lines if not in_table(l["mid"])), key=lambda l: l["mid"])
            inside = [c for c in chars if in_table((c["top"] + c["bottom"]) / 2)]
            events = [("text", l["mid"], l) for l in outside] + [("span", a, (a, b)) for a, b in spans]
            for kind, _, item in sorted(events, key=lambda e: e[1]):
                if kind == "text":
                    text_outside += item["text"]
                    continue
                flush()
                a, b = item
                cells = [c for c in inside if a - 1 <= (c["top"] + c["bottom"]) / 2 <= b + 1]
                left = [c for c in cells if (c["x0"] + c["x1"]) / 2 < split]
                right = [c for c in cells if (c["x0"] + c["x1"]) / 2 >= split]
                bounds = [u[0] for u in upright if u[2] - u[1] > (b - a) * 0.8 and u[1] < b and u[2] > a]
                lo, hi = min(bounds + [split]), max(bounds + [split])
                inner = [u for u in upright if lo + 8 < u[0] < hi - 8 and abs(u[0] - split) > 8 and u[2] - u[1] > em * 1.3 and a <= u[1] <= b]
                if inner or any(i["width"] * i["height"] > 60 for i in page.images):
                    current["complex"] = True
                for side, part in (("after", left), ("before", right)) if after_first else (("before", left), ("after", right)):
                    part_lines = [l for l in group_lines(part) if not HEAD.fullmatch(l["text"])]
                    if not part_lines:
                        continue
                    current["_lines"][side] += part_lines
            page.flush_cache()
    for s in out:
        lines, em = s.pop("_lines"), s.pop("_em")
        for side in ("after", "before"):
            if lines[side]:
                flow = Flow(min(l["x0"] for l in lines[side]), right_margin(lines[side], em), em, [])
                for line in lines[side]:
                    flow.add(line)
                s[side] = [b["x"] for b in flow.blocks]
    return out

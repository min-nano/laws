"""告示などの PDF から本文を取り出す。

返すのはブロックの並び:
  {"t": "p", "x": 本文, "i": 字下げ（字数）}
  {"t": "table", "rows": [[セル, ...], ...]}
"""
import io
import logging
import re
from collections import Counter

import pdfplumber

logging.getLogger("pdfminer").setLevel(logging.ERROR)

K = "一二三四五六七八九十百"
MARKER = re.compile(
    rf"^(?:第[{K}]+(?:の[{K}]+)*(?=[　 ])|[{K}]+(?:の[{K}]+)*(?=[　 ])|[イロハニホヘトチリヌルヲワカヨタレソツネナラム](?=[　 ])"
    rf"|[（(][{K}0-9０-９ⅰ-ⅹivx]+[)）]|[⑴-⒇①-⑳]|[0-9０-９]{{1,2}}(?=[　 ])|附\s*則|別表|別記|○|（?略）?$)"
)
# 行の頭に来た文中の番号（「(八)の項まで」）。段落の始まりではない。
INLINE = re.compile(r"[（(][^（()）]{1,3}[）)](?:の|に|及び|又は|並びに|から|まで|、)")
# 改正の経過の行（「改正　平成二一年　六月　四日国土交通省告示第六一二号」「同　二六年…」）
HISTORY = re.compile(r"^(?:改正|同|(?:昭和|平成|令和)[一-龥〇]+年)[　 ]")
PAGE_NO = re.compile(r"^[\-－ー‐–]?\s*[0-9０-９]+\s*(?:/\s*[0-9]+)?\s*[\-－ー‐–]?$")


def _ascii(c):
    return bool(re.match(r"[!-~]", c[:1]))


def line_text(chars):
    """1 行の文字を左から並べる。項番号の後の空きは全角空白、均等割りの空きは無視する。"""
    chars = sorted(chars, key=lambda c: c["x0"])
    out = ""
    prev = None
    for c in chars:
        t = c["text"]
        if t.isspace():
            continue
        if prev is not None:
            gap = c["x0"] - prev["x1"]
            size = max(prev["size"], c["size"])
            if _ascii(out[-1]) and _ascii(t) and gap > size * 0.2:
                out += " "
            elif gap > size * 0.7:
                out += "　"
        out += t
        prev = c
    return re.sub(r"([(（])　?([^()（）　]{1,3})　?([)）])", r"\1\2\3", out)


def group_lines(chars):
    """文字を行に分ける（縦の中心が近いものを同じ行とする）。ルビのような小さい字は捨てない。"""
    lines = []
    for c in sorted((c for c in chars if not c["text"].isspace()), key=lambda c: ((c["top"] + c["bottom"]) / 2, c["x0"])):
        mid = (c["top"] + c["bottom"]) / 2
        if lines and abs(mid - lines[-1]["mid"]) < max(c["size"], lines[-1]["size"]) * 0.55:
            line = lines[-1]
            line["chars"].append(c)
            line["size"] = max(line["size"], c["size"])
        else:
            lines.append({"mid": mid, "size": c["size"], "chars": [c]})
    for line in lines:
        line["text"] = line_text(line["chars"])
        line["x0"] = min(c["x0"] for c in line["chars"])
        line["x1"] = max(c["x1"] for c in line["chars"])
    return lines


def rotate(c, width):
    """縦書きのページの文字を、横書きとして読める座標に移す（右上が左上になる）。"""
    return {**c, "x0": c["top"], "x1": c["bottom"], "top": width - c["x1"], "bottom": width - c["x0"]}


def join_upright(chars):
    """縦書きの中で横に並べた「(1)」「(い)」「10」を 1 文字にまとめる（縦中横）。"""
    rows = {}
    for c in chars:
        rows.setdefault(round((c["top"] + c["bottom"]) / 2 / 4), []).append(c)
    used, merged = set(), []

    def near(c, limit):
        """c と同じ高さで、右側 limit までにある文字（左から）。"""
        mid = (c["top"] + c["bottom"]) / 2
        row = [d for k in (-1, 0, 1) for d in rows.get(round(mid / 4) + k, ())]
        return sorted(
            (
                d
                for d in row
                if id(d) not in used
                and d is not c
                and abs((d["top"] + d["bottom"]) / 2 - mid) < c["size"] * 0.25
                and c["x0"] < d["x0"] < c["x0"] + limit
            ),
            key=lambda d: d["x0"],
        )

    def merge(group):
        used.update(id(g) for g in group)
        merged.append(
            {
                **group[0],
                "text": "".join(g["text"] for g in group),
                "x1": max(g["x1"] for g in group),
                "top": min(g["top"] for g in group),
                "bottom": max(g["bottom"] for g in group),
            }
        )

    for c in chars:
        if c["text"] in "(（" and id(c) not in used:
            group = [c]
            for d in near(c, c["size"] * 2.6):
                if d["x0"] - group[-1]["x1"] > c["size"] * 0.5 or d["text"] in "(（":
                    break
                group.append(d)
                if d["text"] in ")）":
                    if len(group) > 2:
                        merge(group)
                    break
    for c in chars:
        if re.fullmatch("[0-9]", c["text"]) and id(c) not in used:
            group = [c]
            for d in near(c, c["size"] * 1.6):
                if not re.fullmatch("[0-9]", d["text"]) or d["x0"] - group[-1]["x1"] > c["size"] * 0.2:
                    break
                group.append(d)
            if len(group) > 1:
                merge(group)
    return [c for c in chars if id(c) not in used] + merged


def drop_page_number(chars, height):
    """縦書きのページの下（上）の余白に横書きで入ったページ番号「- 2 -」を除く。"""
    rows = {}
    for c in chars:
        if not c["text"].isspace():
            rows.setdefault(round((c["top"] + c["bottom"]) / 2 / 3), []).append(c)
    gone = set()
    for mid, row in rows.items():
        around = [c for k in (-1, 0, 1) for c in rows.get(mid + k, ())]
        if not 0.1 < mid * 3 / height < 0.85 and len(around) <= 9 and all(re.fullmatch(r"[-－ー‐–—―/0-9０-９]+", c["text"]) for c in around):
            gone.update(id(c) for c in around)
    return [c for c in chars if id(c) not in gone]


def is_vertical(chars):
    """続く 2 文字が縦に並ぶほうが多ければ縦書き。"""
    down = across = 0
    for a, b in zip(chars, chars[1:]):
        dx, dy = abs(a["x0"] - b["x0"]), b["top"] - a["top"]
        if dx < a["size"] * 0.3 and 0 < dy < a["size"] * 2:
            down += 1
        elif abs(dy) < a["size"] * 0.3 and dx < a["size"] * 2:
            across += 1
    return down > across


def text_of(chars):
    """囲みの中の文字を、折り返しをつないで 1 つの文字列にする。"""
    out = ""
    for line in group_lines(chars):
        t = line["text"]
        out += (" " if out and _ascii(out[-1]) and _ascii(t[0]) else "") + t
    return out


def is_page_number(line, length):
    return bool(PAGE_NO.match(line["text"])) and not 0.08 < line["mid"] / length < 0.88


def find_tables(page):
    """罫線の表。ページの境で横線が無い（開いた）表も拾えるよう、縦線の端に横線を足す。"""
    ends = {round(e[k], 1) for e in page.edges if e["orientation"] == "v" and e["height"] > 8 for k in ("top", "bottom")}
    settings = {"explicit_horizontal_lines": sorted(ends)} if ends else {}
    return [t for t in page.find_tables(settings) if len(t.cells) > 1]


def table_rows(table, chars, vertical, width):
    """表のセルの文字。結合されたセルの 2 つ目以降は空文字列にする。"""
    mid = [((c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2, c) for c in chars]

    def cell(box):
        if box is None:
            return ""
        inside = [c for x, y, c in mid if box[0] <= x < box[2] and box[1] <= y < box[3]]
        return text_of([rotate(c, width) for c in inside] if vertical else inside)

    grid = [[cell(b) for b in row.cells] for row in table.rows]
    if vertical and grid:
        grid = [list(col) for col in zip(*grid)][::-1]
    grid = [r for r in grid if any(r)]
    keep = [i for i in range(len(grid[0])) if any(r[i] for r in grid)] if grid else []
    return [[r[i] for i in keep] for r in grid]


def drop_ruby(chars):
    """ふりがな（本文の半分以下の大きさのひらがな）を除く。残すと別の行になって段落が切れる。"""
    sizes = Counter(round(c["size"], 1) for c in chars if not c["text"].isspace())
    if not sizes:
        return chars
    em = sizes.most_common(1)[0][0]
    return [c for c in chars if not (c["size"] <= em * 0.55 and re.match("[ぁ-ん]", c["text"]))]


def extract(data, tables_too=True):
    """PDF（bytes）→（ブロックの並び, 図や数式の画像があるページ番号）

    tables_too=False なら表を探さず、中の文字も行として返す（速い）。
    """
    blocks = []
    figure_pages = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        pages = []
        sizes = Counter()
        for page in pdf.pages:
            chars = drop_ruby(page.chars)
            vertical = is_vertical(chars)
            if vertical:
                chars = join_upright(drop_page_number(chars, page.height))
            length = page.width if vertical else page.height
            tables = []
            for t in find_tables(page) if tables_too else []:
                rows = table_rows(t, chars, vertical, page.width)
                if rows:
                    tables.append((page.width - t.bbox[2] if vertical else t.bbox[1], rows, t.bbox))

            def outside(c, tables=tables):
                x, y = (c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2
                return not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for _, _, b in tables)

            rest = [c for c in chars if outside(c)]
            if vertical:
                # 欄外のページ番号（横書き）は本文の流れに入らないよう、先に除く。
                rest = [rotate(c, page.width) for c in rest if 0.05 < c["top"] / page.height < 0.95]
            lines = group_lines(rest)
            for line in lines:
                sizes[round(line["size"], 1)] += len(line["chars"])
            lines = [l for l in lines if l["text"] and not is_page_number(l, length)]
            pages.append((lines, tables))
            if any(i["width"] * i["height"] > 60 for i in page.images):
                figure_pages.append(page.page_number)
            page.flush_cache()
    if not sizes:
        return [], list(range(1, len(pages) + 1))
    em = sizes.most_common(1)[0][0]
    every = [l for lines, _ in pages for l in lines]
    flow = Flow(min(l["x0"] for l in every), right_margin(every, em), em, blocks)
    for lines, tables in pages:
        items = [("line", l["mid"], l) for l in lines] + [("table", t[0], t[1]) for t in tables]
        for kind, _, item in sorted(items, key=lambda i: i[1]):
            if kind == "line":
                flow.add(item)
                continue
            last = blocks[-1] if blocks else {"t": ""}
            if last["t"] == "table" and len(last["rows"][0]) == len(item[0]):
                last["rows"] += item  # ページをまたいだ表の続き
            else:
                blocks.append({"t": "table", "rows": item})
            flow.prev = None
    return blocks, figure_pages


def right_margin(lines, em):
    """本文の右端。署名の行などがはみ出すことがあるので、最大値ではなく、行末がよくそろう位置を採る。"""
    ends = Counter(round(l["x1"] / em * 2) for l in lines)
    common = [e for e, n in ends.items() if n >= max(3, len(lines) * 0.12)]
    return max(common) * em / 2 if common else max(l["x1"] for l in lines)


class Flow:
    """行をつないで段落にする。字下げ・項番号・行末の空きで段落の切れ目を見分ける。"""

    def __init__(self, left, right, em, blocks):
        self.left, self.right, self.em, self.blocks = left, right, em, blocks
        self.prev = None

    def add(self, line):
        text, prev, blocks = line["text"], self.prev, self.blocks
        indent = round((line["x0"] - self.left) / self.em)
        before = round((prev["x0"] - self.left) / self.em) if prev else 0
        new = (
            prev is None
            or bool(MARKER.match(text)) and not INLINE.match(text)
            or prev["x1"] < self.right - self.em * 2.2
            or indent > before + 4
            or before > indent + 6
            or HISTORY.match(text)
        )
        if new or not blocks or blocks[-1]["t"] != "p":
            blocks.append({"t": "p", "x": text, "i": max(0, min(indent, 30))})
        else:
            sep = " " if _ascii(blocks[-1]["x"][-1]) and _ascii(text[0]) else ""
            blocks[-1]["x"] += sep + text
        self.prev = line

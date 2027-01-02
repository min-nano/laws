"""法令 XML と告示のブロックを HTML にする。参照のリンクもここで付ける。"""
import html
import re
import xml.etree.ElementTree as ET

from . import jp
from .refs import MINISTER, find_refs

esc = html.escape
PUA = 0xE000  # 本文の中の HTML（ルビなど）を 1 文字に置き換えるときの目印


def notice_url(root, nid):
    return f"{root}notice/{nid}/"


def law_url(root, law_id):
    return f"{root}law/{law_id}/"


def anchor(article, para=0, item=""):
    return f"a{article}" + (f"-p{para}" if para else "") + (f"-i{item}" if item else "")


def squash(nodes):
    return "".join("".join(n.itertext()) for n in nodes)


class Linker:
    """文字列 → リンク付きの HTML。"""

    def __init__(self, root, names, abbr, *, own_law=None, known=(), year=None, anchors=None):
        self.root, self.names, self.abbr = root, names, abbr
        self.own_law, self.known, self.year = own_law, known, year
        # 法令 ID → ある条項の id の集合。無い条項へのリンクは作らない。
        self.anchors = anchors or {}

    def href(self, ref):
        if ref.kind == "notice":
            return notice_url(self.root, ref.target)
        ids = self.anchors.get(ref.target, ())
        for a in (
            anchor(ref.article, ref.para or 1, ref.item) if ref.item else None,
            anchor(ref.article, ref.para) if ref.para else None,
            anchor(ref.article),
        ):
            if a and a in ids:
                return ("" if ref.target == self.own_law else law_url(self.root, ref.target)) + "#" + a
        return None

    def __call__(self, text, inserts=(), ministers=None):
        """inserts: 目印の文字に対応する HTML。ministers: 「大臣が定める…」の位置 → リンク先"""
        marks = []
        for r in find_refs(text, self.names, self.abbr, self.own_law, None, self.year, self.known):
            href = self.href(r)
            if href:
                marks.append((r.start, r.end, href, "n" if r.kind == "notice" else "r"))
        for start, end, href in ministers or ():
            if not any(s < end and start < e for s, e, _, _ in marks):
                marks.append((start, end, href, "n"))
        out, pos = [], 0
        for start, end, href, cls in sorted(marks):
            if start < pos:
                continue
            out.append(esc(text[pos:start], quote=False))
            out.append(f'<a class="{cls}" href="{esc(href)}">{esc(text[start:end], quote=False)}</a>')
            pos = end
        out.append(esc(text[pos:], quote=False))
        joined = "".join(out)
        for i, h in enumerate(inserts):
            joined = joined.replace(chr(PUA + i), h)
        return joined


class LawPage:
    """1 つの法令の本文。"""

    HEADINGS = {"Part": 2, "Chapter": 2, "Section": 3, "Subsection": 4, "Division": 5}

    def __init__(self, root_el, meta, linker, notices_for, notices, quotes=None):
        self.el, self.meta, self.link = root_el, meta, linker
        self.notices_for = notices_for  # (条, 項, 号) → 告示の識別子
        self.notices = notices
        self.quotes = quotes or {}
        self.toc = []
        self.prefix = ""  # 附則では s1- など
        self.art = ""
        self.para = 0
        self.item = ""
        self.extra = {}  # 文言の一致で見つけた告示。(条, 項, 号) → [告示]
        self.stats = [0, 0]  # 「大臣が定める」の数、告示へリンクできた数

    def inline(self, el):
        """Sentence などの混在した中身 → 目印入りの文字列と HTML の並び。"""
        text, inserts = [], []

        def put(h):
            inserts.append(h)
            text.append(chr(PUA + len(inserts) - 1))

        def walk(node):
            text.append(re.sub(r"\s*\n\s*", "", node.text or ""))
            for c in node:
                if c.tag == "Ruby":
                    put(f"<ruby>{esc(c.text or '')}{''.join(f'<rt>{esc(r.text or str())}</rt>' for r in c.iter('Rt'))}</ruby>")
                elif c.tag in ("Sub", "Sup"):
                    put(f"<{c.tag.lower()}>{esc(squash([c]))}</{c.tag.lower()}>")
                elif c.tag == "Fig":
                    put(self.fig(c))
                elif c.tag == "ArithFormula":
                    t, ins = self.inline(c)
                    for i, h in enumerate(ins):
                        t = t.replace(chr(PUA + i), h)
                    put(f'<span class="math">{t}</span>')
                elif c.tag in ("QuoteStruct", "FigStruct", "TableStruct", "Table"):
                    put(self.block(c))
                else:
                    walk(c)
                text.append(re.sub(r"\s*\n\s*", "", c.tail or ""))

        walk(el)
        return "".join(text), inserts

    def quoted(self, before):
        """「…ものとして国土交通大臣が定める」の直前の言葉をそのまま引いている告示。1 つに決まるときだけ。"""
        from .build import QUOTE, quote_form

        words = quote_form(before)[-QUOTE:]
        found = self.quotes.get(words, ()) if len(words) == QUOTE else ()
        return next(iter(found)) if len(found) == 1 else None

    def ministers(self, text):
        if self.prefix:
            return []
        out = []
        for m in MINISTER.finditer(text):
            self.stats[0] += 1
            # 条から項・号へ絞り込む。号で決まらなければ項に挙がった告示を見る。
            found = self.notices_for.get((self.art, self.para, self.item)) or (
                self.notices_for.get((self.art, self.para, "")) if self.item else None
            )
            quoted = self.quoted(text[: m.start()])
            if found and len(found) > 1 and quoted in found:
                found = [quoted]  # 同じ項に複数あるときは、文言を引いているものを選ぶ
            elif not found and quoted:
                found = [quoted]
                self.extra.setdefault((self.art, self.para, self.item), []).append(quoted)
            if not found:
                continue
            self.stats[1] += 1
            href = notice_url(self.link.root, found[0]) if len(found) == 1 else f"#{anchor(self.art)}-n"
            out.append((m.start(), m.end(), href))
        return out

    def sentence(self, el):
        """ParagraphSentence / ItemSentence など。"""
        out = []
        for c in el:
            if c.tag == "Column":
                out.append(f'<span class="col">{self.sentence(c)}</span>')
            elif c.tag in ("Sentence",):
                text, inserts = self.inline(c)
                out.append(self.link(text, inserts, self.ministers(text)))
            else:
                out.append(self.block(c))
        return "".join(out)

    def fig(self, el):
        name = el.get("src", "").rsplit("/", 1)[-1]
        if name.lower().endswith(".pdf"):
            url = f"https://laws.e-gov.go.jp/law/{self.meta['id']}"
            return f'<a class="ext" href="{url}" target="_blank" rel="noopener">様式・図（e-Gov で見る）</a>'
        return f'<img class="fig" loading="lazy" src="pict/{esc(name)}" alt="図">'

    def table(self, el):
        rows = []
        for row in el:
            if row.tag not in ("TableRow", "TableHeaderRow"):
                continue
            cells = []
            for col in row:
                attrs = "".join(f' {k}="{int(col.get(k))}"' for k in ("rowspan", "colspan") if (col.get(k) or "").isdigit())
                tag = "th" if row.tag == "TableHeaderRow" else "td"
                style = "".join(f"border-{s.lower()}:0;" for s in ("Top", "Bottom") if col.get(f"Border{s}") == "none")
                cells.append(f'<{tag}{attrs}{f" style={chr(34)}{style}{chr(34)}" if style else ""}>{self.children(col)}</{tag}>')
            rows.append(f"<tr>{''.join(cells)}</tr>")
        return f'<div class="tbl"><table>{"".join(rows)}</table></div>'

    def children(self, el):
        return "".join(self.block(c) for c in el)

    def block(self, el):
        tag = el.tag
        if tag in self.HEADINGS:
            return self.division(el)
        if tag == "Article":
            return self.article(el)
        if tag == "Paragraph":
            return self.paragraph(el)
        if tag == "Item" or tag.startswith("Subitem") and "Title" not in tag and "Sentence" not in tag:
            return self.item_block(el)
        if tag == "Table":
            return self.table(el)
        if tag == "Fig":
            return self.fig(el)
        if tag == "TOC":
            return ""
        if tag == "SupplProvision":
            return self.suppl(el)
        if tag in ("Sentence", "Column"):
            text, inserts = self.inline(el)
            return f"<div>{self.link(text, inserts)}</div>"
        if tag in ("ListSentence", "Sublist1Sentence", "Sublist2Sentence", "Sublist3Sentence"):
            return f'<div class="li">{self.sentence(el)}</div>'
        if tag in ("ParagraphSentence", "ItemSentence") or tag.startswith("Subitem"):
            return self.sentence(el)
        if re.fullmatch(r"Appdx(?:Table|Note|Style|Fig|Format)?", tag):
            return self.appendix(el)
        if tag == "RelatedArticleNum":
            return f'<span class="rel">{self.link(squash([el]).strip())}</span>'
        if len(el) == 0 or tag.endswith(("Title", "Caption", "Label")):
            text, inserts = self.inline(el)
            return f'<div class="cap">{self.link(text, inserts)}</div>' if text.strip() else ""
        return self.children(el)

    def division(self, el):
        level = self.HEADINGS[el.tag]
        title = next((squash([c]).strip() for c in el if c.tag.endswith("Title")), "")
        hid = f"{self.prefix}{el.tag.lower()[:3]}{len(self.toc)}"
        if not self.prefix:
            self.toc.append((level, hid, title))
        inner = "".join(self.block(c) for c in el if not c.tag.endswith("Title"))
        return f'<section><h{level} id="{hid}">{esc(title)}</h{level}>{inner}</section>'

    def article(self, el):
        num = (el.get("Num") or "").replace(":", "-")
        self.art, self.para, self.item = num, 0, ""
        title = squash(el.findall("ArticleTitle")).strip()
        caption = squash(el.findall("ArticleCaption")).strip()
        aid = self.prefix + anchor(num)
        if not self.prefix:
            self.toc.append((9, aid, f"{title}{caption}"))
        body = "".join(self.block(c) for c in el if c.tag not in ("ArticleTitle", "ArticleCaption"))
        out = f'<h5 class="art" id="{aid}"><a class="self" href="#{aid}">{esc(title)}</a><span>{esc(caption)}</span></h5>{body}'
        return f'<article>{out}{"" if self.prefix else self.related(num)}</article>'

    def related(self, num):
        ids = []
        for (a, p, i), found in [*self.notices_for.items(), *self.extra.items()]:
            if a == num:
                ids += [(p, i, n) for n in found]
        by = {}
        for p, i, n in sorted(ids, key=lambda x: (x[0], [int(v) for v in x[1].split("_") if v.isdigit()])):
            by.setdefault(n, []).append((f"第{jp.to_kanji(p)}項" if p else "") + (item_label(i) if i else ""))
        if not by:
            return ""
        items = "".join(
            f'<li><a class="n" href="{notice_url(self.link.root, n)}">{esc(self.notices[n]["title"])}</a>'
            f'<small>{esc(self.notices[n]["number"])}{esc("・" + "、".join(dict.fromkeys(w for w in where if w)) if any(where) else "")}</small></li>'
            for n, where in by.items()
        )
        return f'<details class="ntc" id="{anchor(num)}-n"{" open" if len(by) <= 3 else ""}><summary>関連する告示（{len(by)}件）</summary><ul>{items}</ul></details>'

    def paragraph(self, el):
        self.para = int(re.match(r"\d+", el.get("Num") or "1")[0])
        self.item = ""
        num = squash(el.findall("ParagraphNum")).strip()
        pid = self.prefix + (anchor(self.art, self.para) if self.art else f"p{self.para}")
        cap = squash(el.findall("ParagraphCaption")).strip()
        rest = "".join(self.block(c) for c in el if c.tag not in ("ParagraphNum", "ParagraphSentence", "ParagraphCaption"))
        main = "".join(self.sentence(c) for c in el.findall("ParagraphSentence"))
        label = f'<b class="num">{esc(num)}</b>' if num else ""
        return f'{f"<p class=cap>{esc(cap)}</p>" if cap else ""}<div class="para" id="{pid}"><p>{label}{main}</p>{rest}</div>'

    def item_block(self, el):
        top = el.tag == "Item"
        if top:
            self.item = (el.get("Num") or "").replace(":", "-")
        title = next((squash([c]).strip() for c in el if c.tag.endswith("Title")), "")
        main = "".join(self.sentence(c) for c in el if c.tag.endswith("Sentence"))
        rest = "".join(self.block(c) for c in el if not c.tag.endswith(("Title", "Sentence")) or c.tag == "TableStructTitle")
        iid = f' id="{self.prefix}{anchor(self.art, self.para, self.item)}"' if top and self.art else ""
        return f'<div class="item"{iid}><p><b class="num">{esc(title)}</b>{main}</p>{rest}</div>'

    def appendix(self, el):
        title = next((squash([c]).strip() for c in el if c.tag.endswith("Title")), "別表")
        hid = f"{self.prefix}x{len(self.toc)}"
        if not self.prefix:
            self.toc.append((2, hid, title))
        self.art = ""
        inner = "".join(self.block(c) for c in el if c.tag != f"{el.tag}Title")
        return f'<section class="appx"><h2 id="{hid}">{esc(title)}</h2>{inner}</section>'

    def suppl(self, el):
        self.count = getattr(self, "count", 0) + 1
        self.prefix, self.art = f"s{self.count}-", ""
        num = el.get("AmendLawNum") or ""
        inner = "".join(self.block(c) for c in el if c.tag != "SupplProvisionLabel")
        label = "附則" + (f"（{num}）" if num else "") + ("　抄" if el.get("Extract") == "true" else "")
        self.prefix = ""
        return f'<details class="sup" id="s{self.count}"{"" if num else " open"}><summary>{esc(label)}</summary>{inner}</details>'

    def html(self):
        body = self.el.find("LawBody")
        main, suppl = [], []
        for c in body:
            if c.tag in ("LawTitle", "TOC"):
                continue
            (suppl if c.tag == "SupplProvision" else main).append(self.block(c))
        if suppl:
            self.toc.append((2, "suppl", "附則"))
            # 附則は多いので、別表の後にまとめて置く。
            main.append(f'<section data-pagefind-ignore><h2 id="suppl">附則</h2>{"".join(suppl)}</section>')
        return "".join(main)


def item_label(item):
    first, *rest = item.split("_")
    return f"第{jp.to_kanji(int(first))}号" + "".join(f"の{jp.to_kanji(int(r))}" for r in rest) if first.isdigit() else ""


def law_anchors(root_el):
    """本則の条・項・号の id。"""
    ids = set()
    for art in root_el.find("LawBody/MainProvision").iter("Article"):
        num = (art.get("Num") or "").replace(":", "-")
        ids.add(anchor(num))
        for p in art.findall("Paragraph"):
            n = int(re.match(r"\d+", p.get("Num") or "1")[0])
            ids.add(anchor(num, n))
            for i in p.findall("Item"):
                ids.add(anchor(num, n, (i.get("Num") or "").replace(":", "-")))
    return ids


# PDF の Symbol フォントの文字（私用領域）。括弧の部品など、1 文字で意味を成さないものは消す。
SYMBOL_FONT = {c: "" for c in range(0xE000, 0xF900)} | {
    0xF02B: "+", 0xF02D: "−", 0xF03D: "=", 0xF0B4: "×", 0xF0A3: "≦", 0xF0B3: "≧", 0xF0E5: "Σ", 0xF0D6: "√",
    0xF061: "α", 0xF062: "β", 0xF067: "γ", 0xF064: "δ", 0xF065: "ε", 0xF071: "θ", 0xF06C: "λ", 0xF06D: "μ", 0xF070: "π", 0xF072: "ρ", 0xF073: "σ", 0xF074: "τ", 0xF066: "φ", 0xF077: "ω",
}


def table_rows(block, link):
    """表の行。spans（[行, 列, 行数, 列数]）は、重なる欄がすべて空のときだけ結合する。"""
    rows = block["rows"]
    joined, hidden = {}, set()
    for r, c, height, width in block.get("spans", []):
        under = {(a, b) for a in range(r, r + height) for b in range(c, c + width)} - {(r, c)}
        if all(a < len(rows) and b < len(rows[a]) and not rows[a][b] for a, b in under):
            joined[r, c] = (f' rowspan="{height}"' if height > 1 else "") + (f' colspan="{width}"' if width > 1 else "")
            hidden |= under
    return "".join(
        "<tr>" + "".join(f'<td{joined.get((a, b), "")}>{"<br>".join(map(link, x.splitlines()))}</td>' for b, x in enumerate(r) if (a, b) not in hidden) + "</tr>"
        for a, r in enumerate(rows)
    )


def notice_html(blocks, link):
    """告示・通達のブロック → HTML。"""
    out = []
    plain, link = link, lambda text: plain(text.translate(SYMBOL_FONT))
    for b in blocks:
        if b["t"] == "table":
            out.append(f'<div class="tbl"><table>{table_rows(b, link)}</table></div>')
            continue
        x, i = b["x"], b.get("i", 0)
        cls = (" mod" if b.get("by") else "") + (" gap" if b.get("gap") else "")
        if re.fullmatch(r"附[　 ]*則.{0,60}|別[表記図紙添].{0,12}", x) or re.match(r"第[一二三四五六七八九十]+[　 ]", x) and len(x) < 40:
            out.append(f'<h3 id="b{len(out)}" class="nh{cls}">{link(x)}</h3>')
        elif i >= 15:
            out.append(f'<p class="right{cls}">{link(x)}</p>')
        else:
            out.append(f'<p class="l{min(i, 8)}{cls}">{link(x)}</p>')
    return "".join(out)


def parse_law(path):
    return ET.fromstring(path.read_text("utf-8"))

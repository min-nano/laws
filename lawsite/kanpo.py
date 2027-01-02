"""官報の PDF（手で保存したもの）から、建築に関係する国土交通省の告示だけを取り出す。

官報には個人情報を含む記事もある。取り出した告示のほかは、本文も見出しも出力しない
（例外の内容も出さない）。官報発行サイトへはアクセスしない。
"""
import argparse
import re
import sys
import traceback
from collections import Counter
from pathlib import Path

import pdfplumber

from . import consolidate, jp
from .common import CONFIG, NOTICES, PATCHES, official, read_json, write_json
from .compare import Comparer, merge, rotate_edge
from .fetch_notices import AMEND, amended_keys, keys_by_title, squeeze, twin
from .pdftext import Flow, find_tables, group_lines, join_upright, line_text, rotate, table_rows

BULLET = "○〇◯"
HEADING = re.compile(rf"[{BULLET}](?P<org>[^{BULLET}]{{1,60}}?)告示第(?P<num>[〇一二三四五六七八九十百千]+)号")
SPECIAL = {f"(cid:{25358 + n})": f"({n + 1})" for n in range(20)} | {
    f"(cid:{25524 + n})": f"({jp.to_kanji(n + 1)})" for n in range(10)
}  # 縦書き用の括弧数字。文字コードが付いていないので、字形の番号から読む。
UNKNOWN = "〓"
SIGNED = re.compile(r"(?=.)(?:令和[^、。]{1,3}年[^、。]{1,3}月[^、。]{1,3}日)?(?:[^、。]{2,10}(?:大臣|長官)[^、。]{2,12})?")


# --- ページを、読む順の区画に分ける ---------------------------------------------


def clean(chars):
    """読めない字形を直し、傍線の字形を除く。"""
    out = []
    for c in chars:
        if "Line" in c["fontname"]:
            continue
        if c["text"].startswith("(cid:"):
            c = {**c, "text": SPECIAL.get(c["text"], UNKNOWN)}
        out.append(c)
    return out


def sideways(page):
    """ページ →（文字, 罫線）。行が左から右へ、上から下へ進む向きにそろえる。

    縦書きのページ（縦長）は回し、横倒しのページ（横長）はもともとその向きになっている。
    """
    chars = clean(page.chars)
    if page.width > page.height:
        return chars, [rotate_edge(e, None) for e in page.edges]
    return [rotate(c, page.width) for c in join_upright(chars)], [rotate_edge(e, page.width) for e in page.edges]


def regions(chars, edges):
    """本文を、段を仕切る線で区画に分け、読む順に返す。→ [(左端, 右端, 上端, 下端)]"""
    frame = sorted({round(p) for v, p, a, b in edges if v and b - a > 450})
    left, right = (frame[0], frame[-1]) if len(frame) > 1 else (57, 793)
    flat = [(p, a, b) for v, p, a, b in edges if not v and b - a > 30]
    rules = [
        (p, a, b)
        for p, a, b in merge([(p, a, b) for v, p, a, b in edges if v and b - a > 40])
        if left + 8 < p < right - 8 and not any(x + 3 < p < y - 3 and a - 3 <= q <= b + 3 for q, x, y in flat)
    ]
    body = [c for c in chars if left <= (c["x0"] + c["x1"]) / 2 <= right]

    def cut(u0, u1, v0, v1):
        inside = [c for c in body if u0 <= (c["x0"] + c["x1"]) / 2 < u1 and v0 <= (c["top"] + c["bottom"]) / 2 < v1]
        if not inside:
            return []
        top, bottom = min(c["top"] for c in inside), max(c["bottom"] for c in inside)
        here = [(min(b, bottom) - max(a, top), p, a, b) for p, a, b in rules if u0 + 8 < p < u1 - 8 and min(b, bottom) - max(a, top) > 30]
        if not here:
            return [(u0, u1, v0, v1)]
        _, p, a, b = max(here)
        if a <= top + 12 and b >= bottom - 12:
            return cut(u0, p, v0, v1) + cut(p, u1, v0, v1)
        at = b if a <= top + 12 else a
        return cut(u0, u1, v0, at) + cut(u0, u1, at, v1)

    return cut(left, right, -1e4, 1e4)


def split_small(line):
    """1 行に 2〜3 列で小さく組んだ省庁名（共管の告示）を、並べ直して「・」でつなぐ。"""
    size = max(c["size"] for c in line["chars"])
    small = [c for c in line["chars"] if c["size"] < size * 0.75 and not c["text"].isspace()]
    rows = group_lines(small) if len(small) >= 6 else []
    names = ["".join(c["text"] for c in sorted(r["chars"], key=lambda c: c["x0"])) for r in rows]
    if len(rows) < 2 or not all(re.fullmatch(r"[一-龥]+[省庁]", n) for n in names):
        return line["text"]
    start, ids = min(c["x0"] for c in small), {id(c) for c in small}
    rest = [c for c in line["chars"] if id(c) not in ids]
    return line_text([c for c in rest if c["x0"] < start]) + "・".join(names) + line_text([c for c in rest if c["x0"] >= start])


def read(path):
    """→ 告示ごとの区画の並び [{"org", "num", "parts": [{"chars", "edges", "length", "page"}], "open"}]"""
    items = []
    current = None
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            if not page.chars:
                current = None
                continue
            chars, edges = sideways(page)
            for u0, u1, v0, v1 in regions(chars, edges):
                inside = [c for c in chars if u0 <= (c["x0"] + c["x1"]) / 2 < u1 and v0 <= (c["top"] + c["bottom"]) / 2 < v1]
                em = Counter(round(c["size"], 1) for c in inside).most_common(1)[0][0]
                starts = []
                for line in group_lines(inside):
                    text = re.sub(r"[　 ]", "", split_small(line))
                    first = min(line["chars"], key=lambda c: c["x0"])
                    m = HEADING.fullmatch(text)
                    # ほかの告示などの見出しと、大きな字の部の見出し（「その他告示」「国会事項」）で、前の告示は終わる。
                    if m or text[:1] in BULLET and first["x0"] < u0 + em * 1.5 or line["size"] > em * 1.35:
                        starts.append((line["mid"] - em, line["mid"] + em * 0.6, m))
                top = -1e4
                for at, after, m in starts + [(1e4, None, None)]:
                    if current:
                        part = [c for c in inside if top <= (c["top"] + c["bottom"]) / 2 < at]
                        if part:
                            lines = [
                                (v, p - (u0 if v else 0), *((max(a, top), min(b, at)) if v else (max(a, u0) - u0, min(b, u1) - u0)))
                                for v, p, a, b in edges
                                if (u0 - 2 <= p <= u1 + 2 and a < at and b > top if v else top <= p < at and a < u1 and b > u0)
                            ]
                            current["parts"].append(
                                {
                                    "chars": [{**c, "x0": c["x0"] - u0, "x1": c["x1"] - u0} for c in part],
                                    "edges": lines,
                                    "length": u1 - u0,
                                    "page": page.page_number,
                                    "box": (u0, u1, top, at),
                                    "pictured": False,
                                }
                            )
                    if after is None:
                        break
                    current = None
                    if m:
                        current = {"org": m["org"], "num": jp.to_int(m["num"]), "parts": [], "open": False}
                        items.append(current)
                    top = after
            page.flush_cache()
    if current:
        current["open"] = True  # PDF の終わりまで続いている（次の PDF に続きがあるかもしれない）
    return items


# --- 告示を読む -------------------------------------------------------------------


def paragraphs(item, tables=()):
    """区画の並び → ブロック。tables は {区画の番号: [(位置, 行, 範囲)]}。"""
    blocks = []
    sizes = Counter(round(c["size"], 1) for p in item["parts"] for c in p["chars"])
    em = sizes.most_common(1)[0][0]
    flow = Flow(em * 0.6, 0, em, blocks)
    signed = False
    for n, part in enumerate(item["parts"]):
        right = part["length"] - em * 0.6
        if flow.prev:
            flow.prev = {**flow.prev, "x1": flow.prev["x1"] - flow.right + right}
        flow.right = right
        found = tables.get(n, []) if tables else []
        rest = [
            c for c in part["chars"]
            if not any(b[0] <= (c["x0"] + c["x1"]) / 2 <= b[2] and b[1] <= (c["top"] + c["bottom"]) / 2 <= b[3] for _, _, b in found)
        ]
        todo = [(l["mid"], 0, {**l, "text": split_small(l)}) for l in group_lines(rest) if l["text"]] + [(at, 1, rows) for at, rows, _ in found]
        for _, kind, value in sorted(todo, key=lambda t: t[:2]):
            if kind == 0:
                # 前文・日付・大臣名・題名は、行末まで字があってもつながらない。
                alone = bool(SIGNED.fullmatch(re.sub(r"[　 ]", "", value["text"])))
                if alone or signed:
                    flow.prev = None
                signed = alone
                flow.add(value)
                continue
            last = blocks[-1] if blocks else {"t": ""}
            if last["t"] == "table" and len(last["rows"][0]) == len(value[0]):
                last["rows"] += value  # 区画をまたいだ表の続き
            else:
                blocks.append({"t": "table", "rows": value})
            flow.prev = None
    return blocks


def tables_of(path, item):
    """新しい告示の表。→ {区画の番号: [(位置, 行, 範囲)]}"""
    out = {}
    with pdfplumber.open(path) as pdf:
        for n, part in enumerate(item["parts"]):
            page = pdf.pages[part["page"] - 1]
            landscape = page.width > page.height
            chars = clean(page.chars)
            if not landscape:
                chars = join_upright(chars)
            u0, u1, v0, v1 = part["box"]
            for t in find_tables(page):
                x0, top, x1, bottom = t.bbox
                box = (x0, top, x1, bottom) if landscape else (top, page.width - x1, bottom, page.width - x0)
                if box[0] < u0 - 2 or box[2] > u1 + 2 or not v0 <= (box[1] + box[3]) / 2 < v1:
                    continue
                rows = table_rows(t, chars, not landscape, page.width)
                if rows:
                    out.setdefault(n, []).append((box[1], rows, (box[0] - u0, box[1], box[2] - u0, box[3])))
    return out


def header(blocks):
    """本文の前の「前文・日付・大臣名・題名」を分ける。→（題名, 日付, 前文と本文）"""
    date = title = None
    lead = []
    for n, b in enumerate(blocks[:12]):
        if b["t"] != "p":
            break
        compact = re.sub(r"[　 ]", "", b["x"])
        if date is None:
            if re.match(r"令和.{1,4}年.{1,3}月.{1,3}日", compact) and len(compact) < 40:
                date = jp.parse_date(compact)
            else:
                lead.append(b)
        elif re.match(r".{2,8}大臣|.{2,8}長官", compact) and len(compact) < 60:
            continue
        else:
            if b["i"] >= 3 and re.search(r"(?:件|告示|基準|方法|指針|規程|もの|等|書類|書式|様式|事項)$", compact):
                title, n = compact, n + 1
            return title, date, lead + blocks[n:]
    return title, date, lead


def enforced_on(blocks, date):
    """附則の「…（令和八年十一月一日）から施行する」「公布の日から施行する」→ 施行日。読めなければ None。"""
    text = re.sub(r"[　 ]", "", "".join(b["x"] for b in blocks if b["t"] == "p"))
    text = text[text.rfind("附則") :] if "附則" in text else text
    m = re.search(r"(令和[^、。年]{1,3}年[^、。月]{1,3}月[^、。日]{1,3}日)[）)]?から(?:施行|適用)", text)
    if m:
        return jp.parse_date(m[1])
    return date if re.search(r"公布の日から(?:施行|適用)", text) else None


def to_record(item, path, date, label):
    """→ 告示の記録。建築に関係しなければ None。"""
    if "国土交通省" not in item["org"].split("・"):
        return None
    conf = read_json(CONFIG / "notices.json")
    blocks = paragraphs(item)
    title, signed, body = header(blocks)
    lead = body[0]["x"] if body and body[0]["t"] == "p" else ""
    if re.search(conf["exclude"], title or "") or not re.search(conf["title_include"], (title or "") + lead):
        return None
    era, year = jp.era_of(date)
    nid = jp.notice_key(era, year, item["org"], item["num"])
    title = squeeze(title or re.sub(r"^.*?に基づき、|を次のように.*$", "", lead)[:120])
    record = {
        "id": nid,
        "kind": "告示",
        "title": title,
        "number": jp.notice_num(era, year, item["org"], item["num"]),
        "date": date,
        "enforced": enforced_on(blocks, date),
        "org": item["org"],
        "source": {"name": "kanpo", "label": label},
        "history": [],
        "figure_pages": [],
    }
    if AMEND.search(title) or AMEND.search(lead):
        record["amends"] = amended_keys(title, blocks, nid) or keys_by_title(title)
        comparer = Comparer()
        for part in item["parts"]:
            comparer.add(part["chars"], part["edges"], part["pictured"], 0)
        # 原本は残さないので、反映に使う対照表と本文を記録に入れておく。
        record["sections"] = [{k: s[k] for k in ("target", "after", "before", "complex")} for s in comparer.finish()]
        record["text"] = [b["x"] for b in blocks if b["t"] == "p"]
        record["blocks"] = []
    else:
        record["blocks"] = header(paragraphs(item, tables_of(path, item)))[2]
    return record


def label_of(name):
    """20261030g00238full00010152 →（2026-10-30, 官報 令和8年10月30日 号外第238号）"""
    m = re.match(r"(\d{4})(\d\d)(\d\d)([a-z])(\d{5})", name)
    if not m:
        raise ValueError("ファイル名から発行日を読めません")
    date = f"{m[1]}-{m[2]}-{m[3]}"
    kind = {"h": "本紙", "g": "号外", "t": "特別号外"}.get(m[4], "")
    return date, f"官報 {jp.wareki(date)} {kind}第{int(m[5])}号"


def same_title(record):
    """番号は違うが、同じ日の同じ題名の告示（国土交通省のページの番号が違っているとき）。"""
    return twin({p.stem: read_json(p) for p in NOTICES.glob(f"{record['id'].split('-')[0]}-*.json")}, record["date"], record["title"])


def run(path, name):
    """→ 結果の説明（Markdown）。data/ に書く。"""
    date, label = label_of(name)
    added, notes, others = [], [], 0
    for item in read(path):
        record = to_record(item, path, date, label)
        if record is None:
            others += 1
            continue
        what = f"{record['number']}「{record['title']}」"
        old = read_json(NOTICES / f"{record['id']}.json") or same_title(record)
        if old and old["source"]["name"] == "manual":
            notes.append(f"- {what}: 手で足したものがあるので、置き換えません。")
            continue
        if old and old.get("history"):
            # 官報にあるのは制定時の本文。改正を溶け込ませた本文を、古い本文で上書きしない。
            notes.append(f"- {what}: 後の改正を含む本文を収録しているので、置き換えません。")
            continue
        text = "".join(record.get("text", [])) + "".join(b.get("x") or str(b.get("rows")) for b in record["blocks"])
        line = f"- {what}"
        if old and not official(old):
            line += f"（国土交通省のサイトから取り込んだ{'ものと置き換え' if old['number'] == record['number'] else old['number'] + 'と置き換え。番号は官報が正しい'}）"
            # 技術的助言などへのリンクは引き継ぐ。告示の案文や対照表は、もう使わない。
            record["docs"] = [d for d in old.get("docs", []) if re.search("助言|通知|事務連絡|概要", d["label"])]
        if old:
            # 置き換える前の内容から作った編集は使わない。
            for path_ in [NOTICES / f"{old['id']}.json", *PATCHES.glob(f"{old['id']}--*.json")]:
                path_.unlink(missing_ok=True)
        if "amends" in record:
            line += "（改正: " + ("、".join(record["amends"]) or "対象を特定できません") + "）"
        line += f"、{jp.wareki(record['enforced'])}施行" if record["enforced"] else "。**施行日を読み取れないので、公布日に施行したものとして扱います**"
        if UNKNOWN in text:
            line += f"。**読めない文字が {text.count(UNKNOWN)} 個あり、「{UNKNOWN}」としています**"
        if item["open"]:
            line += "。**PDF の最後まで続いているので、途中で切れているかもしれません**"
        write_json(NOTICES / f"{record['id']}.json", record)
        added.append(line)
    out = [f"{label} を読みました。", ""]
    out += ["### 反映した告示", "", *added] if added else ["反映する告示はありませんでした。"]
    if notes:
        out += ["", "### 反映しなかった告示", "", *notes]
    if others:
        out += ["", f"ほかの告示 {others} 件は対象外です。"]
    if added:
        out += ["", "PDF から自動で取り出しています。題名・段落の切れ目・表を、官報と見比べてください。"]
        consolidate.main([])
    return "\n".join(out) + "\n"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("pdf", type=Path)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    try:
        args.report.write_text(run(args.pdf, args.pdf.stem), "utf-8")
    except Exception as e:
        # 例外の文には官報の中身が入りうるので、種類と場所だけを出す。
        where = traceback.extract_tb(e.__traceback__)[-1]
        print(f"::error::{type(e).__name__}（{Path(where.filename).name}:{where.lineno}）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

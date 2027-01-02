"""国土交通省の「告示・通達一覧」と「建築基準法等に基づく告示の制定・改正について」から
通達を取り込み、官報で未確認の告示を見つける。

告示の本文と番号は官報（kanpo.py）と手で足したもの（manual.py）だけを正とするので、新しい告示は
取り込まず、件名とリンクだけを data/leads.json に置く。この方針の前に取り込んだ告示は「官報と
未照合」として残してあり、--refresh を付けたときだけ取り直す。
"""
import argparse
import hashlib
import html
import io
import re
import sys
import unicodedata
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, as_completed

import openpyxl

from . import amend, jp, pdftext
from .common import CONFIG, LEADS, NOTICES, fetch, official, read_json, write_json

MLIT = "https://www.mlit.go.jp"


def squeeze(s):
    return re.sub(r"\s+", " ", s or "").strip()


# --- 一覧（Excel） -------------------------------------------------------------


def list_url(page_html):
    m = re.search(r'href="([^"]+\.xlsx)"', page_html)
    if not m:
        raise RuntimeError("告示・通達一覧の Excel が見つかりません")
    return urllib.parse.urljoin(MLIT, m[1])


def read_list(data, conf):
    """Excel → 取り込む対象の行。"""
    include, org_include, exclude = (re.compile(conf[k]) for k in ("title_include", "org_include", "exclude"))
    sheet = openpyxl.load_workbook(io.BytesIO(data), read_only=False).worksheets[0]
    for row in sheet.iter_rows(min_row=4, values_only=True):
        title, number, date, org, _, url = (row + (None,) * 6)[:6]
        if not title or not url:
            continue
        title, number, org = squeeze(str(title)), squeeze(str(number or "")), squeeze(str(org or ""))
        if exclude.search(title + org) or not (include.search(title) or org_include.search(org)):
            continue
        date = date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else jp.parse_date(str(date or ""))
        yield {"title": title, "number": number, "date": date, "org": org, "url": url.replace("http://", "https://")}


def list_entry_id(e):
    m = jp.NOTICE_RE.search(e["number"].replace("－", "-"))
    if m and e["date"]:
        era, year = jp.era_of(e["date"])
        return jp.notice_key(era, year, m["org"], m["num"]), "告示"
    return f"t{(e['date'] or '0000').replace('-', '')}-{hashlib.sha1((e['title'] + e['url']).encode()).hexdigest()[:6]}", "通達"


# --- 制定・改正のページ（HTML） ---------------------------------------------------


def page_lines(text):
    """HTML → 行。リンクは [[URL|文字]] として残す。"""
    start = text.index("建築基準法等に基づく告示の制定・改正の状況")
    text = re.sub(r"<!--.*?-->", "", text[start:], flags=re.S)
    text = re.sub(r"<br\s*/?>|</p>|</li>|</div>|</h\d>", "\n", text)
    text = re.sub(
        r'<a\b[^>]*?href="([^"]*)"[^>]*>(.*?)</a>',
        lambda m: f"[[{m[1]}|{re.sub('<.*?>', '', m[2])}]]",
        text,
        flags=re.S,
    )
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\u200b", "")
    return [l for l in (squeeze(l) for l in text.split("\n")) if l]


LINK = re.compile(r"\[\[([^|\]]*)\|([^\]]*)\]\]")


def links_in(line):
    return [
        {"label": squeeze(label), "url": urllib.parse.urljoin(MLIT, url).replace("http://", "https://")}
        for url, label in LINK.findall(line)
        if url.lower().endswith(".pdf")
    ]


def read_updates(text):
    """制定・改正のページ → 告示の並び（新しい順）。"""
    heading = {"date": None, "enforced": None, "note": "", "docs": []}
    current = None
    for line in page_lines(text):
        if line.startswith("【"):
            plain = unicodedata.normalize("NFKC", LINK.sub("", line))
            days = [d for d in (jp.parse_date(p) for p in re.split("[、・(（]", plain.strip("【】"))) if d]
            same = "公布・施行" in plain
            heading = {
                "date": days[0] if days else None,
                "enforced": days[0] if same and days else (days[1] if len(days) > 1 else None),
                "note": plain[1 : plain.index("】")] if "】" in plain else plain,
                "docs": links_in(line),
            }
            current = None
            continue
        m = re.match(r"^[○〇](.+?)[（(]((?:昭和|平成|令和)[^（()）]*?告示第[^（()）]*?号)[）)]", line)
        if m:
            n = jp.NOTICE_RE.search(m[2])
            if not n:
                continue
            current = {
                "id": jp.key_from_match(n),
                "title": squeeze(m[1]),
                "number": jp.notice_num(n["era"], jp.to_int(n["year"]), n["org"], jp.to_int(n["num"])),
                "org": n["org"],
                "date": heading["date"],
                "enforced": heading["enforced"],
                "enforced_note": heading["note"],
                "docs": [],
                "shared": heading["docs"],
            }
            current["docs"] += links_in(line)
            yield current
        elif current is not None:
            current["docs"] += links_in(line)


# --- 本文 ---------------------------------------------------------------------


def html_blocks(data):
    """一覧の HTML 版（SGML から作られたもの）→ ブロック。"""
    text = data.decode("cp932", "replace")
    body = text[text.index("</h1>") + 5 :] if "</h1>" in text else text
    body = re.sub(r"<!--.*?-->|<script.*?</script>", "", body, flags=re.S | re.I)
    figures = bool(re.search(r'<img[^>]+src="(?!\.\./\.\./\.\./\.\./images)', body, re.I))
    blocks = []

    def plain(s):
        return re.sub(r"[ \t\r\n]+", "", html.unescape(re.sub(r"<[^>]+>", "", s))).strip("　")

    def paragraphs(s):
        for part in re.split(r"<br[^>]*>|</?(?:p|tr|div|h\d|li|table|td)\b[^>]*>", s, flags=re.I):
            t = plain(part)
            if t:
                blocks.append({"t": "p", "x": t, "i": 0})

    # 罫線のある表だけを表として扱う（ほかの table は字下げのための入れ物）。
    pos = 0
    for m in re.finditer(r'<table[^>]*border="?[1-9][^>]*>(.*?)</table>', body, re.S | re.I):
        paragraphs(body[pos : m.start()])
        rows = [
            [plain(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S | re.I)]
            for r in re.findall(r"<tr[^>]*>(.*?)(?=<tr|$)", m[1], re.S | re.I)
        ]
        rows = [r for r in rows if any(r)]
        if rows:
            blocks.append({"t": "table", "rows": rows})
        pos = m.end()
    paragraphs(body[pos:])
    return blocks, ([1] if figures else [])


def docx_blocks(data):
    import zipfile

    xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    texts = ("".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", p)) for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S))
    return [{"t": "p", "x": html.unescape(t).strip(), "i": 0} for t in texts if t.strip()], []


def read_body(url, tables_too=True):
    data = fetch(url)
    if data[:4] == b"%PDF":
        return pdftext.extract(data, tables_too)
    if data[:2] == b"PK":
        return docx_blocks(data)
    return html_blocks(data)


ERA_LINE = re.compile(rf"(?:(昭和|平成|令和)|同)?[　 ]*({jp.NUM}|元)年[　 ]*({jp.NUM})月[　 ]*({jp.NUM})日[　 ]*(?:(?P<org>{jp.MINISTRY})告示|同)?[　 ]*第[　 ]*({jp.NUM})号")


def split_header(blocks):
    """先頭の題名・日付・番号・改正の経過を本文から分ける。→（本文, 改正の経過）"""
    history = []
    start = 0
    era = org = None
    for n, b in enumerate(blocks[:60]):
        if b["t"] != "p":
            break
        x = b["x"]
        compact = re.sub(r"[　 ]", "", x)
        is_history = False
        if re.match(r"^(?:改正|最終改正|同|昭和|平成|令和)", compact) and len(compact) < 400 and "告示" in compact or history:
            for m in ERA_LINE.finditer(x):
                era = m[1] or era
                org = m["org"] or org
                if era and org:
                    y = jp.ERAS[era] + jp.to_int(m[2])
                    history.append(
                        {
                            "id": jp.notice_key(era, m[2], org, m[6]),
                            "date": f"{y:04}-{jp.to_int(m[3]):02}-{jp.to_int(m[4]):02}",
                        }
                    )
                    is_history = True
        if is_history or compact in ("改正", "主文") or n < 6 and (
            (n == 0 and x.startswith("○"))
            or re.fullmatch(r"[（(]?(?:明治|大正|昭和|平成|令和).{2,12}日[）)]?", compact)
            or re.fullmatch(r"(?:[（(](?:昭和|平成|令和).{2,12}日[）)])?[（(]?[^（()）]*告示第.{1,10}号[）)]?", compact)
        ):
            start = n + 1
        elif start:
            break
    return blocks[start:], history


AMEND = re.compile(r"(?:一部|全部)を?(?:改正|訂正)")


def amended_keys(title, blocks, own):
    """改正告示の本文から、改正される告示の識別子を拾う（「○○（…告示第…号）の一部を次のように改正」）。"""
    text = "".join(b["x"] for b in blocks if b["t"] == "p")
    keys = []
    for m in jp.NOTICE_RE.finditer(title):
        k = jp.key_from_match(m)
        if k:
            keys.append(k)
    for m in jp.NOTICE_RE.finditer(text):
        tail = text[m.end() : m.end() + 60]
        if re.match(r"[）)]?(?:[^。]{0,20})の(?:一部|全部)(?:を|改正)", tail):
            k = jp.key_from_match(m)
            if k:
                keys.append(k)
    # 「次に掲げる告示の規定中「A」を「B」に改める。一　○○（…告示第…号）…」
    for m in re.finditer(r"次に掲げる告示の(.*?)(?:附[　 ]*則|[（(][^（(）)]{5,}の一部改正[）)]|$)", text):
        keys += [k for k in (jp.key_from_match(n) for n in jp.NOTICE_RE.finditer(m[1])) if k]
    return [k for k in dict.fromkeys(keys) if k != own]


def keys_by_title(title):
    """原本が画像で読めないとき、「○○の一部を改正する件」の○○と同じ題名の告示を採る。"""
    name = re.sub(r"(?:等)?の(?:一部|全部)を改正する(?:件|告示)$", "", title)
    return [n["id"] for n in map(read_json, sorted(NOTICES.glob("*.json"))) if n["title"] == name and "amends" not in n]


# --- 取り込み -------------------------------------------------------------------


def from_list(e):
    nid, kind = list_entry_id(e)
    blocks, figures = read_body(e["url"])
    body, history = split_header(blocks)
    number = e["number"]
    if kind == "告示":
        m = jp.NOTICE_RE.search(number)
        era, year = jp.era_of(e["date"])
        number = jp.notice_num(era, year, m["org"], jp.to_int(m["num"]))
    return {
        "id": nid,
        "kind": kind,
        "title": e["title"],
        "number": number,
        "date": e["date"],
        "org": e["org"],
        "source": {"name": "mlit-list", "url": e["url"]},
        "history": history,
        "figure_pages": figures,
        "blocks": body,
    }


def from_update(u):
    main = next((d for d in u["docs"] if re.search("条文|案文|新旧|告示", d["label"])), u["docs"][0] if u["docs"] else None)
    amending = bool(AMEND.search(u["title"]))
    blocks, figures = read_body(main["url"], not amending) if main else ([], [])
    out = {
        "id": u["id"],
        "kind": "告示",
        "title": u["title"],
        "number": u["number"],
        "date": u["date"],
        "enforced": u["enforced"],
        "enforced_note": u["enforced_note"],
        "org": u["org"],
        "source": {"name": "mlit-updates", "url": main["url"] if main else MLIT, "label": main["label"] if main else ""},
        "docs": u["docs"] + [d for d in u["shared"] if d not in u["docs"]],
        "history": [],
        "figure_pages": figures,
    }
    if amending:
        # 改正告示は、どの告示を改めるかだけを持つ（中身は反映の処理が原本を読む）。
        # 原本が画像で読めないものは、人が読んで設定に書いた対象を使う。
        out["amends"] = read_json(CONFIG / "notices.json").get("amends", {}).get(u["id"]) or amended_keys(u["title"], blocks, u["id"]) or keys_by_title(u["title"])
        out["blocks"] = []
    else:
        out["blocks"] = split_header(blocks)[0]
    return out


def advice_title(texts):
    """技術的助言の題名。「…について（技術的助言）」で終わる行から、宛名・差出人の行まで遡ってつなぐ。"""
    for n, t in enumerate(texts[:25]):
        if re.match(r"[　 ]*記[　 ]*$", t):
            break
        # 題名に本文がつながって取り出されることもあるので、「について」までを題名とする。
        m = re.match(r"(.{0,300}?について[　 ]*(?:[（(][^（()）]*[）)])?)(?:$|(?=.*(?:ついて|公布|通知|施行)))", t)
        if not m or t.startswith(("ついては", "標記", "なお", "今般")):
            continue
        parts = [m[1]]
        for before in reversed(texts[max(0, n - 5) : n]):
            if re.search(r"(?:省[　 ]*略[　 ]*[）)]?|[長殿中付室課][　 ]*|御中|[日号]|\d)$", before) or re.match(r"[（(]?別[紙添]|事[　 ]*務[　 ]*連[　 ]*絡|記$", before):
                break
            parts.insert(0, before)
        return re.sub(r"[　 ]", "", "".join(parts))
    return None


def from_advice(doc, related, date):
    """改正のページにある技術的助言・事務連絡 → 通達。"""
    blocks, figures = read_body(doc["url"])
    texts = [b["x"] for b in blocks if b["t"] == "p"]
    head = "\n".join(texts[:25])
    title = advice_title(texts)
    number = re.search(r"(国[　 ]*[一-龥][　 ]*[一-龥][　 ]*第[　 ]*[0-9０-９　 ]+号(?:[　 ]*の[　 ]*[0-9０-９]+)?)", head)
    found = jp.parse_date(re.sub(r"[　 ]", "", head))
    return {
        "id": "t-" + doc["url"].rsplit("/", 1)[-1].split(".")[0],
        "kind": "通達",
        "title": title or doc["label"],
        "number": re.sub(r"[　 ]", "", unicodedata.normalize("NFKC", number[1])) if number else doc["label"],
        "date": found or date,
        "org": "国土交通省住宅局",
        "source": {"name": "mlit-updates", "url": doc["url"], "label": doc["label"]},
        "related": related,
        "history": [],
        "figure_pages": figures,
        "blocks": blocks,
    }


def twin(notices, date, title):
    """同じ日の同じ題名の告示。国土交通省のページは、番号が官報と違うことがある。"""
    return next((n for n in notices.values() if n["date"] == date and amend.norm(n["title"]) == amend.norm(title)), None)


def lead(entry, before):
    """国土交通省のページで見つけた、官報で未確認の告示の手がかり。本文は持たない。"""
    out = {k: entry.get(k) for k in ("id", "title", "number", "date", "enforced_note", "url")}
    if AMEND.search(entry["title"]):
        old = before.get(entry["id"])
        if old and "amends" in old:
            out["amends"] = old["amends"]
        else:
            # どの告示の改正かを知るためだけに読む。
            out["amends"] = amended_keys(entry["title"], read_body(entry["url"], False)[0], entry["id"]) or keys_by_title(entry["title"])
    return out


def run_job(job):
    func, args = job
    try:
        return func(*args), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}（{args[0].get('title') or args[0].get('url')}）"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--refresh", action="store_true", help="取り込み済みのものも取り直す")
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    conf = read_json(CONFIG / "notices.json")
    notices = {p.stem: read_json(p) for p in NOTICES.glob("*.json")}

    def refresh(nid):
        return args.refresh and not official(notices[nid])

    jobs, seen, found = [], set(), []
    updates = list(read_updates(fetch(conf["updates_page"]).decode("utf-8")))
    advice = {}
    for u in updates:
        same = notices.get(u["id"]) or twin(notices, u["date"], u["title"])
        if same:
            u["id"] = same["id"]
        if u["id"] not in seen:
            if not same:
                main_doc = next((d for d in u["docs"] if re.search("条文|案文|新旧|告示", d["label"])), u["docs"][0] if u["docs"] else None)
                found.append({**u, "url": main_doc["url"] if main_doc else conf["updates_page"]})
            elif refresh(u["id"]):
                jobs.append((from_update, (u,)))
        seen.add(u["id"])
        for d in u["docs"] + u["shared"]:
            if re.search("助言|事務連絡|通知", d["label"]):
                item = advice.setdefault(d["url"], (d, [], u["date"]))
                item[1].append(u["id"])
    # 通達は官報に載らず、国土交通省の掲載文が原本なので、そのまま取り込む。
    for doc, related, date in advice.values():
        nid = "t-" + doc["url"].rsplit("/", 1)[-1].split(".")[0]
        if nid not in seen and (nid not in notices or refresh(nid)):
            jobs.append((from_advice, (doc, related, date)))
        seen.add(nid)
    for e in read_list(fetch(list_url(fetch(conf["list_page"]).decode("utf-8"))), conf):
        nid, kind = list_entry_id(e)
        if nid in seen:
            continue
        seen.add(nid)
        if nid in notices:
            if refresh(nid):
                jobs.append((from_list, (e,)))
        elif kind == "通達":
            jobs.append((from_list, (e,)))
        elif not twin(notices, e["date"], e["title"]):
            found.append({**e, "id": nid})
    if args.limit:
        jobs = jobs[: args.limit]
    print(f"対象 {len(seen)} 件、取り込むもの {len(jobs)} 件")
    failed = 0
    with ProcessPoolExecutor(4) as pool:
        for done in as_completed([pool.submit(run_job, j) for j in jobs]):
            record, error = done.result()
            if error:
                failed += 1
                print(f"失敗: {error}", file=sys.stderr)
            else:
                write_json(NOTICES / f"{record['id']}.json", record)
    before = {x["id"]: x for x in read_json(LEADS, [])}
    leads = []
    for entry in found:
        try:
            leads.append(lead(entry, before))
        except Exception as e:
            failed += 1
            print(f"失敗: {type(e).__name__}: {e}（{entry['title']}）", file=sys.stderr)
            if entry["id"] in before:
                leads.append(before[entry["id"]])
    write_json(LEADS, sorted(leads, key=lambda x: (x["date"] or "", x["id"]), reverse=True))
    print(f"官報で未確認の告示 {len(leads)} 件")
    if failed:
        print(f"{failed} 件を取り込めませんでした（次の実行でやり直す）", file=sys.stderr)
    # 一部の失敗では止めない。全滅なら取得元の様子がおかしいので失敗にする。
    return 1 if failed and failed == len(jobs) and len(jobs) > 3 else 0


if __name__ == "__main__":
    sys.exit(main())

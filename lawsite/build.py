"""data/ から静的サイトを _site/ に作る。"""
import argparse
import html
import json
import re
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor

from . import amend, jp, manual
from .common import CONFIG, LAWS, LEADS, NOTICES, ROOT, law_entries, official, read_json
from .consolidate import today
from .refs import Names, basis_of
from .render import Linker, LawPage, law_anchors, law_url, notice_html, notice_url, parse_law

esc = html.escape
SITE = ROOT / "_site"
SITE_NAME = "建築基準法令集"
DOMAIN = "laws.min-nano.support"
STATUS = {
    "applied": "反映済み",
    "included": "反映済み",
    "pending": "未反映",
    "future": "施行前",
}


def page(root, title, body, *, side="", desc="", kind="", search=True):
    """共通の枠。root は、そのページから見たサイトの最上位への相対パス。"""
    full = f"{title}｜{SITE_NAME}" if title else SITE_NAME
    attrs = ' data-pagefind-body' if search else ""
    meta = f'<span hidden data-pagefind-meta="kind">{esc(kind)}</span><span hidden data-pagefind-filter="種別">{esc(kind)}</span>' if kind else ""
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(full)}</title>
<meta name="description" content="{esc(desc or title or SITE_NAME)}">
<link rel="stylesheet" href="{root}assets/style.css">
<link rel="icon" href="{root}assets/icon.svg" type="image/svg+xml">
<script src="{root}assets/app.js" defer></script>
</head>
<body data-root="{root}">
<header class="top">
<a class="brand" href="{root}">{SITE_NAME}</a>
<form class="find" role="search" action="{root}search/"><input type="search" name="q" placeholder="条文・告示を検索（例: 令112条、平12告示1399）" aria-label="検索" autocomplete="off"><div class="hits" hidden></div></form>
<nav><a href="{root}notices/">告示・通達</a><a href="{root}updates/">改正情報</a><a href="{root}about/">このサイトについて</a></nav>
</header>
<div class="wrap{' has-side' if side else ''}">
{side}
<main{attrs}>{meta}
{body}
</main>
</div>
<footer>法令は <a href="https://laws.e-gov.go.jp/" target="_blank" rel="noopener">e-Gov 法令検索</a>、告示・通達は<a href="https://www.mlit.go.jp/" target="_blank" rel="noopener">国土交通省ウェブサイト</a>・官報の情報を加工して作成しています。正確な内容は官報などの原本で確かめてください。</footer>
</body>
</html>
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


QUOTE = 16  # 告示が法令の言葉を引いていると見なす長さ


def quote_form(s):
    return re.sub(r"[\s　]", "", s).replace("つて", "って").replace("つた", "った")


# --- 読み込み -------------------------------------------------------------------


def repeals(notices):
    """告示の附則の「…告示第…号は、廃止する」→ {廃止された告示: 廃止した告示}"""
    out = {}
    for nid, n in notices.items():
        if n["kind"] != "告示":
            continue
        texts = [b["x"] for b in n["blocks"] if b["t"] == "p"]
        for i, t in enumerate(texts):
            m = re.search(r"廃止する。", t)
            if not m:
                continue
            chunk = t
            if re.search(r"次に掲げる.{0,12}告示は、廃止する", t):
                chunk = "".join(texts[i : i + 12])
            elif not re.search(r"号[^。]{0,8}は、?[^。]{0,20}廃止する", t):
                continue
            for k in jp.NOTICE_RE.finditer(chunk):
                key = jp.key_from_match(k)
                if key in notices and key != nid and (notices[key]["date"] or "") < (n["date"] or ""):
                    out.setdefault(key, nid)
    return out


def unverified(n):
    """国土交通省のサイトから取り込んだまま、官報と照合していない告示。"""
    return n["kind"] == "告示" and not official(n)


class Site:
    """全ページで共有する索引。"""

    def __init__(self):
        self.today = today()
        self.groups = read_json(CONFIG / "laws.json")["groups"]
        self.names = Names(self.groups)
        self.meta = {law["id"]: read_json(LAWS / law["id"] / "meta.json") for _, law in law_entries()}
        self.meta = {k: v for k, v in self.meta.items() if v}
        self.notices = {p.stem: read_json(p) for p in sorted(NOTICES.glob("*.json"))}
        self.amending = amend.amendments()
        self.hidden = 0
        if not read_json(CONFIG / "notices.json")["show_unverified"]:
            keep = {i: n for i, n in self.notices.items() if not unverified(n)}
            self.hidden = len(self.notices) - len(keep)
            self.notices = keep
            self.amending = {t: [a for a in items if a["id"] in keep] for t, items in self.amending.items()}
        # 国土交通省のページで見つけた、官報で未確認の告示（件名とリンクだけ）。
        known = {(n["date"], amend.norm(n["title"])) for n in self.notices.values()}
        self.leads = [x for x in read_json(LEADS, []) if x["id"] not in self.notices and (x["date"], amend.norm(x["title"])) not in known]
        self.states = {}
        for nid, n in self.notices.items():
            if nid in self.amending and "amends" not in n:
                n["blocks"], self.states[nid] = amend.current(n, self.amending[nid], self.today)
        self.repealed = repeals(self.notices)
        self.basis = {}
        self.index = {}  # 法令 → {(条, 項, 号): [告示]}
        self.quotes = {}  # 大臣が定める」の直前の言葉 → 告示
        trees = {i: parse_law(LAWS / i / "law.xml") for i in self.meta}
        self.anchors = {i: law_anchors(t) for i, t in trees.items()}
        delegating = {
            i: {(a.get("Num") or "").replace(":", "-") for a in t.iter("Article") if re.search("大臣[^。]{0,60}(?:定め|指定|認め)", "".join(a.itertext()))}
            for i, t in trees.items()
        }
        for nid, n in self.notices.items():
            if n["kind"] != "告示" or "amends" in n:
                continue
            found = basis_of(n["title"], n["blocks"], self.names)
            self.basis[nid] = found
            if nid in self.repealed or (n.get("enforced") or "") > self.today:
                continue
            body = quote_form("".join(b["x"] for b in n["blocks"] if b["t"] == "p"))
            for m in re.finditer("国土交通大臣が(?:定め|指定)", body):
                self.quotes.setdefault(body[max(0, m.start() - QUOTE) : m.start()], set()).add(nid)
            for b in found:
                # 条がずれて、いまは大臣の定めが無い条を指していることがある。
                if b["article"] not in delegating[b["law"]]:
                    continue
                key = (b["article"], b["para"] or 1, b["item"])
                slot = self.index.setdefault(b["law"], {}).setdefault(key, [])
                if nid not in slot:
                    slot.append(nid)


# --- 法令のページ ----------------------------------------------------------------


def revision_line(r):
    return f'{jp.wareki(r["enforced"]) or "施行日未定"}施行　{esc(r["amended_by"] or "")}<small>（{esc(r["amended_by_num"] or "")}）</small>'


def law_page(site, law_id):
    m = site.meta[law_id]
    root = "../../"
    link = Linker(
        root,
        site.names,
        {},
        own_law=law_id,
        known=site.notices.keys(),
        anchors=site.anchors,
    )
    tree = parse_law(LAWS / law_id / "law.xml")
    text = "\n".join("".join(s.itertext()) for s in tree.iter("Sentence"))
    link.abbr = {**site.names.defaults_for_law(law_id), **site.names.abbreviations(text)}
    lp = LawPage(tree, m, link, site.index.get(law_id, {}), site.notices, site.quotes)
    body = lp.html()
    toc = "".join(f'<a class="t{lv}" href="#{i}">{esc(t)}</a>' for lv, i, t in lp.toc)
    side = f'<nav class="side" aria-label="目次"><details open><summary>目次</summary>{toc}</details></nav>'
    upcoming = "".join(f"<li>{revision_line(r)}</li>" for r in m["upcoming"])
    history = "".join(f"<li>{revision_line(r)}</li>" for r in m["history"])
    head = (
        f'<h1>{esc(m["title"])}</h1><p class="sub">{esc(m["law_num"])}</p>'
        f'<p class="asof">{jp.wareki(m["enforced"])}施行の版を表示しています。'
        f'<a href="https://laws.e-gov.go.jp/law/{law_id}" target="_blank" rel="noopener">e-Gov で原文を見る</a></p>'
        + (f'<div class="note"><b>公布済みで、まだ施行されていない改正</b><ul>{upcoming}</ul></div>' if upcoming else "")
        + f'<details class="hist" data-pagefind-ignore><summary>改正の経過</summary><ul>{history}</ul></details>'
    )
    write(SITE / "law" / law_id / "index.html", page(root, m["title"], head + body, side=side, kind="法令", desc=f'{m["title"]}（{m["law_num"]}）の現行の条文と、関連する告示へのリンク'))
    pict = LAWS / law_id / "pict"
    if pict.exists():
        shutil.copytree(pict, SITE / "law" / law_id / "pict", dirs_exist_ok=True)
    return law_id, lp.stats


# --- 告示・通達のページ -------------------------------------------------------------


def basis_label(site, b):
    return site.meta[b["law"]]["title"] + article_label(b)


def article_label(b):
    def num(s, unit):
        first, *rest = s.split("_")
        return f"第{jp.to_kanji(int(first))}{unit}" + "".join("の" + jp.to_kanji(int(r)) for r in rest)

    return num(b["article"], "条") + (f'第{jp.to_kanji(b["para"])}項' if b["para"] else "") + (num(b["item"], "号") if b["item"] else "")


def link_to(site, root, nid):
    n = site.notices.get(nid)
    if not n:
        return f"<span>{esc(nid)}</span>"
    return f'<a class="n" href="{notice_url(root, nid)}">{esc(n["title"])}</a><small>（{esc(n["number"])}）</small>'


def link_number(site, n):
    return f'<a class="n" href="{notice_url("../", n["id"])}">{esc(n["number"])}</a>'


def lead_item(x):
    note = esc(x["enforced_note"]) if x.get("enforced_note") else f'{jp.wareki(x["date"])}公布'
    return f'<a href="{esc(x["url"])}" target="_blank" rel="noopener">{esc(x["title"])}</a><small>（国土交通省のページでは{esc(x["number"])}、{note}）</small>'


def checked(n):
    """官報で確かめたかどうかの印。通達には付けない。"""
    if n["kind"] != "告示":
        return ""
    name = n["source"]["name"]
    return ' <em class="st-pending">官報と未照合</em>' if unverified(n) else f' <em>{"官報" if name == "kanpo" else "手動で追加"}</em>'


def source_line(n):
    url = n["source"].get("url")
    if n["source"]["name"] == "kanpo":  # 号ごとの PDF へは直接リンクせず、どの号かを示す
        return f'{esc(n["source"]["label"])}（<a href="https://www.kanpo.go.jp/" target="_blank" rel="noopener">官報発行サイト</a>）を加工して作成'
    if not url:
        return ""
    word = "国土交通省の資料" if n["source"]["name"].startswith("mlit") else "原本"
    return f'<a href="{esc(url)}" target="_blank" rel="noopener">{word}</a>'


def notice_page(site, nid):
    n = site.notices[nid]
    root = "../../"
    text = "\n".join([n["title"]] + [b["x"] for b in n["blocks"] if b["t"] == "p"])
    year = jp.era_of(n["date"]) if n["date"] else None
    link = Linker(root, site.names, site.names.abbreviations(text), known=site.notices.keys() - {nid}, year=None, anchors=site.anchors)
    head = [f'<h1>{esc(n["title"])}</h1><p class="sub">{esc(n["number"])}　{jp.wareki(n["date"])}</p>']
    states = site.states.get(nid, [])
    pending = [s for s in states if s["status"] == "pending"]
    applied = [s for s in states if s["status"] == "applied"]
    if unverified(n):
        head.append('<div class="note"><b>官報と未照合です。</b>国土交通省のサイトに載っている資料から作ったもので、番号や内容が官報と違うことがあります。</div>')
    elif any(unverified(site.notices[s["id"]]) for s in applied):
        head.append('<div class="note"><b>官報と未照合の改正を含みます。</b>国土交通省のサイトに載っている資料から反映した改正があります。「改正の経過」で確かめられます。</div>')
    if nid in site.repealed:
        head.append(f'<div class="note bad"><b>廃止された告示です。</b>廃止した告示: {link_to(site, root, site.repealed[nid])}</div>')
    if (n.get("enforced") or "") > site.today:
        head.append(f'<div class="note bad"><b>まだ施行されていません。</b>{esc(n.get("enforced_note") or "")}</div>')
    if pending:
        items = "".join(f"<li>{change_item(site, root, s)}</li>" for s in reversed(pending))
        head.append(
            f'<div class="note bad"><b>この本文は最新ではありません。</b>次の改正（{len(pending)}件）が本文に反映されていないため、改正告示の原本と合わせて読んでください。<ul>{items}</ul></div>'
        )
    leads = [x for x in site.leads if nid in x.get("amends", [])]
    if leads:
        head.append(
            f'<div class="note bad"><b>官報で未確認の改正があります。</b>国土交通省のページに次の改正が載っています。官報で確かめるまで、この本文には反映しません。<ul>{"".join(f"<li>{lead_item(x)}</li>" for x in leads)}</ul></div>'
        )
    if applied:
        head.append('<div class="note"><b>改正を自動で反映した本文です。</b>左に線のある段落が、反映で変わった箇所です。正確な内容は改正告示の原本で確かめてください。</div>')
    if n.get("figure_pages"):
        head.append(f'<div class="note">原本の{"・".join(map(str, n["figure_pages"][:12]))}ページ目に図または数式の画像があり、この本文には含まれていません。{source_line(n)}</div>')
    if n["source"]["name"] == "mlit-list" and not n["source"]["url"].endswith(".pdf"):
        head.append('<div class="note">取得元のデータに改行が無いため、号などの区切りが続けて表示されることがあります。</div>')
    facts = []
    if site.basis.get(nid):
        facts.append(("根拠の条項", "、".join(
            f'<a class="r" href="{law_url(root, b["law"])}#{best_anchor(site, b)}">{esc(basis_label(site, b))}</a>' for b in site.basis[nid][:12]
        )))
    if "amends" in n:
        facts.append(("改正した告示", "<ul>" + "".join(f"<li>{link_to(site, root, t)}</li>" for t in n["amends"] if t in site.notices) + "".join(f"<li>{esc(number_of_key(t))}（本文未収録）</li>" for t in n["amends"] if t not in site.notices) + "</ul>" if n["amends"] else "特定できていません"))
    if n.get("related"):
        facts.append(("関係する告示", "<ul>" + "".join(f"<li>{link_to(site, root, t)}</li>" for t in dict.fromkeys(n["related"]) if t in site.notices) + "</ul>"))
    if n.get("enforced_note"):
        facts.append(("公布・施行", esc(n["enforced_note"])))
    if states or n.get("history"):
        known = {s["id"] for s in states}
        rows = [f"<li>{change_item(site, root, s)} <em class=st-{s['status']}>{STATUS[s['status']]}</em>{checked(site.notices[s['id']])}</li>" for s in reversed(states)]
        rows += [
            f'<li>{link_to(site, root, h["id"]) if h["id"] in site.notices else esc(history_label(h))} <em class=st-included>反映済み</em></li>'
            for h in reversed(n.get("history", []))
            if h["id"] not in known
        ]
        facts.append(("改正の経過", f"<details{' open' if len(rows) < 5 else ''}><summary>{len(rows)}件</summary><ul>{''.join(rows)}</ul></details>"))
    docs = [d for d in n.get("docs", [])]
    if docs:
        facts.append(("資料", "　".join(f'<a href="{esc(d["url"])}" target="_blank" rel="noopener">{esc(d["label"])}</a>' for d in docs)))
    facts.append(("出典", (source_line(n) or "手動で追加（原本の URL なし）") + checked(n)))
    table = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
    if n["blocks"]:
        body = f'<div class="ntext">{notice_html(n["blocks"], link)}</div>'
    elif "amends" in n:
        body = "<p>改正告示の本文は、原本（新旧対照表）を見てください。改正した内容は、改正された告示のページに反映します。</p>"
    else:
        body = "<p>本文を文字として取り出せませんでした。原本を見てください。</p>"
    write(
        SITE / "notice" / nid / "index.html",
        page(root, n["title"], f'{"".join(head)}<dl class="facts" data-pagefind-ignore>{table}</dl>{body}', kind=n["kind"], desc=f'{n["number"]} {n["title"]}'),
    )
    return nid, None


def best_anchor(site, b):
    from .render import anchor

    ids = site.anchors.get(b["law"], ())
    for a in (anchor(b["article"], b["para"] or 1, b["item"]) if b["item"] else "", anchor(b["article"], b["para"]), anchor(b["article"])):
        if a in ids:
            return a
    return ""


def change_item(site, root, s):
    n = site.notices.get(s["id"], {})
    return f'{link_to(site, root, s["id"])} {jp.wareki(s.get("enforced") or n.get("date"))}施行　{source_line(n) if n else ""}'


def history_label(h):
    era, y = jp.era_of(h["date"])
    org = {"moc": "建設省", "mlit": "国土交通省"}.get(h["id"].split("-")[1], "")
    return f'{jp.wareki(h["date"])} {org}告示第{h["id"].rsplit("-", 1)[-1]}号'


# --- 一覧など --------------------------------------------------------------------


def home(site):
    groups = []
    for g in site.groups:
        items = "".join(
            f'<li><a href="law/{l["id"]}/">{esc(site.meta[l["id"]]["title"])}</a><small>{jp.wareki(site.meta[l["id"]]["enforced"])}施行</small></li>'
            for l in g["laws"]
            if l["id"] in site.meta
        )
        groups.append(f'<section class="card"><h2>{esc(g["name"])}</h2><ul>{items}</ul></section>')
    counts = {k: sum(n["kind"] == k for n in site.notices.values()) for k in ("告示", "通達")}
    recent = sorted((n for n in site.notices.values() if n["date"]), key=lambda n: (n["date"], n["id"]), reverse=True)[:8]
    news = "".join(f'<li><time>{jp.wareki(n["date"])}</time><a href="notice/{n["id"]}/">{esc(n["title"])}</a></li>' for n in recent)
    body = (
        f'<h1>{SITE_NAME}</h1><p class="lead">建築基準法と関連する法令・告示・通達の、現行の内容を閲覧できます。法令の「国土交通大臣が定める…」から告示へ、告示から根拠の条文へたどれます。</p>'
        f'<section class="card wide"><h2>新しい告示・通達</h2><ul class="news">{news}</ul><p><a href="updates/">改正情報をすべて見る</a>　<a href="notices/">告示 {counts["告示"]}件・通達 {counts["通達"]}件の一覧</a></p></section>'
        f'<div class="cards">{"".join(groups)}</div>'
    )
    write(SITE / "index.html", page("./", "", body, search=False, desc="建築基準法と関連する法令・告示・通達の現行の内容を閲覧できるサイト"))


def notices_page(site):
    rows = []
    for n in sorted(site.notices.values(), key=lambda n: (n["date"] or "", n["id"]), reverse=True):
        flags = []
        if n["id"] in site.repealed:
            flags.append("廃止")
        if "amends" in n:
            flags.append("改正告示")
        if any(s["status"] == "pending" for s in site.states.get(n["id"], [])):
            flags.append("未反映の改正あり")
        if unverified(n):
            flags.append("官報と未照合")
        tags = "".join(f"<em>{f}</em>" for f in flags)
        rows.append(
            f'<li data-k="{n["kind"]}" data-a="{int("amends" in n)}" data-x="{int(n["id"] in site.repealed)}"><a href="../notice/{n["id"]}/">{esc(n["title"])}</a>{tags}<small>{esc(n["number"])}　{jp.wareki(n["date"])}</small></li>'
        )
    body = (
        "<h1>告示・通達</h1>"
        '<div class="filter"><input type="search" id="nf" placeholder="題名・番号で絞り込む" aria-label="絞り込み">'
        '<label><input type="checkbox" value="告示" checked>告示</label><label><input type="checkbox" value="通達" checked>通達</label>'
        '<label><input type="checkbox" value="amend">改正告示も表示</label><label><input type="checkbox" value="gone">廃止も表示</label><output></output></div>'
        f'<ul class="nlist">{"".join(rows)}</ul>'
    )
    write(SITE / "notices" / "index.html", page("../", "告示・通達", body, search=False))


def updates_page(site):
    events = []
    for m in site.meta.values():
        for r in m["history"][:6]:
            if r["enforced"]:
                events.append((r["enforced"], "法令", f'<a href="../law/{m["id"]}/">{esc(m["title"])}</a><small>{esc(r["amended_by"] or "")}による改正の施行</small>'))
        for r in m["upcoming"]:
            events.append((r["enforced"] or "9999-12-31", "施行前", f'<a href="../law/{m["id"]}/">{esc(m["title"])}</a><small>{esc(r["amended_by"] or "")}による改正{("（" + esc(r["comment"]) + "）") if r["comment"] else ""}</small>'))
    for n in site.notices.values():
        if n["date"] and n["date"] >= "2018":
            mark = "　官報と未照合" if unverified(n) else ""
            events.append((n["date"], n["kind"], f'<a href="../notice/{n["id"]}/">{esc(n["title"])}</a><small>{esc(n["number"])}{mark}</small>'))
    out, seen = [], None
    for date, kind, text in sorted(events, key=lambda e: e[0], reverse=True)[:400]:
        month = "施行日未定" if date.startswith("9999") else f"{jp.wareki(date).split('月')[0]}月"
        if month != seen:
            out.append(("</ul>" if seen else "") + f'<h2>{month}</h2><ul class="news">')
            seen = month
        out.append(f'<li><time>{"" if date.startswith("9999") else jp.wareki(date)}</time><em class="k-{kind}">{kind}</em><span>{text}</span></li>')
    write(SITE / "updates" / "index.html", page("../", "改正情報", "<h1>改正情報</h1><p>法令は施行日、告示・通達は公布日の順に並べています。</p>" + waiting(site) + "".join(out) + "</ul>", search=False))


ONLINE = "2025-04-01"  # 官報発行サイトで全号を読めるようになった日


def waiting(site):
    """官報の登録を待っているもの。"""
    out = ""
    if site.leads:
        items = "".join(f"<li>{lead_item(x)}</li>" for x in site.leads)
        out += f'<div class="note bad"><b>官報で未確認の告示（{len(site.leads)}件）</b>国土交通省のページで見つけたものです。官報で確かめるまで、このサイトの本文には反映しません。<ul>{items}</ul></div>'
    old = sorted((n for n in site.notices.values() if unverified(n) and (n["date"] or "") >= ONLINE), key=lambda n: (n["date"], n["id"]), reverse=True)
    if old:
        items = "".join(f'<li>{link_to(site, "../", n["id"])} {jp.wareki(n["date"])}</li>' for n in old)
        out += f'<details class="note"><summary>国土交通省の資料から収録し、官報と未照合の告示のうち、官報発行サイトで確かめられるもの（{len(old)}件）</summary><ul>{items}</ul></details>'
    return out


def number_of_key(nid):
    """h12-moc-1454 → 平成12年建設省告示第1454号"""
    m = re.fullmatch(r"([shr])(\d+)-(moc|mlit)-(\d+)", nid)
    if not m:
        return nid
    return f"{dict(s='昭和', h='平成', r='令和')[m[1]]}{int(m[2])}年{dict(moc='建設省', mlit='国土交通省')[m[3]]}告示第{m[4]}号"


def missing_notices(site):
    """改正告示はあるのに、本文が公式の一覧に無い告示。"""
    out = {}
    for n in site.notices.values():
        for t in n.get("amends", []):
            if t not in site.notices:
                out.setdefault(t, []).append(n)
    return dict(sorted(out.items(), key=lambda e: ("shr".index(e[0][0]), e[0])))


def about_page(site):
    body = (CONFIG / "about.html").read_text("utf-8")
    pending = sum(any(s["status"] == "pending" for s in v) for v in site.states.values())
    live = sum(n["kind"] == "告示" and "amends" not in n and i not in site.repealed for i, n in site.notices.items())
    body = body.replace("{laws}", str(len(site.meta))).replace("{notices}", str(live)).replace("{pending}", str(pending))
    missing = missing_notices(site)
    body = body.replace("{missing_count}", str(len(missing))).replace(
        "{missing}", "".join(f"<li>{esc(number_of_key(t))}<small>（改正: {'、'.join(link_number(site, a) for a in items)}）</small></li>" for t, items in missing.items())
    )
    notes = [n for n in site.notices.values() if n["kind"] == "告示"]
    body = body.replace("{unverified}", str(sum(map(unverified, notes)))).replace("{verified}", str(sum(not unverified(n) for n in notes)))
    body = body.replace("{date}", jp.wareki(site.today))
    write(SITE / "about" / "index.html", page("../", "このサイトについて", body, search=False))


def quick_index(site):
    """検索欄の候補（題名・番号・略称）。本文の検索は Pagefind が受け持つ。"""
    laws = [[m["title"], m["abbrev"] or "", i, sorted(a[1:] for a in site.anchors[i] if "-" not in a)] for i, m in site.meta.items()]
    notices = [[n["title"], n["number"], i, int(i in site.repealed or "amends" in n)] for i, n in site.notices.items()]
    write(SITE / "assets" / "index.json", json.dumps({"laws": laws, "notices": notices}, ensure_ascii=False, separators=(",", ":")))


_site = None


def _init():
    global _site
    manual.sync()
    _site = Site()


def _run(job):
    func, arg = job
    return func(_site, arg)


def main():
    global _site
    p = argparse.ArgumentParser()
    p.add_argument("--jobs", type=int, default=4)
    args = p.parse_args()
    if SITE.exists():
        shutil.rmtree(SITE)
    manual.sync()
    _site = Site()
    shutil.copytree(ROOT / "site", SITE / "assets")
    home(_site)
    notices_page(_site)
    updates_page(_site)
    about_page(_site)
    quick_index(_site)
    write(SITE / "search" / "index.html", page("../", "検索", '<h1>検索</h1><div id="results"></div>', search=False))
    write(SITE / "404.html", page("/", "ページが見つかりません", '<h1>ページが見つかりません</h1><p><a href="/">最初のページへ</a></p>', search=False))
    write(SITE / "CNAME", DOMAIN + "\n")
    write(SITE / ".nojekyll", "")
    jobs = [(law_page, i) for i in _site.meta] + [(notice_page, i) for i in _site.notices]
    total = [0, 0]
    with ProcessPoolExecutor(args.jobs, initializer=_init) as pool:
        for key, stats in pool.map(_run, jobs, chunksize=8):
            if stats and stats[0]:
                total[0] += stats[0]
                total[1] += stats[1]
                print(f"  {_site.meta[key]['title']}: 大臣が定める {stats[0]} 箇所のうち {stats[1]} 箇所を告示へリンク")
    print(f"法令 {len(_site.meta)} 件、告示・通達 {len(_site.notices)} 件。大臣が定める {total[0]} 箇所のうち {total[1]} 箇所をリンク")
    return 0


if __name__ == "__main__":
    sys.exit(main())

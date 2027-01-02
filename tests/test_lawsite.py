from concurrent.futures import ThreadPoolExecutor

import pytest

from lawsite import amend, fetch_notices, jp, kanpo, llm, manual
from lawsite.common import CONFIG, official, read_json, write_json
from lawsite.fetch_notices import amended_keys, read_updates, split_header
from lawsite.refs import Names, basis_of, find_refs

NAMES = Names(read_json(CONFIG / "laws.json")["groups"])
LAW, ORDER, RULE = "325AC0000000201", "325CO0000000338", "325M50004000040"


def p(x, i=0):
    return {"t": "p", "x": x, "i": i}


def refs(text, **kw):
    abbr = {**kw.pop("abbr", {}), **NAMES.abbreviations(text)}
    return [(r.target, r.article, r.para, r.item) for r in find_refs(text, NAMES, abbr, **kw)]


# --- 数と番号 ---


@pytest.mark.parametrize("s,n", [("千三百五十八", 1358), ("一三五〇", 1350), ("２０", 20), ("元", 1), ("百", 100), ("二千四百六十四", 2464)])
def test_to_int(s, n):
    assert jp.to_int(s) == n


def test_kanji_round_trip():
    assert all(jp.to_int(jp.to_kanji(n)) == n for n in range(1, 3000))


def test_notice_key():
    m = jp.NOTICE_RE.search("平成十二年建設省告示第千三百五十八号")
    assert jp.key_from_match(m) == "h12-moc-1358"
    m = jp.NOTICE_RE.search("令和８年厚生労働省・国土交通省・環境省告示第2号")
    assert jp.key_from_match(m) == "r08-joint-2"


def test_era():
    assert jp.wareki("2019-05-01") == "令和元年5月1日"
    assert jp.wareki("2019-04-30") == "平成31年4月30日"


# --- 参照 ---


def test_full_name_and_abbreviation():
    text = "建築基準法施行令（以下「令」という。）第百十二条第一項の規定と、令第二十条の七第一項第二号"
    assert refs(text) == [(ORDER, "112", 1, ""), (ORDER, "20_7", 1, "2")]


def test_longer_name_wins_and_unknown_law_is_not_linked():
    assert refs("都市計画法第八条", abbr={"法": LAW}) == [("343AC0000000100", "8", 0, "")]
    assert refs("労働安全衛生法第八条", abbr={"法": LAW}) == []
    assert refs("労働安全衛生法第八条", own_law=LAW) == []


def test_list_of_articles_keeps_the_law():
    assert refs("都市計画法第八条及び第九条第二項", own_law=LAW) == [
        ("343AC0000000100", "8", 0, ""),
        ("343AC0000000100", "9", 2, ""),
    ]


def test_same_article_continuation():
    text = "建築基準法施行令第百十二条第八項及び第十四項第一号の規定"
    assert refs(text) == [(ORDER, "112", 8, ""), (ORDER, "112", 14, "1")]


def test_own_law():
    assert refs("第二十条第一項の規定", own_law=LAW) == [(LAW, "20", 1, "")]


def test_basis():
    blocks = [
        p("建築基準法施行令（昭和二十五年政令第三百三十八号）第二十条の二第一号イ（3）及びロ（3）並びに第二十条の三第二項第一号イ（3）、（4）、（6）及び（7）並びに第三号の規定に基づき、次のように定める。"),
        p("第一　令第二十八条第一項の規定による基準"),
    ]
    got = [(b["article"], b["para"], b["item"]) for b in basis_of("換気設備の構造方法を定める件", blocks, NAMES)]
    assert got == [("20_2", 0, "1"), ("20_3", 2, "1"), ("20_3", 2, "3")]


# --- 告示の取り込み ---


def test_split_header():
    body, history = split_header(
        [
            p("○木造建築物の軸組の設置の基準を定める件"),
            p("（平成十二年五月二十三日）（建設省告示第千三百五十二号）", 27),
            p("改正　平成一九年　九月二七日国土交通省告示第一二二七号", 13),
            p("同　二六年　一月一七日同　第　三九号", 13),
            p("建築基準法施行令第四十六条第四項の規定に基づき、次のように定める。"),
        ]
    )
    assert [b["x"][:8] for b in body] == ["建築基準法施行令"]
    assert history == [{"id": "h19-mlit-1227", "date": "2007-09-27"}, {"id": "h26-mlit-39", "date": "2014-01-17"}]


def test_read_updates():
    page = """建築基準法等に基づく告示の制定・改正の状況についてお知らせします。
    <p>【令和７年10月31日公布・令和７年11月１日施行】　・<a href="/a/1.pdf">技術的助言</a><br>
    ○避難上支障がない室を定める件（令和７年国土交通省告示第990号）<br>・<a href="/a/2.pdf">案文</a></p>"""
    (u,) = read_updates(page)
    assert (u["id"], u["date"], u["enforced"]) == ("r07-mlit-990", "2025-10-31", "2025-11-01")
    assert [d["url"] for d in u["docs"] + u["shared"]] == ["https://www.mlit.go.jp/a/2.pdf", "https://www.mlit.go.jp/a/1.pdf"]


def test_amended_keys():
    blocks = [p("不燃材料を定める件（平成十二年建設省告示第千四"), p("百号）の一部を次のように改正する。平成十二年建設省告示第千四百一号に規定する")]
    assert amended_keys("不燃材料を定める件の一部を改正する件", blocks, "x") == ["h12-moc-1400"]


# --- 改正の反映 ---

BASE = [
    p("令第百八条の二各号に掲げる要件を満たしている建築材料は、次に定めるものとする。"),
    p("一　コンクリート", 1),
    p("二　れんが", 1),
    p("三　瓦", 1),
    p("附　則", 3),
    p("一　この告示は、公布の日から施行する。"),
]


def patched(before, after, blocks=BASE):
    return [b["x"] for b in amend.apply_ops(blocks, amend.build_ops(before, after, blocks))]


def test_insert_and_renumber():
    got = patched(["一・二　（略）", "（新設）", "三　（略）"][1:], ["三　壁土", "四　（略）"])
    assert got[1:5] == ["一　コンクリート", "二　れんが", "三　壁土", "四　瓦"]
    assert got[-1] == BASE[-1]["x"]


def test_replace_and_delete():
    assert patched(["一　コンクリート", "二　れんが", "三　瓦"], ["一　コンクリート", "（削る）", "二　瓦"])[1:3] == ["一　コンクリート", "二　瓦"]


def test_unknown_paragraph_is_refused():
    with pytest.raises(amend.CannotApply):
        amend.build_ops(["二　タイル張りの壁"], ["二　タイル張りの床"], BASE)


@pytest.mark.parametrize(
    "op",
    [
        {"op": "insert", "at": 1, "new": "つ"},
        {"op": "replace", "at": 1, "old": "第三　設備は、次の部分とする。", "new": "い設備は、次の部分とする。"},
        {"op": "replace", "at": 1, "old": "一　設備とする。", "new": "一　設備と"},
    ],
)
def test_broken_paragraph_is_refused(op):
    with pytest.raises(amend.CannotApply):
        amend.check_shape(op)


MANUAL = """番号: 平成12年建設省告示第1454号
題名：Ｅの数値を算出する方法を定める件
制定: 平成12年5月31日
反映済み: 令和2年12月7日

第一　次のとおりとする。
一　甲
"""


def test_manual_notice():
    n = manual.parse(MANUAL)
    assert (n["id"], n["number"], n["date"], n["as_of"]) == ("h12-moc-1454", "平成十二年建設省告示第千四百五十四号", "2000-05-31", "2020-12-07")
    assert [b["i"] for b in n["blocks"]] == [0, 1]
    items = [{"id": "a", "date": "2020-12-07"}, {"id": "b", "date": "2021-01-01"}]
    assert [s["status"] for s in amend.current(n, items, "2027-01-01")[1]] == ["included", "pending"]


def test_manual_notice_refuses_unknown_header():
    with pytest.raises(ValueError):
        manual.parse(MANUAL.replace("制定", "制定日"))


class FakePage:
    """官報のような縦書きのページ。columns は（右から何列目, 上端, 文字, 大きさ）。"""

    width, height, images, page_number = 595, 842, [], 1

    def __init__(self, columns, rules=()):
        self.chars = []
        for n, top, text, size in columns:
            x = 540 - n * 12.6
            for i, t in enumerate(text):
                y = top + i * 8
                if t != "　":
                    self.chars.append({"text": t, "fontname": "Mincho", "size": size, "x0": x, "x1": x + size, "top": y, "bottom": y + 8})
        self.edges = [{"orientation": "h", "x0": a, "x1": b, "top": y, "bottom": y} for y, a, b in [(57, 38, 558), (793, 38, 558), *rules]]

    def flush_cache(self):
        pass

    def find_tables(self, settings=None):
        return []


@pytest.fixture
def gazette(monkeypatch, tmp_path):
    """上下 2 段。上の段の左端の告示が、下の段の右端へ続く。"""
    upper, lower = 62, 430
    page = FakePage(
        [
            (0, upper, "〇環境省告示第一号", 8),
            (1, upper, "　環境の秘密。", 8),
            (2, upper, "〇国土交通省告示第九千九百九十九号", 8),
            (3, upper, "　建築基準法（昭和二十五年法律第二百一号）の規定に基づき、試験の用途に供する建築物を次の", 8),
            (4, upper, "ように定める。", 8),
            (5, upper, "　　令和八年十月三十日　　　　　　　　　国土交通大臣　試験　太郎", 8),
            (6, upper, "　　　試験の建築物を定める件", 8),
            (7, upper, "第一　試験の建築物は、次に掲げるものとする。", 8),
            (0, lower, "一　甲", 8),
            (1, lower, "　　　附　則", 8),
            (2, lower, "　この告示は、公布の日から施行する。", 8),
            (4, lower, "　国会事項", 16),
            (7, lower, "破産者　秘密　花子", 8),
        ],
        [(425, 38, 558)],
    )

    class Pdf:
        pages = [page]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(kanpo.pdfplumber, "open", lambda path: Pdf())
    monkeypatch.setattr(kanpo, "NOTICES", tmp_path)
    monkeypatch.setattr(kanpo.consolidate, "main", lambda argv: 0)
    return tmp_path


def test_gazette_takes_only_building_notices(gazette):
    report = kanpo.run("x.pdf", "20261030h01819full00010032")
    (path,) = gazette.glob("*.json")
    n = read_json(path)
    assert (n["id"], n["title"], n["date"]) == ("r08-mlit-9999", "試験の建築物を定める件", "2026-10-30")
    assert [b["x"] for b in n["blocks"]] == [
        "建築基準法（昭和二十五年法律第二百一号）の規定に基づき、試験の用途に供する建築物を次のように定める。",
        "第一　試験の建築物は、次に掲げるものとする。",
        "一　甲",
        "附　則",
        "この告示は、公布の日から施行する。",
    ]
    assert n["enforced"] == "2026-10-30"
    assert "秘密" not in report + path.read_text("utf-8")
    assert "途中で切れている" not in report


def stored(folder, **change):
    """国土交通省のページから取り込んであった告示。番号が官報と違う。"""
    n = {"id": "r08-mlit-9998", "kind": "告示", "number": "令和八年国土交通省告示第九千九百九十八号", "date": "2026-10-30", "title": "試験の建築物を定める件"}
    n |= {"source": {"name": "mlit-updates"}, "docs": [{"label": "案文", "url": "a"}, {"label": "技術的助言", "url": "b"}]} | change
    write_json(folder / f"{n['id']}.json", n)


def test_gazette_replaces_mlit_record(gazette, monkeypatch):
    monkeypatch.setattr(kanpo, "PATCHES", gazette / "p")
    write_json(gazette / "p" / "r08-mlit-9998--h12-moc-1.json", {})
    stored(gazette)
    assert "番号は官報が正しい" in kanpo.run("x.pdf", "20261030h01819")
    assert [f.name for f in gazette.rglob("*.json")] == ["r08-mlit-9999.json"]
    n = read_json(gazette / "r08-mlit-9999.json")
    assert official(n) and [d["label"] for d in n["docs"]] == ["技術的助言"]


@pytest.mark.parametrize("change", [{"source": {"name": "manual"}}, {"history": [{"id": "h13-mlit-1", "date": "2001-01-01"}]}])
def test_gazette_keeps_manual_and_consolidated_text(gazette, change):
    stored(gazette, **change)
    assert "反映しなかった告示" in kanpo.run("x.pdf", "20261030h01819")
    assert [f.name for f in gazette.glob("*.json")] == ["r08-mlit-9998.json"]


def test_gazette_reading_order():
    # 右側だけが 2 段で、左側は段を通した組み。
    right = [(n, top, text, 8) for n in range(5) for top, text in ((62, "甲" * 20), (250, "乙" * 20))]
    page = FakePage([*right, (20, 62, "丙" * 80, 8)], [(241, 350, 558)])
    chars, edges = kanpo.sideways(page)
    order = []
    for u0, u1, v0, v1 in kanpo.regions(chars, edges):
        order.append({c["text"] for c in chars if u0 <= (c["x0"] + c["x1"]) / 2 < u1 and v0 <= (c["top"] + c["bottom"]) / 2 < v1})
    assert order == [{"甲"}, {"乙"}, {"丙"}]


def test_gazette_error_hides_content(monkeypatch, capsys, tmp_path):
    def fail(path):
        raise ValueError("破産者の名前")

    monkeypatch.setattr(kanpo, "read", fail)
    monkeypatch.setattr("sys.argv", ["kanpo", "20261030h01819.pdf", "--report", str(tmp_path / "r")])
    assert kanpo.main() == 1
    assert "破産者" not in capsys.readouterr().err


def test_gazette_enforced_date():
    p = lambda x: [{"t": "p", "x": x}]
    assert kanpo.enforced_on(p("附　則　この告示は、政令の施行の日（令和八年十一月一日）から施行する。"), "2026-10-30") == "2026-11-01"
    assert kanpo.enforced_on(p("附則　この告示は、別に定める日から施行する。"), "2026-10-30") is None


PAGE = """建築基準法等に基づく告示の制定・改正の状況
<p>【令和８年10月30日公布・令和８年11月１日施行】</p>
<p>○試験の建築物を定める件（令和８年国土交通省告示第9998号）</p><p><a href="/a.pdf">案文</a></p>
<p>○甲を定める件の一部を改正する件（令和８年国土交通省告示第9997号）</p><p><a href="/b.pdf">新旧対照表</a> <a href="/c.pdf">技術的助言</a></p>
"""


def test_mlit_page_only_leaves_leads(monkeypatch, tmp_path):
    """官報で取り込んだ告示は番号が違っても手がかりに出さず、新しい告示は本文を取り込まない。"""
    write_json(tmp_path / "n" / "r08-mlit-9999.json", {"id": "r08-mlit-9999", "title": "試験の建築物を定める件", "date": "2026-10-30", "source": {"name": "kanpo"}})
    for name, value in {
        "NOTICES": tmp_path / "n",
        "LEADS": tmp_path / "leads.json",
        "fetch": lambda url: PAGE.encode(),
        "list_url": lambda text: "x",
        "read_list": lambda data, conf: [],
        "read_body": lambda url, tables=True: ([{"t": "p", "x": "甲を定める件（平成十二年建設省告示第千号）の一部を次のように改正する。"}], []),
        "ProcessPoolExecutor": ThreadPoolExecutor,
    }.items():
        monkeypatch.setattr(fetch_notices, name, value)
    monkeypatch.setattr("sys.argv", ["fetch_notices"])
    assert fetch_notices.main() == 0
    (x,) = read_json(tmp_path / "leads.json")
    assert (x["id"], x["amends"]) == ("r08-mlit-9997", ["h12-moc-1000"])
    kinds = {read_json(f).get("kind") for f in (tmp_path / "n").glob("t-*.json")}
    assert kinds == {"通達"}
    assert len(list((tmp_path / "n").iterdir())) == 2


def test_transplant_keeps_the_difference_of_the_source():
    text = "排煙口が、床面からの高さが、二・一メートル以上で、かつ、天井の高さの二分の一以上の壁の部分に設けられていること。"
    before = text.replace("高さが、二", "高さが二")
    after = before.replace("二分の一以上", "三分の二以上")
    assert amend.transplant(before, after, text) == text.replace("二分の一以上", "三分の二以上")


def test_apply_refuses_changed_text():
    with pytest.raises(amend.CannotApply):
        amend.apply_ops(BASE, [{"op": "delete", "at": 1, "old": "一　木材"}])


def test_current_reports_each_amendment(monkeypatch):
    ops = [{"op": "replace", "at": 2, "old": "二　れんが", "new": "二　陶磁器質タイル"}]
    patches = {"a": {"ops": ops, "base": amend.digest(BASE), "method": "rule"}, "b": {"ops": [], "reason": "表"}}
    monkeypatch.setattr(amend, "read_json", lambda path, default=None: patches.get(path.stem.split("--")[0], default))
    notice = {"id": "t", "date": "2000-01-01", "blocks": BASE, "history": [{"id": "old"}]}
    rec = lambda i, d: {"id": i, "date": d, "enforced": d}
    blocks, states = amend.current(
        notice, [rec("old", "2010-01-01"), rec("a", "2020-01-01"), rec("b", "2021-01-01"), rec("c", "2099-01-01")], "2026-01-01"
    )
    assert [s["status"] for s in states] == ["included", "applied", "pending", "future"]
    assert blocks[2]["x"] == "二　陶磁器質タイル"


# --- Claude の答えの検証 ---

SOURCE = "第二号中「れんが」を「陶磁器質タイル」に改める。四　繊維強化セメント板"


def test_llm_edit_found_in_source_is_accepted():
    edits = [{"op": "replace", "at": 2, "new": "二　陶磁器質タイル"}, {"op": "insert", "at": 4, "new": "四　繊維強化セメント板"}]
    got = amend.apply_ops(BASE, llm.verify(edits, BASE, SOURCE))
    assert [b["x"] for b in got[2:5]] == ["二　陶磁器質タイル", "三　瓦", "四　繊維強化セメント板"]


@pytest.mark.parametrize(
    "edit",
    [
        {"op": "replace", "at": 2, "new": "二　石膏ボード"},
        {"op": "insert", "at": 4, "new": "四　石膏ボード"},
        {"op": "replace", "at": 99, "new": "二　陶磁器質タイル"},
        {"op": "cell", "at": 2, "row": 0, "col": 0, "new": "陶磁器質タイル"},
        {"op": "replace", "at": 2, "new": ""},
    ],
)
def test_llm_edit_not_in_source_is_refused(edit):
    with pytest.raises(amend.CannotApply):
        llm.verify([edit], BASE, SOURCE)


def test_table_cells_join_only_over_empty_cells():
    from lawsite.render import notice_html

    block = {"t": "table", "rows": [["甲", "", "乙"], ["", "", "丙\n丁"]], "spans": [[0, 0, 2, 2], [0, 2, 2, 1]]}
    html = notice_html([block, {"t": "p", "x": "〔図は未収録〕", "i": 1, "gap": True}], lambda t: t)
    assert '<td rowspan="2" colspan="2">甲</td><td>乙</td>' in html
    assert "<tr><td>丙<br>丁</td></tr>" in html  # 空でない欄には重ねない
    assert '<p class="l1 gap">' in html


def test_only_gazette_and_manual_notices_are_shown():
    from lawsite import build

    def notice(kind, source):
        return {"kind": kind, "source": {"name": source}}

    assert [build.shown(notice("告示", s)) for s in ("kanpo", "manual", "mlit-list", "mlit-updates")] == [True, True, False, False]
    assert build.shown(notice("通達", "mlit-list"))


def test_lead_is_dropped_once_reflected():
    from lawsite.build import reflected

    n = {"date": "2000-05-31", "as_of": "2025-03-27", "history": [{"id": "r08-mlit-1", "date": "2026-05-29"}]}
    assert reflected(n, {"id": "r01-mlit-203", "date": "2019-06-25"})
    assert reflected(n, {"id": "r08-mlit-1", "date": "2026-05-29"})
    assert not reflected(n, {"id": "r08-mlit-2", "date": "2026-06-01"})

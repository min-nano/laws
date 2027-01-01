import pytest

from lawsite import amend, jp, llm, manual
from lawsite.common import CONFIG, read_json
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

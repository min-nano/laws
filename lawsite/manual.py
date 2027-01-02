"""manual/*.txt に手で書いた告示を data/notices/ に取り込む（書き方は docs/manual.md）。"""
import re
import sys

from . import jp
from .common import NOTICES, ROOT, read_json, write_json

MANUAL = ROOT / "manual"
FIELDS = {"番号", "題名", "制定", "反映済み", "原本"}


def indent(text):
    """項番号の種類 → 字下げ（第一・1 → 0、一 → 1、イ → 2、（1） → 3）。"""
    from .amend import marker, number_of

    kind = (number_of(marker(text)) or "?")[0]
    return {"d": 0, "n": 0, "k": 1, "i": 2, "p": 3}.get(kind, 0)


def parse(text, name=""):
    head, _, body = text.replace("\r\n", "\n").lstrip("\ufeff\n").partition("\n\n")
    meta = {}
    for line in head.splitlines():
        key, sep, value = re.sub("：", ":", line, count=1).partition(":")
        if not sep or key.strip() not in FIELDS:
            raise ValueError(f"{name}: 見出しを読めません: {line}")
        meta[key.strip()] = value.strip()
    for key in ("番号", "題名", "制定"):
        if not meta.get(key):
            raise ValueError(f"{name}: 「{key}」がありません")
    m = jp.NOTICE_RE.fullmatch(meta["番号"])
    nid = m and jp.key_from_match(m)
    if not nid:
        raise ValueError(f"{name}: 番号を読めません: {meta['番号']}")
    dates = {}
    for key in ("制定", "反映済み"):
        if meta.get(key):
            dates[key] = jp.parse_date(meta[key])
            if not dates[key]:
                raise ValueError(f"{name}: 「{key}」の日付を読めません: {meta[key]}")
    lines = [x.strip() for x in body.splitlines() if x.strip()]
    if not lines:
        raise ValueError(f"{name}: 本文がありません")
    source = {"name": "manual"}
    if meta.get("原本"):
        if not re.match("https?://", meta["原本"]):
            raise ValueError(f"{name}: 「原本」は http(s) の URL で書いてください")
        source["url"] = meta["原本"]
    year = "元" if m["year"] == "元" or jp.to_int(m["year"]) == 1 else jp.to_kanji(jp.to_int(m["year"]))
    return {
        "id": nid,
        "kind": "告示",
        "title": meta["題名"],
        "number": f"{m['era']}{year}年{m['org']}告示第{jp.to_kanji(jp.to_int(m['num']))}号",
        "date": dates["制定"],
        "org": m["org"],
        "source": source,
        **({"as_of": dates["反映済み"]} if "反映済み" in dates else {}),
        "history": [],
        "figure_pages": [],
        "blocks": [{"t": "p", "x": x, "i": indent(x)} for x in lines],
    }


def sync():
    """変わったものだけを書く。読めないファイルがあれば ValueError。"""
    for path in sorted(MANUAL.glob("*.txt")):
        notice = parse(path.read_text("utf-8"), path.name)
        target = NOTICES / f"{notice['id']}.json"
        if read_json(target) != notice:
            write_json(target, notice)
            print(f"手動の告示を取り込みました: {notice['id']} {notice['title']}", file=sys.stderr)

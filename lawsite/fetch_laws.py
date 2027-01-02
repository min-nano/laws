"""e-Gov 法令 API（v2）から現行の法令を取得し、data/laws/ に置く。

改正の有無は改正履歴（law_revisions）の ID で見て、変わったものだけ本文を取り直す。
"""
import json
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from .common import LAWS, fetch, law_entries, read_json, write_json, write_text

API = "https://laws.e-gov.go.jp/api/2"
# 直前に改行を入れる要素。文字と混ざらない（空白が意味を持たない）ものだけにする。
BLOCKS = (
    "LawBody|TOC|MainProvision|SupplProvision|Part|Chapter|Section|Subsection|Division|Article|ArticleCaption|"
    "ArticleTitle|Paragraph|ParagraphCaption|ParagraphNum|ParagraphSentence|Item|ItemTitle|ItemSentence|Subitem\\d+|"
    "TableStruct|Table|TableRow|TableColumn|AppdxTable|AppdxNote|AppdxStyle|AppdxFig|AppdxFormat|Appdx|FigStruct|"
    "StyleStruct|NoteStruct|List|Remarks"
)


def pretty(xml):
    """git の差分で変更箇所が見えるよう、要素ごとに改行する。"""
    return re.sub(rf"(?<=>)(?=<(?:{BLOCKS})[ >/])", "\n", xml) + "\n"


def revisions(law_id):
    return json.loads(fetch(f"{API}/law_revisions/{law_id}"))["revisions"]


def pick_current(revs):
    for r in revs:
        if r["current_revision_status"] == "CurrentEnforced":
            return r
    return None


def brief(rev):
    return {
        "revision_id": rev["law_revision_id"],
        "amended_by": rev["amendment_law_title"],
        "amended_by_num": rev["amendment_law_num"],
        "promulgated": rev["amendment_promulgate_date"],
        "enforced": rev["amendment_enforcement_date"] or rev["amendment_scheduled_enforcement_date"],
        "comment": rev["amendment_enforcement_comment"],
    }


def update(entry):
    law_id = entry["id"]
    folder = LAWS / law_id
    old = read_json(folder / "meta.json", {})
    revs = revisions(law_id)
    current = pick_current(revs)
    if current is None:
        raise RuntimeError(f"{entry['title']}: 現行の版が見つかりません（廃止の可能性）")
    rev_id = current["law_revision_id"]
    stamp = current["updated"]
    changed = not (
        old.get("revision_id") == rev_id and old.get("updated") == stamp and (folder / "law.xml").exists()
    )
    law_num = old.get("law_num")
    if changed:
        text = fetch(f"{API}/law_data/{rev_id}?response_format=xml").decode("utf-8")
        law_num = re.search(r"<law_num>(.*?)</law_num>", text).group(1)
        body = re.search(r"<Law [\s\S]*</Law>", text).group(0)
        for src in sorted(set(re.findall(r'<Fig src="([^"]+)"', body))):
            # 様式の PDF は大きいので持たず、表示のときに e-Gov へリンクする。
            name = src.rsplit("/", 1)[-1]
            if name.lower().endswith(".pdf") or (folder / "pict" / name).exists():
                continue
            try:
                data = fetch(f"{API}/attachment/{rev_id}?src={urllib.parse.quote(src)}")
            except Exception as e:  # 図が無くても本文は出す
                print(f"  図を取得できません: {entry['title']} {src}: {e}", file=sys.stderr)
                continue
            (folder / "pict").mkdir(parents=True, exist_ok=True)
            (folder / "pict" / name).write_bytes(data)
        write_text(folder / "law.xml", pretty(body))
    meta = {
        "id": law_id,
        "title": current["law_title"],
        "law_num": law_num,
        "abbrev": current["abbrev"],
        "updated": stamp,
        **brief(current),
        "upcoming": [brief(r) for r in reversed(revs) if r["current_revision_status"] == "UnEnforced"],
        "history": [
            brief(r) for r in revs if r["current_revision_status"] in ("CurrentEnforced", "PreviousEnforced")
        ][:30],
    }
    write_json(folder / "meta.json", meta)
    return changed, meta


def main():
    failed = 0
    with ThreadPoolExecutor(3) as pool:
        jobs = [(law, pool.submit(update, law)) for _, law in law_entries()]
        for law, job in jobs:
            try:
                changed, meta = job.result()
                if changed:
                    print(f"更新: {meta['title']}（{meta['revision_id']}）")
            except Exception as e:
                failed += 1
                print(f"失敗: {law['title']}: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

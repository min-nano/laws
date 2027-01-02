"""施行日が来た改正告示を、手元の告示の本文に反映する。

1. 新旧対照表から機械的に編集を作る（amend.build_ops）。
2. 作れなかったもののうち、官報から取り出した改正だけを、--llm を付けたときだけ Claude に頼む（llm.py）。答えは原本の文字と
   突き合わせ、確かめられたものだけ使う。
結果は data/patches/ に残すので、同じ改正を二度処理しない。
"""
import argparse
import datetime
import sys
from concurrent.futures import ProcessPoolExecutor

from . import amend, compare, manual, pdftext
from .common import NOTICES, fetch, official, read_json, write_json


def today():
    jst = datetime.timezone(datetime.timedelta(hours=9))
    return datetime.datetime.now(jst).strftime("%Y-%m-%d")


def load_sections(record):
    """改正告示の原本 →（対照表の並び, 原本の全文のブロック）"""
    if "sections" in record:  # 官報から取り込んだもの。原本を取りに行かず、記録にある対照表を使う
        return record["sections"], record.get("full")
    data = fetch(record["source"]["url"])
    if "全部を改正" in record["title"]:
        from .fetch_notices import split_header

        return [], split_header(pdftext.extract(data)[0])[0]
    return compare.sections(data), None


def _job(record):
    try:
        return record["id"], load_sections(record), None
    except Exception as e:
        return record["id"], None, f"{type(e).__name__}: {e}"


def by_rule(amending, target, blocks, loaded):
    sections, full = loaded
    if full is not None:
        # 「…の全部を次のように改正する」。前文・日付・大臣名・題名の後が新しい本文。
        start = next((i + 1 for i, b in enumerate(full[:10]) if b.get("x", "").endswith(("定める件", "定める等の件", "基準"))), None)
        if start is None:
            raise amend.CannotApply("全部改正の本文の始まりが分からない")
        return [{"op": "all", "blocks": full[start:]}]
    mine = [s for s in sections if s["target"] == target]
    if not mine and len(amending["amends"]) == 1 and len(sections) == 1:
        mine = sections
    if not mine:
        raise amend.CannotApply("新旧対照表の中に、この告示の部分が見つからない")
    ops = amend.build_ops([x for s in mine for x in s["before"]], [x for s in mine for x in s["after"]], blocks)
    if any(s["complex"] for s in mine) and any(op["op"] == "insert" for op in ops):
        # 欄の中の表は文字が並びとして崩れる。加える段落が表の一部かもしれないので見送る。
        raise amend.CannotApply("新旧対照表に表・図・囲みが含まれる")
    return ops


def count_untried(date):
    n = 0
    for target, items in amend.amendments().items():
        notice = read_json(NOTICES / f"{target}.json")
        if not notice or "amends" in notice:
            continue
        for a, s in zip(items, amend.current(notice, items, date)[1]):
            tried = read_json(amend.patch_path(s["id"], target), {}).get("tried_llm") and not s["stale"]
            n += official(a) and s["status"] == "pending" and not tried
    return n


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--llm", type=int, default=0, metavar="N", help="機械で反映できない改正を、最大 N 件まで Claude に頼む")
    p.add_argument("--retry", action="store_true", help="未反映のものを、機械の処理からやり直す")
    p.add_argument("--count-untried", action="store_true", help="まだ Claude に頼んでいない未反映の件数だけを出す")
    args = p.parse_args(argv)
    date = today()
    manual.sync()
    if args.count_untried:
        print(count_untried(date))
        return 0
    work = []
    needed = {}
    for target, items in sorted(amend.amendments().items()):
        notice = read_json(NOTICES / f"{target}.json")
        if not notice or "amends" in notice:
            continue
        _, states = amend.current(notice, items, date)
        todo = []
        for a, s in zip(items, states):
            patch = read_json(amend.patch_path(a["id"], target))
            if s["status"] == "pending" and (args.retry or s["stale"] or args.llm and official(a) and not patch.get("tried_llm")):
                todo.append(a["id"])
                needed[a["id"]] = a
        if todo:
            work.append((notice, items, set(todo)))
    print(f"反映を試みる改正 {sum(len(t) for _, _, t in work)} 件（改正告示 {len(needed)} 件）")
    loaded = {}
    with ProcessPoolExecutor(4) as pool:
        for rid, value, error in pool.map(_job, needed.values()):
            loaded[rid] = value
            if error:
                print(f"原本を読めません: {rid}: {error}", file=sys.stderr)
    counts = {}
    budget = args.llm
    for notice, items, todo in work:
        target = notice["id"]
        for n, a in enumerate(items):
            if a["id"] not in todo or loaded[a["id"]] is None:
                continue
            # ここまでの改正を当てた状態が、この改正の前の本文。
            blocks, _ = amend.current(notice, items[:n], date)
            path = amend.patch_path(a["id"], target)
            old = read_json(path, {})
            patch = {"amend": a["id"], "target": target, "base": amend.digest(blocks), "method": "rule"}
            try:
                patch["ops"] = by_rule(a, target, blocks, loaded[a["id"]])
                amend.apply_ops(blocks, patch["ops"])
            except amend.CannotApply as e:
                patch.update(ops=[], method=None, reason=str(e))
                if old.get("tried_llm") and old.get("base") == patch["base"]:
                    patch["tried_llm"] = True
                elif budget > 0 and official(a):
                    from . import llm

                    if llm.fill(patch, a, notice, blocks):
                        budget -= 1
                    elif not patch.get("tried_llm"):
                        print("Claude に頼めなかったので、この実行では以後は頼みません", file=sys.stderr)
                        budget = 0
            write_json(path, patch)
            key = patch["method"] or "pending"
            counts[key] = counts.get(key, 0) + 1
    print("結果:", counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())

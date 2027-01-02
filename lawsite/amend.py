"""改正告示を、手元の告示の本文に反映するための編集（パッチ）を作り、当てる。

新旧対照表から機械的に作れるものは機械で作る。1 箇所でも確かめられなければ、その告示への
反映は全体を見送って「未反映」とし、Claude に任せる（llm.py）か、人が手で直す。

編集は当てる前の段落の番号（at）で持つ:
  {"op": "replace", "at": 3, "old": "…", "new": "…"}
  {"op": "delete", "at": 4, "old": "…"}
  {"op": "insert", "at": 5, "new": "…", "i": 1}      at の段落の前に入れる
  {"op": "cell", "at": 6, "row": 1, "col": 2, "old": "…", "new": "…"}   表のセル
  {"op": "all", "blocks": [...]}                     全部改正
"""
import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher

from . import jp
from .common import NOTICES, PATCHES, read_json
from .pdftext import MARKER

OMIT = re.compile(r"[（(]略[）)]")
NEW = re.compile(r"^[（(]新設[）)]$")
GONE = re.compile(r"^[（(]削[るり除]?[）)]$")
RANGE = re.compile(r"^(?P<a>[^～〜（(]{1,6}|[（(][^～〜]{1,4}[)）])[～〜](?P<b>[^（(　]{1,6}|[（(].{1,4}[)）])(?:[（(]略[）)])$")
IROHA = "イロハニホヘトチリヌルヲワカヨタレソツネナラム"


def norm(s):
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s+", "", s).replace("〜", "~").replace("―", "-").replace("‐", "-").replace("−", "-").replace("－", "-").replace("○", "〇").replace("っ", "つ")


class CannotApply(Exception):
    """機械では確かめきれない。"""


def marker(text):
    m = MARKER.match(text)
    return norm(m[0]) if m else ""


def number_of(mark):
    """項番号 →（種類, 番号）。十四 →（k, 14）、第二 →（d, 2）、ハ →（i, 3）、（２） →（p, 2）"""
    if mark in IROHA and mark:
        return "i", IROHA.index(mark) + 1
    m = re.fullmatch(r"(第?)([一二三四五六七八九十百]+)", mark)
    if m:
        return ("d" if m[1] else "k"), jp.to_int(m[2])
    m = re.fullmatch(r"(\(?)([0-9]+)\)?", mark)
    if m:
        return ("p" if m[1] else "n"), int(m[2])
    return None


def expand(text):
    """「十四～十七　（略）」→ [(種類, 14), …]。「三　（略）」も 1 つの範囲として扱う。"""
    t = norm(text)
    m = RANGE.match(t)
    if m:
        a, b = number_of(m["a"]), number_of(m["b"])
        if a and b and a[0] == b[0] and a[1] <= b[1]:
            return [(a[0], n) for n in range(a[1], b[1] + 1)]
        return None
    m = re.match(r"^(.{1,6}?)[（(]略[）)]$", t)
    if m:
        a = number_of(m[1])
        return [a] if a else None
    return None


def align(before, after):
    """改正前・改正後の段落を突き合わせる。→ [(前 or None, 後 or None)]"""
    if len(before) * len(after) > 400000:
        raise CannotApply("対照表が大きすぎる")
    nb, na = [norm(x) for x in before], [norm(x) for x in after]

    def score(i, j):
        if nb[i] == na[j]:
            return 2.0
        if NEW.match(nb[i]) or GONE.match(na[j]):
            return 1.2 if not (NEW.match(nb[i]) and GONE.match(na[j])) else -1
        if bool(OMIT.search(nb[i])) != bool(OMIT.search(na[j])):
            return -1
        s = SequenceMatcher(None, nb[i], na[j], autojunk=False)
        if s.real_quick_ratio() < 0.5:
            return -1
        r = s.ratio()
        return r if r >= 0.5 else -1

    n, m = len(before), len(after)
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    move = [[None] * (m + 1) for _ in range(n + 1)]
    for i in range(n, -1, -1):
        for j in range(m, -1, -1):
            options = []
            if i < n and j < m:
                s = score(i, j)
                if s > 0:
                    options.append((s + best[i + 1][j + 1], "both"))
            if i < n:
                options.append((best[i + 1][j], "before"))
            if j < m:
                options.append((best[i][j + 1], "after"))
            if options:
                best[i][j], move[i][j] = max(options, key=lambda o: o[0])
    out, i, j = [], 0, 0
    while move[i][j]:
        step = move[i][j]
        b = before[i] if step != "after" else None
        a = after[j] if step != "before" else None
        i += step != "after"
        j += step != "before"
        if b is not None and NEW.match(norm(b)):
            b = None
        if a is not None and GONE.match(norm(a)):
            a = None
        if a is not None or b is not None:
            out.append((b, a))
    return out


def locate(pairs, blocks):
    """改正前の段落が、本文のどの段落かを決める。→ 各組の段落番号（の並び）か None"""
    texts = [norm(b["x"]) if b["t"] == "p" else None for b in blocks]
    index = {}
    for i, t in enumerate(texts):
        if t:
            index.setdefault(t, []).append(i)
    where = [None] * len(pairs)
    hits = [index.get(norm(b), []) if b is not None else [] for b, _ in pairs]
    for n, h in enumerate(hits):
        if len(h) == 1:
            where[n] = [h[0]]
    fixed = [w[0] for w in where if w]
    if fixed != sorted(fixed):
        raise CannotApply("段落の順序が本文と合わない")

    def bounds(n):
        lo = next((where[k][-1] for k in range(n - 1, -1, -1) if where[k]), -1)
        hi = next((where[k][0] for k in range(n + 1, len(pairs)) if where[k]), len(blocks))
        return lo, hi

    for n, h in enumerate(hits):
        if len(h) > 1:
            lo, hi = bounds(n)
            inside = [i for i in h if lo < i < hi]
            if len(inside) == 1:
                where[n] = inside
    marks = []
    suppl = False  # 附則の中の項番号は、本則の項と取り違えないよう見ない。
    for b in blocks:
        text = b.get("x", "")
        if re.match(r"附[　 ]*則", text):
            suppl = True
        elif re.match(r"別[表記図]", text):
            suppl = False
        marks.append(number_of(marker(text)) if text and not suppl else None)
    for n, (b, _) in enumerate(pairs):
        wanted = expand(b) if b is not None and where[n] is None else None
        if not wanted:
            continue
        lo, hi = bounds(n)
        found, pos = [], lo + 1
        for w in wanted:
            i = next((i for i in range(pos, hi) if marks[i] == w), None)
            if i is None:
                break
            found.append(i)
            pos = i + 1
        if len(found) == len(wanted):
            where[n] = found
    return where


def flat(s):
    """長さを変えずに、字体の違いだけをそろえる。"""
    out = []
    for c in s:
        n = unicodedata.normalize("NFKC", c)
        c = n if len(n) == 1 else c
        out.append({"○": "〇", "っ": "つ", "―": "-", "‐": "-", "−": "-"}.get(c, c))
    return "".join(out)


def locate_similar(pairs, where, blocks):
    """取得元の本文の誤字などで完全には一致しない段落を、前後の段落の間で 1 つに決まるときだけ採る。"""
    for n, (b, a) in enumerate(pairs):
        if b is None or where[n] is not None or OMIT.search(b) or a is not None and norm(a) == norm(b) or len(norm(b)) < 15:
            continue
        lo = next((where[k][-1] for k in range(n - 1, -1, -1) if where[k]), -1)
        hi = next((where[k][0] for k in range(n + 1, len(pairs)) if where[k]), len(blocks))
        scores = []
        for i in range(lo + 1, hi):
            if blocks[i]["t"] == "p" and marker(blocks[i]["x"]) == marker(b):
                m = SequenceMatcher(None, norm(blocks[i]["x"]), norm(b), autojunk=False)
                if m.real_quick_ratio() > 0.9 and m.quick_ratio() > 0.9:
                    scores.append((m.ratio(), i))
        scores.sort(reverse=True)
        if scores and scores[0][0] >= 0.93 and (len(scores) == 1 or scores[1][0] < scores[0][0] - 0.05):
            where[n] = [scores[0][1]]
    return where


def transplant(before, after, text):
    """before → after の変更を、before とわずかに違う text に移す。前後の文字ごと 1 箇所に決まる変更だけ。"""
    b, a, t = flat(before), flat(after), flat(text)
    edits = []
    for tag, i, j, k, m in SequenceMatcher(None, b, a, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        left, right = b[max(0, i - 8) : i], b[j : j + 8]
        piece = left + b[i:j] + right
        if t.count(piece) != 1 or len(left) + len(right) < 6:
            raise CannotApply(f"改正前の段落が本文と違う: {before[:40]}")
        at = t.index(piece) + len(left)
        edits.append((at, at + j - i, after[k:m]))
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def replace_marker(text, mark):
    """段落の頭の項番号だけを付け替える。"""
    m = MARKER.match(text)
    kind, n = mark
    old = m[0]
    if kind == "i":
        new = IROHA[n - 1]
    elif kind in "dk":
        new = ("第" if kind == "d" else "") + jp.to_kanji(n)
    else:
        digits = str(n)
        if re.search("[０-９]", old):
            digits = digits.translate(str.maketrans("0123456789", "０１２３４５６７８９"))
        new = re.sub(r"[0-9０-９]+", digits, old)
    return new + text[len(old) :]


def build_ops(before, after, blocks):
    """新旧の段落の並び → 本文への編集。確かめられなければ CannotApply。"""
    if not before or not after:
        raise CannotApply("新旧対照表を読み取れない")
    pairs = align(before, after)
    where = locate_similar(pairs, locate(pairs, blocks), blocks)
    ops = []
    for n, (b, a) in enumerate(pairs):
        if b is not None and a is not None and norm(a) == norm(b):
            continue
        if b is not None and a is not None:
            old_range, new_range = expand(b), expand(a)
            if old_range or new_range:
                if not (old_range and new_range and len(old_range) == len(new_range)) or where[n] is None:
                    raise CannotApply(f"略された項の対応が分からない: {b[:30]}")
                for i, mark in zip(where[n], new_range):
                    ops.append({"op": "replace", "at": i, "old": blocks[i]["x"], "new": replace_marker(blocks[i]["x"], mark)})
                continue
            if OMIT.search(a) or OMIT.search(b):
                raise CannotApply(f"段落の中が略されている: {b[:30]}")
            if where[n] is None:
                raise CannotApply(f"改正前の段落が本文に見つからない: {b[:40]}")
            i = where[n][0]
            new = a if norm(blocks[i]["x"]) == norm(b) else transplant(b, a, blocks[i]["x"])
            ops.append({"op": "replace", "at": i, "old": blocks[i]["x"], "new": new})
        elif a is None:
            if where[n] is None:
                raise CannotApply(f"削る段落が本文に見つからない: {b[:40]}")
            old_range = expand(b)
            for i in where[n]:
                if old_range and i + 1 < len(blocks) and blocks[i + 1].get("i", 0) > blocks[i].get("i", 0):
                    raise CannotApply(f"削る項に細目がある: {b[:30]}")
                ops.append({"op": "delete", "at": i, "old": blocks[i]["x"]})
        else:
            if OMIT.search(a):
                raise CannotApply(f"加える段落が略されている: {a[:30]}")
            ops.append({"op": "insert", "at": insert_position(n, pairs, where, blocks), "new": a, "i": level(a, blocks)})
    if not ops:
        raise CannotApply("変更箇所を読み取れない")
    for op in ops:
        check_shape(op)
    return ops


def check_shape(op):
    """対照表の段落を読み違えた（途中で切れた・項番号が落ちた）ときの形をしていないか。"""
    old, new = op.get("old"), op.get("new")
    if op["op"] == "insert" and not marker(new) and not (new.endswith("。") and len(new) > 8):
        raise CannotApply(f"加える段落が途中で切れている: {new[:30]}")
    if op["op"] == "replace" and (marker(old) and not marker(new) or old.endswith("。") and not new.endswith("。")):
        raise CannotApply(f"改正後の段落が途中で切れている: {new[:30]}")


def insert_position(n, pairs, where, blocks):
    """加える段落の位置。すぐ後ろの段落の前か、本則の末尾。"""
    for k in range(n + 1, len(pairs)):
        if pairs[k][0] is not None:
            if where[k] is None:
                break
            return where[k][0]
    for k in range(n - 1, -1, -1):
        if pairs[k][0] is not None:
            if where[k] is None:
                break
            i = where[k][-1] + 1
            if i == len(blocks) or blocks[i]["t"] == "p" and re.match(r"附[　 ]*則|別表|第[一二三四五六七八九十]+", blocks[i]["x"]):
                return i
            break
    raise CannotApply(f"加える位置が分からない: {pairs[n][1][:30]}")


def level(text, blocks):
    """同じ種類の項番号の段落に字下げをそろえる。"""
    mark = number_of(marker(text))
    for b in blocks:
        if b["t"] == "p" and mark and (number_of(marker(b["x"])) or "?")[0] == mark[0]:
            return b["i"]
    return 1


def apply_ops(blocks, ops):
    """編集を当てた新しい並びを返す。元の文字が合わなければ CannotApply。"""
    if ops and ops[0]["op"] == "all":
        return [dict(b) for b in ops[0]["blocks"]]
    out = [dict(b) for b in blocks]
    for n, op in sorted(enumerate(ops), key=lambda e: (e[1]["at"], e[1]["op"] != "insert", e[0]), reverse=True):
        at = op["at"]
        if op["op"] == "insert":
            out.insert(at, {"t": "p", "x": op["new"], "i": op.get("i", 1), "by": True})
            continue
        if op["op"] == "cell":
            rows = [list(r) for r in out[at]["rows"]] if at < len(out) and out[at]["t"] == "table" else []
            if not rows or rows[op["row"]][op["col"]] != op["old"]:
                raise CannotApply("本文が編集を作ったときと違う")
            rows[op["row"]][op["col"]] = op["new"]
            out[at] = {**out[at], "rows": rows, "by": True}
            continue
        if at >= len(out) or out[at]["t"] != "p" or out[at]["x"] != op["old"]:
            raise CannotApply("本文が編集を作ったときと違う")
        if op["op"] == "delete":
            del out[at]
        else:
            out[at] = {**out[at], "x": op["new"], "by": True}
    return out


def digest(blocks):
    return hashlib.sha1(json.dumps([b.get("x") or b.get("rows") for b in blocks], ensure_ascii=False).encode()).hexdigest()[:12]


def patch_path(amend, target):
    return PATCHES / f"{amend}--{target}.json"


def amendments():
    """改正される告示 → 改正告示の記録（施行の早い順）。"""
    out = {}
    for path in sorted(NOTICES.glob("*.json")):
        record = read_json(path)
        for target in record.get("amends", []):
            out.setdefault(target, []).append(record)
    for items in out.values():
        items.sort(key=lambda r: (r.get("enforced") or r["date"] or "", r["date"] or "", r["id"]))
    return out


def current(notice, amending, today):
    """告示の現在の本文。→（ブロック, 改正ごとの状態 [{"id", "status", "method", "reason"}]）"""
    blocks = notice["blocks"]
    included = {h["id"] for h in notice.get("history", [])}
    states = []
    for a in amending:
        state = {"id": a["id"], "enforced": a.get("enforced")}
        states.append(state)
        # 手で足した告示の as_of は、その日までに施行された改正が本文に入っていることを示す。
        since = notice.get("as_of")
        if a["id"] in included or (a["date"] or "") < (notice["date"] or "") or since and (a.get("enforced") or a["date"] or "") <= since:
            state["status"] = "included"
            continue
        if (a.get("enforced") or a["date"] or "") > today:
            state["status"] = "future"
            continue
        patch = read_json(patch_path(a["id"], notice["id"]), {})
        state["method"] = patch.get("method")
        state["reason"] = patch.get("reason")
        # 前の改正の反映で本文が変わったら、前に出した結論は使えない。
        state["stale"] = patch.get("base") != digest(blocks)
        try:
            if not patch.get("ops") or patch.get("base") != digest(blocks):
                raise CannotApply("")
            blocks = apply_ops(blocks, patch["ops"])
            state["status"] = "applied"
        except CannotApply:
            state["status"] = "pending"
    return blocks, states

"""漢数字・元号・告示番号の扱い。"""
import re
import unicodedata

DIGITS = {c: i for i, c in enumerate("〇一二三四五六七八九")} | {"零": 0, "元": 1}
UNITS = {"十": 10, "百": 100, "千": 1000}
NUM = "[〇零一二三四五六七八九十百千0-9０-９]+"
ERAS = {"明治": 1867, "大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018}
ERA_KEYS = {"明治": "m", "大正": "t", "昭和": "s", "平成": "h", "令和": "r"}


def to_int(s):
    """漢数字（千三百五十、一三五〇）と算用数字（全角も）を整数にする。"""
    s = unicodedata.normalize("NFKC", s)
    if s.isdigit():
        return int(s)
    if not any(c in UNITS for c in s):
        return int("".join(c if c.isdigit() else str(DIGITS[c]) for c in s))
    total = n = 0
    for c in s:
        if c in UNITS:
            total += (n or 1) * UNITS[c]
            n = 0
        else:
            n = n * 10 + (int(c) if c.isdigit() else DIGITS[c])
    return total + n


def to_kanji(n):
    out = ""
    for unit, name in ((1000, "千"), (100, "百"), (10, "十")):
        d, n = divmod(n, unit)
        if d:
            out += ("" if d == 1 else "〇一二三四五六七八九"[d]) + name
    return out + ("〇一二三四五六七八九"[n] if n else "")


def era_of(date):
    """西暦の日付（YYYY-MM-DD）→（元号, 年）。"""
    y = int(date[:4])
    for era, start in (("令和", "2019-05-01"), ("平成", "1989-01-08"), ("昭和", "1926-12-25"), ("大正", "1912-07-30")):
        if date >= start:
            return era, y - ERAS[era]
    return "明治", y - ERAS["明治"]


def wareki(date):
    if not date:
        return ""
    era, y = era_of(date)
    _, m, d = date.split("-")
    return f"{era}{'元' if y == 1 else y}年{int(m)}月{int(d)}日"


def parse_date(text):
    """令和八年十一月十八日 / 令和８年11月18日 → 2026-11-18。"""
    m = re.search(rf"(明治|大正|昭和|平成|令和)({NUM}|元)年({NUM})月({NUM})日", text)
    if not m:
        return None
    return f"{ERAS[m[1]] + to_int(m[2]):04}-{to_int(m[3]):02}-{to_int(m[4]):02}"


# 告示番号。「平成十二年建設省告示第千三百四十七号」「厚生労働省・国土交通省告示第1号」
MINISTRY = r"(?:[一-龥]+省|環境庁|消防庁|国土庁|経済企画庁|総務庁|内閣府)(?:[・、](?:[一-龥]+省|[一-龥]+庁))*"
NOTICE_RE = re.compile(
    rf"(?:(?P<era>昭和|平成|令和)(?P<year>{NUM}|元)年(?:{NUM}月{NUM}日)?(?:付け?)?)?(?P<org>{MINISTRY})告示第?(?P<num>{NUM})号"
)
ORG_KEYS = {"建設省": "moc", "国土交通省": "mlit"}


def org_key(org):
    parts = [p for p in re.split("[・、]", org) if p]
    if len(parts) == 1:
        return ORG_KEYS.get(parts[0], parts[0])
    # 共管の告示は、代表の省ごとに番号が付くので省名の並びをそのまま鍵にする。
    return "joint" if "国土交通省" in parts else "-".join(parts)


def notice_key(era, year, org, num):
    """告示の識別子。例: 平成十二年建設省告示第千三百四十七号 → h12-moc-1347"""
    return f"{ERA_KEYS[era]}{to_int(str(year)):02}-{org_key(org)}-{to_int(str(num))}"


def key_from_match(m, default=None):
    """NOTICE_RE の一致 → 識別子。年が無ければ default の（元号, 年）を使う。"""
    era, year = (m["era"], m["year"]) if m["era"] else (default or (None, None))
    if not era:
        return None
    return notice_key(era, year, m["org"], m["num"])


def notice_num(key_era, year, org, num):
    return f"{key_era}{'元' if year == 1 else to_kanji(year)}年{org}告示第{to_kanji(num)}号"

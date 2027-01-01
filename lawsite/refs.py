"""本文の中の法令・告示への参照を見つける。

法令名は設定（config/laws.json）にある正式名と、その文書の中で定義された略称
（「建築基準法施行令（以下「令」という。）」）で解決する。どの法令か決められない参照は
誤ったリンクを作らないよう、そのまま文字にしておく。
"""
import re
from dataclasses import dataclass

from . import jp

N = jp.NUM
ARTICLE = re.compile(
    rf"第(?P<art>{N})条(?P<sub>(?:の{N})*)(?:第(?P<para>{N})項)?(?:第(?P<item>{N})号(?P<isub>(?:の{N})*))?"
)
MINISTER = re.compile(
    r"(?:国土交通大臣|建設大臣)(?:及び[一-龥]+大臣|が[一-龥]+大臣と[^、。]{0,10})?[がの](?:、[^。、]{1,40}、)?(?:別に)?(?:定め|指定|認め)(?:る|た)?"
    r"(?:[一-龥々ァ-ヶー]{1,12}|もの)?"
)
PAREN = r"（(?:[^（）]|（(?:[^（）]|（[^（）]*）)*）)*）"
# 前の参照と並んでいる（同じ法令の続きの条）とみなすつなぎ。
KANA = "[イロハニホヘトチリヌルヲワカヨ]"
LINKS = "(?:、|及び|又は|若しくは|並びに|から|まで|・|,|，)+"
# 号の後ろに続く細目や「ただし書」など。「イ（3）、（4）及び（6）」のような並びも含む。
DETAIL = rf"(?:各号|ただし書|本文|前段|後段|{KANA}|[（(][0-9０-９一-十ⅰ-ⅹivx]{{1,3}}[)）])"
SUFFIX = rf"(?:{DETAIL}(?:(?:{LINKS})?{DETAIL})*)?"
JOINT = re.compile(rf"^{SUFFIX}(?:{PAREN})?{LINKS}(?:{PAREN})?$")
# 条の参照に続く「及び第三項」「又は第二号」など、条を書かない並び。
CONT = re.compile(
    rf"{SUFFIX}(?:{PAREN})?{LINKS}(?P<ref>(?:第(?P<para>{N})項)?(?:第(?P<item>{N})号(?P<isub>(?:の{N})*))?)(?!{N}|[条項号])"
)
# 参照の前にあると、知らない法令の条とみなす語尾。
LAWISH = re.compile(r"(?:法|令|規則|条例|規程|規定|基準|告示|条約|憲法|準則|要綱)$")
# 「法」1 文字などの略称が、別の法令名の末尾（都市計画法 など）に当たらないための確認。
NAME_CHAR = re.compile(r"[一-龥々ァ-ヶー]")


@dataclass(frozen=True)
class Ref:
    """start:end の文字が指す先。law なら law_id と条項号、notice なら告示の識別子。"""

    start: int
    end: int
    kind: str
    target: str
    article: str = ""
    para: int = 0
    item: str = ""


def article_id(art, sub=""):
    """第二十条の七 → 20_7（e-Gov の Num と同じ書き方）"""
    return "_".join([str(jp.to_int(art))] + [str(jp.to_int(s)) for s in sub.split("の") if s])


class Names:
    """法令名 → 法令 ID。"""

    def __init__(self, groups):
        self.full = {}
        self.family = {}
        for group in groups:
            roles = {law["role"]: law["id"] for law in group["laws"] if law.get("role")}
            for law in group["laws"]:
                self.full[law["title"]] = law["id"]
                if law.get("role"):
                    self.family[law["id"]] = roles
        self.by_length = sorted(self.full, key=len, reverse=True)

    def defaults_for_law(self, law_id):
        """法令の本文での略称の初期値。法では「令」を定義しないので、自分より上位のものだけ。"""
        roles = self.family.get(law_id, {})
        own = next((r for r, i in roles.items() if i == law_id), None)
        upper = {"令": ["法"], "規則": ["法", "令"]}.get(own, [])
        return {r: roles[r] for r in upper if r in roles}

    def abbreviations(self, text):
        """本文で定義された略称を集める。知らない法令の略称は None（リンクしない）にする。"""
        found = {}
        for m in re.finditer(r"（(?:(?:昭和|平成|令和|大正|明治)[^（）「」]{2,24}号。)?以下(?:この[^「」（）]{1,20}において)?(?:単に)?「([^「」]{1,20})」という。", text):
            abbr = m[1]
            if not re.search(r"(?:法|令|規則|省令)$", abbr):
                continue
            before = text[: m.start()]
            known = next((t for t in self.by_length if before.endswith(t)), None)
            # 「旧法」のような同じ略称の付け替えがあっても、最初の定義を採る。
            found.setdefault(abbr, self.full[known] if known else None)
        return found


def _strip_paren(text):
    """末尾の（…）を 1 つ外す。"""
    if not text.endswith("）"):
        return text
    depth = 0
    for i in range(len(text) - 1, max(-1, len(text) - 400), -1):
        depth += {"）": 1, "（": -1}.get(text[i], 0)
        if depth == 0:
            return text[:i]
    return text


def find_refs(text, names, abbr, own_law=None, article=None, notice_year=None, known_notices=()):
    """text の中の参照を前から順に返す。

    own_law / article: 法令の本文のとき、その法令と、いまの条（「同条」は扱わない）。
    notice_year: 告示番号に年が無いときに使う（元号, 年）。
    """
    refs = []
    last = None  # 直前の条の参照（end, law_id）
    recent = None  # 「同法」「同令」が指すもの
    for m in ARTICLE.finditer(text):
        before = text[: m.start()]
        lead = 0  # 条のすぐ前にある法令名も、リンクに含める
        gap = before[last[0] :] if last else None
        bare = before
        if gap is not None and JOINT.match(gap):
            law = last[1]
        else:
            bare = _strip_paren(before)
            law, matched = None, False
            title = next((t for t in names.by_length if bare.endswith(t)), None)
            if title:
                law, matched, lead = names.full[title], True, len(title)
            else:
                for a in sorted(abbr, key=len, reverse=True):
                    if bare.endswith(a):
                        head = bare[: -len(a)][-1:]
                        # 「都市計画法」の末尾の「法」を略称と取り違えない。
                        if head and NAME_CHAR.match(head) and head not in "項条号及又並当若":
                            continue
                        law, matched, lead = abbr[a], True, len(a)
                        break
            if not matched:
                if re.search(r"(?:同法|同令|同規則|同省令)$", bare):
                    law = recent
                elif LAWISH.search(bare) or bare.endswith("附則") or re.search(r"(?:改正前の|旧)$", bare):
                    law = None
                else:
                    law = own_law
        last = (m.end(), law)
        if law:
            if law != own_law:
                recent = law
            refs.append(
                Ref(
                    m.start() - (lead if bare == before else 0),
                    m.end(),
                    "law",
                    law,
                    article_id(m["art"], m["sub"]),
                    jp.to_int(m["para"]) if m["para"] else 0,
                    article_id(m["item"], m["isub"]) if m["item"] else "",
                )
            )
            article, para = refs[-1].article, refs[-1].para
            pos = m.end()
            while (c := CONT.match(text, pos)) and c["ref"]:
                para = jp.to_int(c["para"]) if c["para"] else para
                item = article_id(c["item"], c["isub"]) if c["item"] else ""
                refs.append(Ref(c.start("ref"), c.end("ref"), "law", law, article, para, item))
                pos = c.end("ref")
            last = (pos, law)
    for m in jp.NOTICE_RE.finditer(text):
        key = jp.key_from_match(m, notice_year)
        if key and key in known_notices:
            refs.append(Ref(m.start(), m.end(), "notice", key))
    # 号令の「第…条」と告示番号は重ならないが、念のため前を優先して重なりを除く。
    out = []
    for r in sorted(refs, key=lambda r: (r.start, -r.end)):
        if not out or r.start >= out[-1].end:
            out.append(r)
    return out


BASIS_TAIL = re.compile(
    rf"^{SUFFIX}(?:{PAREN})?(?:まで)?(?:の規定(?:により|に基づき|に基づく|による|に従い)|に規定する(?:国土交通大臣|建設大臣)|の(?:国土交通大臣|建設大臣)|に基づき|に基づく|の規定に適合|に掲げる基準)"
)


def basis_of(title, blocks, names, known=()):
    """告示の根拠の条項（法令の側から見た「国土交通大臣が定める…」の置き場所）を集める。

    前文の「○○法施行令第○条第○項の規定に基づき」と、本文の
    「令第○条第○項に規定する国土交通大臣が定める…」を見る。
    """
    paragraphs = [b["x"] for b in blocks if b["t"] == "p"]
    # 前文が行の途中で切れていることがあるので、「次のように定める」までをつなぐ。
    for n, text in enumerate(paragraphs[:8]):
        if re.search(r"(?:次のように|次のとおり|告示する|定める。$|指定する。$)", text):
            paragraphs[: n + 1] = ["".join(paragraphs[: n + 1])]
            break
    full = "\n".join([title] + paragraphs)
    abbr = names.abbreviations(full)
    found = []
    for n, text in enumerate([title] + paragraphs):
        if re.match(r"附[　 ]*則", text):
            break
        refs = [r for r in find_refs(text, names, abbr) if r.kind == "law"]
        group = []
        for i, r in enumerate(refs):
            if group and not JOINT.match(text[group[-1].end : r.start]) and len(text[group[-1].end : r.start]) > 40:
                group = []
            group.append(r)
            tail = text[r.end : r.end + 60]
            direct = re.match(rf"^{SUFFIX}(?:{PAREN})?(?:まで)?(?:に規定する|の規定により|の規定による|の規定に基づ[きく]、?|の)?(?:国土交通大臣|建設大臣)が", tail)
            if (n <= 3 and BASIS_TAIL.match(tail)) or direct:
                found += group
                group = []
    out = []
    for r in found:
        item = {"law": r.target, "article": r.article, "para": r.para, "item": r.item}
        if item not in out:
            out.append(item)
    return out

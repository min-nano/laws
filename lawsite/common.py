"""各処理で共有する小物（パス・HTTP・JSON の読み書き）。"""
import hashlib
import itertools
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
LAWS = DATA / "laws"
NOTICES = DATA / "notices"
PATCHES = DATA / "patches"
LEADS = DATA / "leads.json"

USER_AGENT = "laws-site-updater/1.0 (+https://github.com/min-nano/laws)"


def fetch(url, *, retries=3, timeout=90):
    """GET して bytes を返す。404 はそのまま投げ、ほかの失敗は間を空けてやり直す。"""
    cache = os.environ.get("LAWS_CACHE")  # 開発のとき、同じ原本を何度も取りに行かないため
    if cache:
        file = Path(cache) / hashlib.sha1(url.encode()).hexdigest()
        if not file.exists():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(_fetch(url, retries, timeout))
        return file.read_bytes()
    return _fetch(url, retries, timeout)


def _fetch(url, retries, timeout):
    for attempt in itertools.count():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410) or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == retries - 1:
                raise
        time.sleep(2 ** (attempt + 1))


def read_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text("utf-8"))


def write_json(path, value):
    """中身が変わるときだけ書く。書いたら True。"""
    return write_text(path, json.dumps(value, ensure_ascii=False, indent=1) + "\n")


def write_text(path, text):
    path = Path(path)
    if path.exists() and path.read_text("utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, "utf-8")
    os.replace(tmp, path)
    return True


def official(record):
    """官報か、人が明示的に足したものか。告示の本文と番号は、これだけを正とする。"""
    return record["source"]["name"] in ("kanpo", "manual")


def law_entries():
    for group in read_json(CONFIG / "laws.json")["groups"]:
        for law in group["laws"]:
            yield group, law

# 建築基準法令集

建築基準法と関連する法令・告示・通達の最新版を閲覧する静的サイトです。公開先は https://laws.min-nano.support/ です。

- 法令の「国土交通大臣が定める…」から告示へ、告示の「建築基準法施行令第○条第○項」から法令へリンクします。
- サーバーはありません。GitHub Actions がデータを集めて HTML を作り、GitHub Pages で公開します。
- 本文は PDF などから自動で取り出しています。業務で使うときは、必ず原本で確かめてください。

## データの流れ

毎日 6:17（日本時間）ごろ、[`site.yml`](.github/workflows/site.yml) が次の順に動き、変更があれば `main` に記録して公開します。

| 段階 | 取得元 | 保存先 |
| --- | --- | --- |
| `lawsite.fetch_laws` | e-Gov 法令 API v2 | `data/laws/` |
| `lawsite.fetch_notices` | 国土交通省「告示・通達一覧」「建築基準法等に基づく告示の制定・改正について」 | 通達は `data/notices/`、官報で未確認の告示は件名とリンクだけを `data/leads.json` |
| `lawsite.kanpo` | 手で保存した官報の PDF（登録したときだけ） | `data/notices/` |
| `lawsite.consolidate` | 改正告示の新旧対照表 | `data/patches/` |
| `lawsite.build` | 上の 3 つ | `_site/` |

### 告示の出典

告示の本文と番号は、官報（[`docs/kanpo.md`](docs/kanpo.md)）と手で足したもの（[`docs/manual.md`](docs/manual.md)）だけを正とします。国土交通省のページは、番号などが官報と違うことがあるため、新しい制定・改正を知る手がかりにだけ使い、「官報で未確認」と示します。通達は官報に載らないので、国土交通省の掲載文を出典とします。

この方針の前に国土交通省のサイトから取り込んだ告示は、「官報と未照合」と示して残しています。官報を登録すると置き換わります。載せないことにするなら、`config/notices.json` の `show_unverified` を `false` にします（法令から告示へのリンクも、ほとんど無くなります）。

### 改正の反映

改正告示は、新旧対照表の「改正前」が手元の本文と一致したときだけ、機械的に反映します。官報から取り出した改正のうち、反映できなかったものだけを Claude に頼み、答えの文字が原本にあることを確かめてから使います。1 つの改正を頼むのは 1 回だけです。どちらでも反映できない告示には「この本文は最新ではありません」と表示し、改正告示へリンクします。

### 官報を自動で読まない理由

官報発行サイトは、[ご利用に当たって](https://www.kanpo.go.jp/guidance.html)の「禁止事項」で「検索ロボットやクローラによるデータ収集等の官報発行サイトに負荷をかける行為」を挙げ、`robots.txt` でも各号のページ（`/20…`）への自動アクセスを断っています（2027年1月2日に確認）。そのため、官報は人が見て、PDF を登録します。

## 手で直すとき

- 対象の法令を変える: [`config/laws.json`](config/laws.json)
- 一覧に無い告示を足す、本文を最新のものに差し替える: [`docs/manual.md`](docs/manual.md)
- 官報の PDF から告示を足す: [`docs/kanpo.md`](docs/kanpo.md)
- 公開の設定と Claude の認証: [`docs/setup.md`](docs/setup.md)

## 手元で動かす

Python 3.13 を使います。

```sh
pip install -r requirements-dev.txt
python -m pytest
python -m lawsite.build && python -m pagefind --site _site
python -m http.server -d _site
```

## ライセンス

プログラム・設定・文書は [Apache License 2.0](LICENSE) です。`data/` と `manual/` にある法令・告示・通達の本文は、著作権法第13条により著作権の目的とならず、このライセンスの対象ではありません。出典は [NOTICE](NOTICE) にあります。

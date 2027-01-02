# 公開の設定

## GitHub Pages と独自ドメイン

1. Settings → General → Default branch を `main` にします。毎日の更新は、既定のブランチにあるワークフローだけが動きます。
2. Settings → Pages → Build and deployment の Source を **GitHub Actions** にします。
3. `min-nano.support` の DNS に、次のレコードを足します。

   | 種類 | 名前 | 値 |
   | --- | --- | --- |
   | CNAME | `laws` | `min-nano.github.io` |

4. Settings → Pages → Custom domain に `laws.min-nano.support` を入れます。証明書ができたら Enforce HTTPS を有効にします。
5. この変更を `main` に入れた後、Actions → Update and deploy → Run workflow で、最初の更新と公開を行います。

更新のワークフローは `main` に直接 push します。`main` を保護するときは、GitHub Actions からの push を通してください。

## PR のプレビュー（Cloudflare Pages）

PR ごとに、マージ後の画面を確かめられる URL を作ります。公開は GitHub Pages のままで、Cloudflare に独自ドメインは付けません。Cloudflare のダッシュボードだけで設定でき、GitHub に登録するトークンは要りません。

1. [Workers & Pages](https://dash.cloudflare.com/?to=/:account/workers-and-pages) を開き、**Create application** を押します。画面のいちばん下にある Pages へのリンク（**Get started** または **Continue to Pages**）から、**Import an existing Git repository** を選びます。上に出る Workers の画面では作りません。
2. GitHub を選び、Cloudflare の GitHub App を `min-nano` に入れます。**Only select repositories** で `laws` だけを選びます（組織の所有者の権限が要ります）。
3. `laws` を選んで **Begin setup** を押し、次のとおり入力して **Save and Deploy** を押します。

   | 欄 | 値 |
   | --- | --- |
   | Project name | `laws-preview` |
   | Production branch | `main` |
   | Framework preset | None |
   | Build command | `python -m lawsite.build && python -m pagefind --site _site` |
   | Build output directory | `_site` |
   | Root directory、Environment variables | 空のまま |

   `requirements.txt` は自動で入ります。Python は既定の 3.13 で動きます。最初のデプロイは `main` が対象なので、`main` にサイトのプログラムが入る前は失敗します。そのまま進めて構いません。
4. プロジェクトの Settings → Build → **Branch control** で、**Enable automatic production branch deployments** を外して保存します。Preview branch は既定の **All non-Production branches** のままにします。

この後は、ブランチに push するたびにプレビューができ、PR に URL が付きます（フォークからの PR には付きません）。URL を知っていれば誰でも見られますが、検索結果には出ないようにしてあります。

無料枠は、ビルドが月 500 回、ファイルが 20,000 個（1 つ 25 MiB）までです（2027年1月に確認）。サイトは約 1,300 ファイルです。

## Claude の認証（無くても動きます）

官報から取り出した改正のうち、機械的に反映できないものだけに使います。設定しなければ、その改正が「未反映」と表示されるだけです。方式は [min-nano/portal の自動レビュー](https://github.com/min-nano/portal/blob/main/docs/pr-review.md)と同じで、WIF を使い、API のクレジットが足りないときだけ OAuth トークンに切り替えます。

1. Claude Console の Workload identity で、portal と同じ issuer とサービスアカウントを使い、このリポジトリ用の federation rule を足します。portal の rule は portal の `pull_request` だけを通すので、共用できません。このリポジトリでは `main` で動くため、subject は `…:ref:refs/heads/main` で終わります。

   `min-nano` が不変の subject を使っていれば `repo:min-nano@299874061/laws@1521025492:ref:refs/heads/main` になる見込みです。実際の値は、認証に失敗したときに Console の記録で確かめてください。
2. Settings → Secrets and variables → Actions に登録します。

   | 種類 | 名前 | 値 |
   | --- | --- | --- |
   | Variable | `ANTHROPIC_FEDERATION_RULE_ID` | 1 の rule の ID |
   | Variable | `ANTHROPIC_ORGANIZATION_ID` | portal と同じ |
   | Variable | `ANTHROPIC_SERVICE_ACCOUNT_ID` | portal と同じ |
   | Variable | `ANTHROPIC_WORKSPACE_ID` | 使うときだけ |
   | Secret | `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token` の値（予備。任意） |

   `ANTHROPIC_API_KEY` は置かないでください。WIF より優先されます。

1 日に頼む件数の上限は 5 件です。Variable の `LLM_MAX` で変えられ、`0` にすると使いません。Run workflow の入力欄でも変えられます。

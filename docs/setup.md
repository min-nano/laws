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

## PR のプレビュー（Cloudflare Workers）

PR ごとに、マージ後の画面を確かめられる URL を作ります。公開は GitHub Pages のままです。Cloudflare のダッシュボードで GitHub のリポジトリをつなぐだけで、GitHub に登録するトークンは要りません。Worker の設定は [`wrangler.jsonc`](../wrangler.jsonc) にあります。

1. [Workers & Pages](https://dash.cloudflare.com/?to=/:account/workers-and-pages) → **Create application** → **GitHub** を選びます。
2. 求められたら GitHub で認証し、Cloudflare の GitHub App を `min-nano` に入れます（組織の所有者の権限が要ります）。**Only select repositories** で `laws` だけを選びます。
3. 一覧から `laws` を選び、次のとおり入力して **Save and Deploy** を押します。

   | 設定 | 値 |
   | --- | --- |
   | 名前 | `laws`（`wrangler.jsonc` の `name` と同じにする） |
   | Build command | `pip install -r requirements.txt && python -m lawsite.build && python -m pagefind --site _site` |
   | Deploy command | `npx wrangler deploy`（既定のまま） |
   | Preview command | `npx wrangler preview`（既定のまま） |
   | そのほか | 既定のまま |

4. 作った Worker の Settings → Build → **Branch control** で、本番のブランチが `main`、**Enable Preview Builds** が有効になっていることを確かめます。

`main` にサイトのプログラムが入る前は、最初のビルドが失敗します。入った後は `main` でもビルドが動きますが、`workers_dev` を `false` にしてあるので、公開の URL はできません。Cloudflare が設定を足す PR を作ったときは、マージせずに閉じてください。

つないだ後に push したブランチだけがビルドされます。前からある PR は、次に push したときにプレビューができます。

この後は、`main` 以外のブランチに push するたびにプレビューができ、PR に URL がコメントされます。URL を知っていれば誰でも見られますが、検索結果に出さない指定（`X-Robots-Tag: noindex`）を Cloudflare が付けます。URL には Cloudflare のアカウントのサブドメインが入り、公開の PR に出ます。Workers & Pages の一覧画面で変えられますが、アカウント内のすべての Worker の URL が変わります。コメントに **No Preview URL** と出たら、Worker の **Domains** タブの **Worker URL** で **Preview** を有効にします。

無料枠は、ビルドが月 3,000 分、ファイルが 20,000 個（1 つ 25 MiB）、プレビューが 100 個（超えると古いものから消える）までです（2027年1月に確認）。サイトは約 1,300 ファイルで、手元でのビルドは 1 分もかかりません。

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

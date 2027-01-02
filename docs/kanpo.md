# 官報の PDF から告示を足す

告示は、官報の PDF を iPhone から登録して足します。登録を待っている告示は、サイトの「改正情報」の上に出ます。令和7年4月1日以降の官報は[官報発行サイト](https://www.kanpo.go.jp/)で読めます。

1. Safari で官報の PDF のページ（または目次から開いた告示のページ）を開き、共有ボタンから「官報PDF」を選びます。
2. [`kanpo.yml`](../.github/workflows/kanpo.yml) が、PDF から建築に関係する国土交通省の告示だけを取り出し、PR を作ります。結果は Issue に書き、Issue を閉じます。
3. PR の内容（題名・施行日・段落の切れ目・表）を原本と見比べ、マージします。

官報を開いて選ぶのは人が行います。まとめて取得する処理や、時刻を決めた自動実行は加えないでください（[理由](../README.md#官報を自動で読まない理由)）。

国土交通省のサイトから取り込んであった同じ告示は、番号が違っていても、官報の内容に置き換えます。手で足した告示と、後の改正を溶け込ませた本文は置き換えず、Issue で知らせます。

## PDF の扱い

官報には、破産や帰化など個人の氏名・住所が載る記事があります。PDF は、書き込み権限のある人だけに見える下書きのリリース `kanpo-inbox` に一時的に置き、処理が終わると消します。Issue・記録・コミットに出るのは、取り出した告示だけです。**このリリースは公開しないでください。** 処理に失敗したときは PDF が残ります。Issue を開き直すとやり直し、不要ならリリースの画面から消せます。

## 最初の設定

### GitHub

1. Actions → Kanpo → Run workflow を 1 回動かします。結果の画面に出る URL（`https://uploads.github.com/…/assets?name=`）を控えます。
2. Settings → Actions → General → Workflow permissions の「Allow GitHub Actions to create and approve pull requests」を有効にします。有効にしなければ、PR を作るためのリンクが Issue に出ます。
3. [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) を作ります。
   - Resource owner: `min-nano`
   - Repository access: Only select repositories → `laws`
   - Permissions: **Contents** と **Issues** を Read and write

このトークンは `laws` の中身を書き換えられます。ショートカットを人に渡したり、リンクで共有したりしないでください。漏れたときは、同じ画面から無効にします。

### ショートカット「官報PDF」

いまの「テキストを置き換え」と「URLの内容を取得」はそのまま残し、その後に次を足します。最後の「ファイルを保存」は、要らなければ消します。

1. **テキスト**: 控えたトークンを貼り付けます。
2. **テキストを置き換え**: 対象は「ショートカットの入力」、「正規表現」をオン
   - 検索 `.*/([^/]+)f\.html.*`
   - 置き換え `$1.pdf`
3. **URLの内容を取得**（PDF を送る）
   - URL: 控えた URL の直後に、2 の「アップデートされたテキスト」を入れます。
   - 方法: POST
   - ヘッダ: `Authorization` に `Bearer `（後ろに空白 1 つ）と 1 の「テキスト」、`Content-Type` に `application/pdf`
   - 本文を要求: ファイル。中身は、最初の「URLの内容を取得」の結果（PDF）
4. **URLの内容を取得**（Issue を作る）
   - URL: `https://api.github.com/repos/min-nano/laws/issues`
   - 方法: POST
   - ヘッダ: 3 と同じ `Authorization`
   - 本文を要求: JSON。「テキスト」の項目を 1 つ足し、キーは `title`、値は `官報PDF `（後ろに空白 1 つ）と 2 の「アップデートされたテキスト」

変数は、同じ名前のものが並ぶので、どのアクションの結果かを確かめて選んでください。

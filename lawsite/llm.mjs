// 標準入力の {prompt, schema} を Claude に渡し、答えの JSON を標準出力に書く（llm.py から使う）。
//
// 認証は min-nano/portal の自動レビュー（.github/scripts/claude-review.mjs）と同じ:
//   - WIF。GitHub の OIDC トークンを ANTHROPIC_IDENTITY_TOKEN として Agent SDK に渡す。
//     OIDC トークンは約 5 分で切れるので、1 回の問い合わせごとに取り直す。
//   - API のクレジットが足りず billing_error になったときだけ、CLAUDE_FALLBACK_OAUTH_TOKEN
//     （Secret の CLAUDE_CODE_OAUTH_TOKEN）でやり直す。
// ツールは 1 つも許さない（渡した文字だけを読ませる）。
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

// SDK はリポジトリの外に入れる（ワークフローが AGENT_SDK_DIR で場所を渡す）。
const require = createRequire(`${process.env.AGENT_SDK_DIR ?? process.cwd()}/package.json`);
const { query } = await import(pathToFileURL(require.resolve('@anthropic-ai/claude-agent-sdk')));

// 別名で指定し、版を固定しない（SDK を上げると新しい Sonnet に移る）。
const MODEL = 'sonnet';
const { prompt, schema } = JSON.parse(readFileSync(0, 'utf8'));

async function identityToken() {
  const url = `${process.env.ACTIONS_ID_TOKEN_REQUEST_URL}&audience=${encodeURIComponent('https://api.anthropic.com')}`;
  const res = await fetch(url, { headers: { Authorization: `Bearer ${process.env.ACTIONS_ID_TOKEN_REQUEST_TOKEN}` } });
  if (!res.ok) throw new Error(`OIDC トークンを取得できませんでした（HTTP ${res.status}）`);
  return (await res.json()).value;
}

const WIF = ['ANTHROPIC_FEDERATION_RULE_ID', 'ANTHROPIC_ORGANIZATION_ID', 'ANTHROPIC_SERVICE_ACCOUNT_ID', 'ANTHROPIC_WORKSPACE_ID'];
const base = { ...process.env };
const fallback = base.CLAUDE_FALLBACK_OAUTH_TOKEN;
for (const name of ['ACTIONS_ID_TOKEN_REQUEST_URL', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'CLAUDE_FALLBACK_OAUTH_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN', 'ANTHROPIC_API_KEY']) delete base[name];
// 空の変数（未設定の Variables）は渡さない。
for (const name of WIF) if (!base[name]) delete base[name];

async function run(env) {
  let outOfCredit = false;
  let answer;
  try {
    for await (const message of query({
      prompt,
      options: {
        model: MODEL,
        env,
        tools: [],
        allowedTools: [],
        permissionMode: 'dontAsk',
        settingSources: [],
        systemPrompt: 'あなたは日本の法令・告示の改正を、本文に正確に溶け込ませる担当者です。',
        outputFormat: { type: 'json_schema', schema },
        maxTurns: 4,
      },
    })) {
      if (message.type === 'assistant' && message.error) {
        console.error(`Claude のエラー: ${message.error}`);
        if (message.error === 'billing_error') outOfCredit = true;
      }
      if (message.type === 'result') {
        console.error(`結果: ${message.subtype}（推定 ${message.total_cost_usd?.toFixed(3)} USD）`);
        if (!message.is_error) answer = message.structured_output;
      }
    }
  } catch (error) {
    console.error(`Claude を動かせませんでした: ${error.message}`);
  }
  return { answer, outOfCredit };
}

let result = {};
const useWif = base.ANTHROPIC_FEDERATION_RULE_ID && process.env.ACTIONS_ID_TOKEN_REQUEST_URL;
if (useWif) result = await run({ ...base, ANTHROPIC_IDENTITY_TOKEN: await identityToken() });
if (!result.answer && fallback && (!useWif || result.outOfCredit)) {
  console.error(useWif ? 'API のクレジットが足りないので、OAuth トークンでやり直します。' : 'WIF が未設定なので、OAuth トークンを使います。');
  const env = { ...base, CLAUDE_CODE_OAUTH_TOKEN: fallback };
  for (const name of WIF) delete env[name];
  result = await run(env);
}
if (!result.answer) process.exit(1);
process.stdout.write(JSON.stringify(result.answer));

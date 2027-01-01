// 検索欄の候補・一覧の絞り込み・目次の現在位置・全文検索（Pagefind）。
const root = document.body.dataset.root;
const norm = (s) => s.normalize('NFKC').toLowerCase().replace(/[\s、。・「」（）()]/g, '');

// --- 漢数字 ---
const KD = '〇一二三四五六七八九';
const kanji = (n) => {
  let out = '';
  for (const [u, c] of [[1000, '千'], [100, '百'], [10, '十']]) {
    const d = Math.floor(n / u);
    if (d) out += (d > 1 ? KD[d] : '') + c;
    n %= u;
  }
  return out + (n ? KD[n] : '');
};

// --- 検索欄 ---
let index;
const loadIndex = () => (index ??= fetch(`${root}assets/index.json`).then((r) => r.json()));
// 略した呼び方（法令の題名は e-Gov の略称でも引ける）。
const SHORT = {
  法: '建築基準法', 令: '建築基準法施行令', 規則: '建築基準法施行規則', 基準法: '建築基準法', 施行令: '建築基準法施行令',
  施行規則: '建築基準法施行規則', 士法: '建築士法', 都計法: '都市計画法', 品確法: '住宅の品質確保の促進等に関する法律',
  バリアフリー法: '高齢者、障害者等の移動等の円滑化の促進に関する法律', 省エネ法: '建築物のエネルギー消費性能の向上等に関する法律',
  耐震改修法: '建築物の耐震改修の促進に関する法律',
};
const ERA = { s: '昭和', h: '平成', r: '令和', 昭: '昭和', 平: '平成', 令: '令和', 昭和: '昭和', 平成: '平成', 令和: '令和' };

function candidates({ laws, notices }, raw) {
  const q = raw.normalize('NFKC').replace(/\s+/g, '').toLowerCase();
  const out = [];
  // 「令112条」「建築基準法施行令第百十二条」
  let m = q.match(/^(.*?)第?([0-9]+)(?:条)?((?:の[0-9]+|-[0-9]+)*)(?:条)?(?:第?([0-9]+)項)?$/);
  if (m && m[1]) {
    const title = SHORT[m[1]];
    for (const [t, abbr, id, arts] of laws) {
      if (t !== title && t !== m[1] && !abbr.split(',').includes(m[1])) continue;
      const art = m[2] + m[3].replace(/[の-]/g, '_');
      if (!arts.includes(art)) continue;
      const label = `第${kanji(+m[2])}条` + (m[3].match(/[0-9]+/g) ?? []).map((n) => `の${kanji(+n)}`).join('');
      out.push([`law/${id}/#a${art}${m[4] ? `-p${m[4]}` : ''}`, `${t} ${label}${m[4] ? `第${kanji(+m[4])}項` : ''}`, '条文']);
    }
  }
  // 「平12告示1399」「h12-1399」「告示1399号」
  m = q.match(/^(昭和|平成|令和|昭|平|令|s|h|r)?([0-9]+)?年?(?:[^0-9]*?)(?:告示?|建告|国交告|-)第?([0-9]+)号?$/);
  if (m) {
    const num = `告示第${kanji(+m[3])}号`;
    const year = m[1] && m[2] ? `${ERA[m[1]]}${+m[2] === 1 ? '元' : kanji(+m[2])}年` : '';
    for (const [t, no, id] of notices) if (no.endsWith(num) && no.startsWith(year)) out.push([`notice/${id}/`, t, no]);
  }
  const words = raw.split(/\s+/).map(norm).filter(Boolean);
  const hit = (s) => words.every((w) => norm(s).includes(w));
  for (const [t, abbr, id] of laws) if (hit(`${t} ${abbr}`) || SHORT[q] === t) out.push([`law/${id}/`, t, '法令']);
  for (const gone of [0, 1]) for (const [t, no, id, g] of notices) if (g === gone && hit(`${t} ${no}`)) out.push([`notice/${id}/`, t, no]);
  const seen = new Set();
  return out.filter(([u]) => !seen.has(u) && seen.add(u)).slice(0, 12);
}

const form = document.querySelector('.find');
const input = form.querySelector('input');
const box = form.querySelector('.hits');
let active = -1;
input.addEventListener('focus', loadIndex, { once: true });
input.addEventListener('input', async () => {
  const value = input.value.trim();
  if (!value) return void (box.hidden = true);
  const data = await loadIndex();
  if (input.value.trim() !== value) return;
  active = -1;
  box.replaceChildren(
    ...candidates(data, value).map(([url, title, sub]) => link(url, title, sub)),
    link(`search/?q=${encodeURIComponent(value)}`, `「${value}」を本文から検索`, '')
  );
  box.hidden = false;
});
function link(url, title, sub) {
  const a = document.createElement('a');
  a.href = root + url;
  a.textContent = title;
  if (sub) a.append(Object.assign(document.createElement('small'), { textContent: sub }));
  return a;
}
input.addEventListener('keydown', (e) => {
  const items = [...box.children];
  if (e.key === 'Escape') box.hidden = true;
  if (box.hidden || e.isComposing) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
    items.forEach((a, i) => a.classList.toggle('on', i === active));
    items[active].scrollIntoView({ block: 'nearest' });
  } else if (e.key === 'Enter' && active >= 0) {
    e.preventDefault();
    items[active].click();
  }
});
document.addEventListener('click', (e) => form.contains(e.target) && e.target.tagName !== 'A' ? 0 : (box.hidden = true));

// --- 告示・通達の一覧 ---
const filter = document.getElementById('nf');
if (filter) {
  const items = [...document.querySelectorAll('.nlist li')].map((li) => [li, norm(li.textContent)]);
  const checks = [...document.querySelectorAll('.filter [type=checkbox]')];
  const update = () => {
    const on = Object.fromEntries(checks.map((c) => [c.value, c.checked]));
    const words = filter.value.split(/\s+/).map(norm).filter(Boolean);
    let n = 0;
    for (const [li, text] of items) {
      const show = on[li.dataset.k] && (on.amend || li.dataset.a === '0') && (on.gone || li.dataset.x === '0') && words.every((w) => text.includes(w));
      li.hidden = !show;
      n += show;
    }
    document.querySelector('.filter output').textContent = `${n}件`;
  };
  filter.addEventListener('input', update);
  checks.forEach((c) => c.addEventListener('change', update));
  update();
}

// --- 目次 ---
const side = document.querySelector('.side');
if (side) {
  if (matchMedia('(max-width:900px)').matches) {
    const box = side.querySelector('details');
    box.open = false;
    side.addEventListener('click', (e) => e.target.tagName === 'A' && (box.open = false));
  }
  const links = new Map([...side.querySelectorAll('a')].map((a) => [decodeURIComponent(a.hash.slice(1)), a]));
  let on;
  const seen = new IntersectionObserver(
    (entries) => {
      const top = entries.filter((e) => e.isIntersecting).at(0);
      if (!top) return;
      on?.classList.remove('on');
      on = links.get(top.target.id);
      on.classList.add('on');
      const r = on.getBoundingClientRect(), s = side.getBoundingClientRect();
      if (r.top < s.top + 40 || r.bottom > s.bottom - 40) side.scrollTop += r.top - s.top - s.height / 2;
    },
    { rootMargin: '-64px 0px -75% 0px' }
  );
  for (const id of links.keys()) {
    const el = document.getElementById(id);
    if (el) seen.observe(el);
  }
}
// 閉じている附則・関連告示の中へ飛んだときは開く。
const reveal = () => {
  const el = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
  for (let d = el && el.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
  if (el) el.scrollIntoView();
};
addEventListener('hashchange', reveal);
if (location.hash) reveal();

// --- 全文検索 ---
const results = document.getElementById('results');
if (results) {
  const q = new URLSearchParams(location.search).get('q')?.trim() ?? '';
  input.value = q;
  if (!q) results.textContent = '上の検索欄に、調べたい言葉を入れてください。';
  else search(q);
}
async function search(q) {
  results.textContent = '検索しています…';
  let found;
  try {
    const pagefind = await import(new URL(`${root}pagefind/pagefind.js`, location.href));
    found = (await pagefind.search(q)).results;
  } catch {
    results.textContent = '検索の準備ができていません。時間をおいて、もう一度試してください。';
    return;
  }
  const count = Object.assign(document.createElement('p'), { textContent: found.length ? `「${q}」 ${found.length}件` : `「${q}」に当てはまるものはありませんでした。` });
  const more = Object.assign(document.createElement('button'), { textContent: 'さらに表示' });
  results.replaceChildren(count, more);
  let shown = 0;
  const show = async () => {
    const batch = await Promise.all(found.slice(shown, (shown += 15)).map((r) => r.data()));
    for (const d of batch) {
      const div = Object.assign(document.createElement('div'), { className: 'res' });
      const a = Object.assign(document.createElement('a'), { href: d.url, textContent: d.meta.title });
      if (d.meta.kind !== '法令') a.className = 'n';
      div.append(a, Object.assign(document.createElement('em'), { textContent: d.meta.kind }));
      const subs = d.sub_results.filter((s) => s.url !== d.url).slice(0, 3);
      for (const s of subs.length ? subs : [{ excerpt: d.excerpt }]) {
        const p = document.createElement('p');
        if (s.url) p.append(Object.assign(document.createElement('a'), { href: s.url, textContent: s.title }), ' ');
        // 抜粋は Pagefind がサイトの本文から作り、エスケープ済みの文字と <mark> だけを含む。
        p.insertAdjacentHTML('beforeend', s.excerpt);
        div.append(p);
      }
      more.before(div);
    }
    more.hidden = shown >= found.length;
  };
  more.addEventListener('click', show);
  await show();
}

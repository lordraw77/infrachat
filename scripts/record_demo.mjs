// Records the README demo against a RUNNING InfraChat: JPEG frames + timings, later assembled by make_gif.py.
//
//   PROVIDER=nvidia MODEL=<model> NODE_PATH=$(npm root -g) node scripts/record_demo.mjs   # frames -> $FRAMES
//   python3 scripts/make_gif.py $FRAMES docs/assets/demo.gif
//
// Signs in as DEMO_USER/DEMO_PASS, or self-registers a throw-away demo-xxxx account (delete it from the Users page
// afterwards; registrations are rate-limited per address). Provider and model are process-wide: run this when nobody
// else is using the instance; both are restored at the end. The audit trail is filtered on the demo chat, so the
// provider switch does not show up.
// Anything that may reveal your infrastructure or LLM account (hosts, IPs, tool arguments/results, config values,
// provider, model, endpoint) is blurred with CSS. See docs/demo-recording.md.
import { createRequire } from 'node:module';
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
const require = createRequire(import.meta.url);
const { chromium, request } = require('playwright');

const BASE = process.env.BASE ?? 'http://127.0.0.1:8765';
const OUT = process.env.FRAMES ?? '/tmp/infrachat-demo';
const PROMPT = process.env.PROMPT ?? 'Show me the VMs using the most RAM on Proxmox and check disk space on docker';
const PROVIDER = process.env.PROVIDER ?? '';
const MODEL = process.env.MODEL ?? '';
const W = 1280, H = 720;
rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });

const BLUR = `
  aside .badge, aside section:has(select), aside .meta.mono,
  .step .res, .msg.bot td, .msg.bot code, .ipmask,
  .cfgwrap input, .cfgwrap textarea, .cfgwrap select, .cfgwrap .mono,
  .audit .evbody, .audit .ev .tgt { filter: blur(6px); }
  .step .res { filter: blur(7px); }
`;
const initScript = `
  try { localStorage.setItem('infrachat_theme', 'dark'); } catch {}
  document.addEventListener('DOMContentLoaded', () => {
    const s = document.createElement('style'); s.textContent = ${JSON.stringify(BLUR)}; document.head.appendChild(s);
    // wrap IPv4 addresses found in answers in a blurred span
    const IP = /\\b\\d{1,3}(?:\\.\\d{1,3}){3}\\b/g;
    const mask = (root) => {
      const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      const hits = [];
      for (let n; (n = w.nextNode());) if (IP.test(n.data) && !n.parentElement.closest('.ipmask')) hits.push(n);
      for (const n of hits) {
        IP.lastIndex = 0;
        const span = document.createElement('span');
        span.innerHTML = n.data.replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c])).replace(IP, '<span class="ipmask">$&</span>');
        n.replaceWith(...span.childNodes);
      }
      IP.lastIndex = 0;
    };
    new MutationObserver(() => document.querySelectorAll('.msg.bot').forEach(mask))
      .observe(document.body, { childList: true, subtree: true, characterData: true });
  });`;

const sleep = (ms) => new Promise(r => setTimeout(r, ms));
async function register(prefix, display) {
  const name = prefix + randomBytes(2).toString('hex'), password = randomBytes(12).toString('base64url');
  const ctx = await request.newContext({ baseURL: BASE });
  const r = await ctx.post('/api/auth/register', { data: { username: name, password, display_name: display, email: `${name}@example.invalid` } });
  if (r.status() !== 200) throw new Error(`register ${name}: ${r.status()} ${await r.text()}`);
  return { name, ctx };
}
async function signIn(name, password) {
  const ctx = await request.newContext({ baseURL: BASE });
  const r = await ctx.post('/api/auth/login', { data: { username: name, password } });
  if (r.status() !== 200) throw new Error(`login ${name}: ${r.status()} ${await r.text()}`);
  return { name, ctx };
}
// a turn in progress holds a lock: retry on 409
async function post(ctx, path, data, tries = 60) {
  for (let i = 0; ; i++) {
    const r = await ctx.post(path, { data });
    if (r.status() !== 409 || i >= tries) return { status: r.status(), body: await r.json().catch(() => ({})) };
    await sleep(5000);
  }
}
const status = async (ctx) => { const s = await (await ctx.get('/api/status')).json(); return { provider: s.provider, model: s.model }; };

// ── 1. accounts and provider (not recorded) ──────────────────────────────────
const demo = process.env.DEMO_USER ? await signIn(process.env.DEMO_USER, process.env.DEMO_PASS ?? '')
                                   : await register('demo-', 'Demo User');
const ops = demo;
console.log('account', demo.name);
const before = await status(ops.ctx);
async function restore() {
  if (!PROVIDER) return;
  const now = await status(ops.ctx);
  if (now.provider !== before.provider) await post(ops.ctx, '/api/provider', { provider: before.provider }, 240);
  if ((await status(ops.ctx)).model !== before.model) await post(ops.ctx, '/api/model', { model: before.model }, 240);
  console.log('restored ->', JSON.stringify(await status(ops.ctx)));
}
async function cleanup() {
  if (!process.env.DEMO_USER) console.log('delete', demo.name, 'from the Users page');
}

let frames = [], t0 = Date.now(), browser;
try {
  if (PROVIDER) {
    const r = await post(ops.ctx, '/api/provider', { provider: PROVIDER });
    if (r.status !== 200) throw new Error('cannot switch provider: ' + JSON.stringify(r));
    if (MODEL) {
      const m = await post(ops.ctx, '/api/model', { model: MODEL });
      if (m.status !== 200) throw new Error('cannot switch model: ' + JSON.stringify(m));
    }
    const s = await status(ops.ctx);
    if (s.provider !== PROVIDER || (MODEL && s.model !== MODEL)) throw new Error('provider/model not applied: ' + JSON.stringify(s));
    console.log('using', JSON.stringify(s));
  }

  // ── 2. recorded session ────────────────────────────────────────────────────
  browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, colorScheme: 'dark', storageState: await demo.ctx.storageState() });
  await ctx.addInitScript(initScript);
  const page = await ctx.newPage();
  await page.goto(BASE);
  await page.waitForSelector('aside .badge');
  await page.waitForSelector('textarea');

  t0 = Date.now();
  let running = true, n = 0;
  const recorder = (async () => {
    while (running) {
      const t = Date.now() - t0;
      const file = `f${String(n++).padStart(5, '0')}.jpg`;
      try { await page.screenshot({ path: `${OUT}/${file}`, type: 'jpeg', quality: 82 }); frames.push({ file, t }); } catch { /* navigating */ }
    }
  })();
  const hold = (ms) => page.waitForTimeout(ms);
  try {
    await hold(500);
    await page.click('textarea');
    await page.keyboard.type(PROMPT, { delay: 22 });
    await hold(300);
    await page.keyboard.press('Enter');
    // wait until the answer has been streamed and the input is enabled again
    await page.waitForSelector('.msg.bot', { timeout: 240000 });
    await page.waitForFunction(() => !document.querySelector('.msg.bot.live') && !document.querySelector('button.stop'), null, { timeout: 240000 });
    await hold(2000);

    await page.click('button.navbtn:has-text("Audit trail")');
    await page.waitForSelector('.audit .ev');
    await hold(600);
    await page.click('.audit .ev:has(.act:text("route")) .evhead');
    await hold(900);
    await page.click('.audit .ev.open button.mini:has-text("show only this chat")');
    await hold(600);
    await page.click('.audit .ev:has(.act:text("route")) .evhead').catch(() => {});
    await hold(2600);

    await page.click('button.navbtn:has-text("Configuration")');
    await page.waitForSelector('.cfg');
    await hold(900);
    await page.click('.tab:has-text("MCP servers")').catch(() => {});
    await hold(2200);
  } finally {
    running = false;
    await recorder;
  }
} finally {
  await restore();
  await cleanup();
  await browser?.close();
}
writeFileSync(`${OUT}/frames.json`, JSON.stringify({ user: demo.name, frames, total: Date.now() - t0 }));
console.log(`frames: ${frames.length}, ${(Date.now() - t0) / 1000}s -> ${OUT}`);

// Takes the screenshots used by the documentation, against the fake-data demo server.
//
//   python3 scripts/demo_server.py --port 8799 &
//   NODE_PATH=$(npm root -g) node scripts/screenshots.mjs
//
// Needs Playwright with Chromium (`npm i -g playwright && npx playwright install chromium`).
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
const require = createRequire(import.meta.url);
const { chromium } = require('playwright');

const BASE = process.env.BASE ?? 'http://127.0.0.1:8799';
const OUT = process.env.OUT ?? 'docs/assets/screenshots';
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch();

async function open(scheme, height = 860) {
  const ctx = await browser.newContext({ viewport: { width: 1360, height }, colorScheme: scheme, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await page.goto(BASE);
  await page.waitForSelector('aside .badge');
  await page.waitForSelector('.chat');
  return page;
}
const shot = (page, name) => page.screenshot({ path: `${OUT}/${name}.png` });
const openChat = async (page, text) => { await page.click(`.chat:has-text("${text}")`); await page.waitForSelector('.msg.bot'); };
const configTab = async (page, label) => { await page.click(`.tab:has-text("${label}")`); await page.waitForTimeout(250); };

// ── dark theme ───────────────────────────────────────────────────────────────
{
  const page = await open('dark');
  await openChat(page, 'Which VMs are stopped');
  await page.click('.step summary');           // expand the tool call
  await page.waitForTimeout(200);
  await shot(page, 'chat');

  await openChat(page, 'Check disk usage');
  await shot(page, 'chat-tools');

  // live streaming: ask something, wait until tokens are flowing, capture mid-stream
  await page.click('button:has-text("New conversation")');
  await page.fill('textarea', 'Give me a status overview of the cluster');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.msg.live');
  await page.waitForFunction(() => (document.querySelector('.msg.live')?.textContent ?? '').length > 140);
  await shot(page, 'chat-streaming');
  await page.waitForSelector('button.primary:has-text("Send")', { timeout: 30000 });

  await page.click('button:has-text("Configuration")');
  await page.waitForSelector('.tabs');
  for (const [label, file] of [['General', 'config-general'], ['MCP servers', 'config-mcp'], ['LLM providers', 'config-llm'],
                               ['Proxmox', 'config-proxmox'], ['SSH servers', 'config-ssh']]) {
    await configTab(page, label);
    await shot(page, file);
  }
  await page.close();
}

// ── light theme ──────────────────────────────────────────────────────────────
{
  const page = await open('light');
  await openChat(page, 'Which VMs are stopped');
  await shot(page, 'chat-light');
  await page.click('button:has-text("Configuration")');
  await page.waitForSelector('.tabs');
  await configTab(page, 'General');
  await shot(page, 'config-light');
  await page.close();
}

await browser.close();
console.log('screenshots written to', OUT);

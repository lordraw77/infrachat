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
  await page.waitForSelector('.authcard, aside .badge');
  if (await page.locator('.authcard').count()) {      // authentication is on in the demo: sign in as alice
    await page.fill('#a-user', 'alice');
    await page.fill('#a-pass', 'demo-password');
    await page.click('button.primary');
  }
  await page.waitForSelector('aside .badge');
  await page.waitForSelector('.chat');
  return page;
}
const shot = (page, name) => page.screenshot({ path: `${OUT}/${name}.png` });
const openChat = async (page, text) => { await page.click(`.chat:has-text("${text}")`); await page.waitForSelector('.msg.bot'); };
const configTab = async (page, label) => { await page.click(`.tab:has-text("${label}")`); await page.waitForTimeout(250); };

// ── sign-in page (before anyone is signed in) ────────────────────────────────
{
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 760 }, colorScheme: 'dark', deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await page.goto(BASE);
  await page.waitForSelector('.authcard');
  await shot(page, 'login');
  await page.click('.tab:has-text("Create account")');
  await page.fill('#a-user', 'diego');
  await page.fill('#a-name', 'Diego Conti');
  await page.fill('#a-mail', 'diego@example.com');
  await shot(page, 'register');
  await ctx.close();
}

// ── dark theme ───────────────────────────────────────────────────────────────
{
  const page = await open('dark');
  await openChat(page, 'Which VMs are stopped');
  await page.click('.step summary');           // expand the tool call
  await page.waitForTimeout(200);
  await shot(page, 'chat');

  await page.fill('input.hsearch', 'grafana');          // search in the history
  await page.waitForSelector('.chat .snip');
  await shot(page, 'history-search');
  await page.fill('input.hsearch', '');
  await page.waitForTimeout(500);

  await openChat(page, 'Check disk usage');
  await shot(page, 'chat-tools');

  // live streaming: ask something, wait until tokens are flowing, capture mid-stream
  await page.click('button[title="New conversation"]');
  await page.fill('textarea', 'Give me a status overview of the cluster');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.msg.live');
  await page.waitForFunction(() => (document.querySelector('.msg.live')?.textContent ?? '').length > 140);
  await shot(page, 'chat-streaming');
  await page.waitForSelector('button.primary:has-text("Send")', { timeout: 30000 });

  // prompt library: the page with the examples, the editor, the "/" palette and the form of the variables
  await page.click('button.navbtn:has-text("Prompts")');
  await page.waitForSelector('.prompts');
  await page.click('button:has-text("＋ Examples")');
  await page.waitForSelector('.prompts .ment');
  await page.click('.note');                            // move the pointer off the buttons
  await shot(page, 'prompts');
  await page.click('.ment:has-text("Health check") button[title="Edit"]');
  await page.waitForSelector('.pdialog[open] .pvtable');
  await page.fill('.pvtable input[aria-label="Label of hosts"]', 'Servers to check');
  await shot(page, 'prompt-editor');
  await page.click('.pdialog button:has-text("Cancel")');
  // 🪄 make generic: a request written for one VM becomes a template (fake values only)
  await page.click('button:has-text("🪄 Make generic")');
  await page.waitForSelector('.pgeneric[open] textarea');
  await page.fill('.pgeneric textarea', [
    'Create a VM on node pve-02:', '- Hostname: web-07', '- RAM: 8 GB, disk 32 GB on storage local-lvm',
    '- Image: debian-13-genericcloud-amd64.qcow2', '- IP: 192.168.10.17/24, gateway 192.168.10.1',
    '- Users:', '  - admin / Demo.Only-1, with sudo', 'Then check that web-07 answers on 192.168.10.17 and the disk is 32G.',
  ].join('\n'));
  await page.waitForSelector('.pgtable tbody tr');
  await page.waitForTimeout(400);
  await page.fill('.pgeneric input[name=gname]', 'Create a cloud-init VM');
  await shot(page, 'prompt-generic');
  await page.click('.pgeneric button:has-text("Cancel")');
  // ✨ Generate: the box with the steps and the text the model is writing
  await page.click('button:has-text("✨ Generate")');
  await page.fill('.pgen textarea', 'check that the backups of a VM are recent and that the backup storage is not full');
  await page.click('.pgen button.primary');
  await page.waitForFunction(() => (document.querySelector('.pprogress .pgenout')?.textContent ?? '').length > 160);
  await shot(page, 'prompt-generating');
  await page.waitForSelector('.pdialog[open] .pvtable', { timeout: 30000 });
  await page.click('.pdialog button:has-text("Cancel")');
  await page.click('button.navbtn:has-text("Chat")');
  await page.click('button[title="New conversation"]');
  await page.locator('textarea').click();
  await page.keyboard.type('/check');
  await page.waitForSelector('.ppalette .pitem');
  await shot(page, 'prompt-palette');
  await page.click('.ppalette .pitem:has-text("Health check")');
  await page.waitForSelector('app-prompt-fill .pchecks input');
  await page.locator('app-prompt-fill .pchecks input').nth(1).check();
  await page.locator('app-prompt-fill .pchecks input').nth(3).check();
  await page.click('app-prompt-fill .ppreview summary');
  await page.waitForTimeout(600);
  await shot(page, 'prompt-fill');
  await page.click('app-prompt-fill button[aria-label="Close"]');

  await page.click('button.navbtn[title="Configuration"]');
  await page.waitForSelector('.tabs');
  for (const [label, file] of [['General', 'config-general'], ['MCP servers', 'config-mcp'], ['LLM providers', 'config-llm'],
                               ['Proxmox', 'config-proxmox'], ['SSH servers', 'config-ssh']]) {
    await configTab(page, label);
    await shot(page, file);
  }
  await configTab(page, 'Authentication');
  await shot(page, 'config-auth');

  await page.click('.acct .who');
  await page.waitForSelector('app-profile');
  await shot(page, 'profile');

  await page.click('button:has-text("Users")');
  await page.waitForSelector('app-users tbody tr:has-text("bruno")');
  await shot(page, 'users');

  await page.click('button.navbtn[title="Audit trail"]');
  await page.waitForSelector('.ev');
  await page.fill('input[name=q]', 'snapshot');
  await page.keyboard.press('Enter');
  await page.waitForTimeout(400);
  await page.click('.ev >> nth=2 >> button');          // expand the tool call
  await shot(page, 'audit');
  await page.close();
}

// ── light theme ──────────────────────────────────────────────────────────────
{
  const page = await open('light');
  await openChat(page, 'Which VMs are stopped');
  await shot(page, 'chat-light');
  await page.click('button.navbtn[title="Configuration"]');
  await page.waitForSelector('.tabs');
  await configTab(page, 'General');
  await shot(page, 'config-light');
  await page.close();
}

await browser.close();
console.log('screenshots written to', OUT);

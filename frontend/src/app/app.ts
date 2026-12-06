import { ChangeDetectionStrategy, Component, ElementRef, computed, effect, inject, signal, viewChild } from '@angular/core';
import { ApiService, AuthConfig, ChatEvent, ChatInfo, Status, User } from './api.service';
import { md } from './markdown';
import { ConfigPage } from './config';
import { LoginPage } from './login';
import { ProfilePage } from './profile';
import { UsersPage } from './users';
import { AuditPage } from './audit';

interface Item {
  kind: 'user' | 'bot' | 'err' | 'step' | 'meta';
  text?: string;
  html?: string;
  // step
  id?: string;
  name?: string;
  args?: string;
  result?: string;
  sec?: number;
  failed?: boolean;
  done?: boolean;
}

type Theme = 'auto' | 'light' | 'dark';
const THEMES: Theme[] = ['auto', 'light', 'dark'];
const THEME_LABEL: Record<Theme, string> = { auto: '🌓 Auto', light: '☀️ Light', dark: '🌙 Dark' };

const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2));

@Component({
  selector: 'app-root',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigPage, LoginPage, ProfilePage, UsersPage, AuditPage],
  templateUrl: './app.html',
})
export class App {
  private api = inject(ApiService);

  status = signal<Status | null>(null);
  items = signal<Item[]>([]);
  busy = signal(false);
  pending = signal('');
  private t0 = 0;
  live = signal('');   // text of the answer being streamed, token by token
  liveHtml = computed(() => (this.live() ? md(this.live()) : ''));
  draft = signal('');
  theme = signal<Theme>(this.loadTheme());
  themeLabel = computed(() => THEME_LABEL[this.theme()]);
  view = signal<'chat' | 'config' | 'profile' | 'users' | 'audit'>('chat');
  authCfg = signal<AuthConfig | null>(null);
  user = signal<User | null>(null);   // null = not signed in (while authentication is on)
  ready = signal(false);
  chats = signal<ChatInfo[]>([]);
  stopping = signal(false);
  serverSort = signal<'none' | 'asc' | 'desc'>('none');
  servers = computed(() => {
    const list = (this.status()?.servers ?? []).map(parseServer);
    const d = this.serverSort();
    if (d === 'none') return list;
    const k = d === 'asc' ? 1 : -1;
    return [...list].sort((x, y) => k * x.label.localeCompare(y.label, undefined, { numeric: true, sensitivity: 'base' }));
  });
  sortLabel = computed(() => ({ none: '⇅ sort', asc: '↓ A→Z', desc: '↑ Z→A' })[this.serverSort()]);
  mcp = computed(() => {
    const s = this.status();
    return s ? Object.keys(s.mcp).map(d => ({ name: d, count: s.mcp[d], tools: s.tools[d] })) : [];
  });
  models = computed(() => {
    const s = this.status();
    if (!s) return [];
    return s.models.includes(s.model) ? s.models : [s.model, ...s.models];
  });

  sid = signal(uuid());
  private stick = true;                // the view follows new content while it is at the bottom
  atBottom = signal(true);
  active = signal(0);                   // index in marks() of the message at the top of the view
  /** One entry per user message / answer: what the scroll rail shows. `idx` is the position in items(). */
  marks = computed(() => this.items()
    .map((it, idx) => ({ idx, kind: it.kind, tip: it.kind === 'user' ? (it.text ?? '').slice(0, 70) : it.kind === 'err' ? 'error' : 'answer' }))
    .filter(m => m.kind === 'user' || m.kind === 'bot' || m.kind === 'err'));
  private log = viewChild<ElementRef<HTMLElement>>('log');
  private input = viewChild<ElementRef<HTMLTextAreaElement>>('input');

  constructor() {
    effect(() => {
      const t = this.theme();
      const r = document.documentElement;
      if (t === 'auto') r.removeAttribute('data-theme'); else r.setAttribute('data-theme', t);
      try { localStorage.setItem('infrachat_theme', t); } catch { /* storage unavailable */ }
    });
    effect(() => {
      this.items();
      this.live();
      queueMicrotask(() => {
        const el = this.log()?.nativeElement;
        if (el && this.stick) el.scrollTop = el.scrollHeight;  // follow the answer unless the user scrolled up
        this.onScroll();
      });
    });
    effect(() => {   // the server dropped our session: back to the sign-in page
      if (this.api.unauthorized()) { this.user.set(null); this.resetState(); }
    });
    this.init();
  }

  private async init() {
    try {
      const cfg = await this.api.authConfig();
      this.authCfg.set(cfg);
      if (!cfg.auth) { this.user.set({ username: 'local', display_name: 'Local user', email: '', service: false }); this.start(); }
      else {
        try { this.user.set((await this.api.me()).user); this.start(); } catch { this.user.set(null); }
      }
    } catch (e) { this.push({ kind: 'err', text: 'Cannot reach the server: ' + (e as Error).message }); }
    this.ready.set(true);
  }

  private start() {
    this.api.unauthorized.set(false);
    this.loadChats();
    this.refresh().catch(e => this.push({ kind: 'err', text: 'Status error: ' + e.message }));
  }

  private resetState() { this.items.set([]); this.chats.set([]); this.status.set(null); this.sid.set(uuid()); this.view.set('chat'); }

  onSignedIn(u: User) { this.resetState(); this.user.set(u); this.start(); }

  async logout() {
    await this.api.logout().catch(() => undefined);
    this.user.set(null);
    this.resetState();
  }

  onScroll() {
    const el = this.log()?.nativeElement;
    if (!el) return;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    this.stick = bottom;
    this.atBottom.set(bottom);
    const marks = this.marks();
    let a = 0;
    el.querySelectorAll<HTMLElement>('[data-i]').forEach(n => {
      if (n.offsetTop - el.offsetTop - el.scrollTop <= 40) {
        const k = marks.findIndex(m => m.idx === Number(n.dataset['i']));
        if (k >= 0) a = k;
      }
    });
    this.active.set(bottom && marks.length ? marks.length - 1 : a);
  }

  goMark(k: number) {
    const el = this.log()?.nativeElement;
    const m = this.marks()[k];
    if (!el || !m) return;
    const n = el.querySelector<HTMLElement>(`[data-i="${m.idx}"]`);
    if (n) el.scrollTo({ top: n.offsetTop - el.offsetTop - 12, behavior: 'smooth' });
  }

  stepMark(d: -1 | 1) {
    const k = this.active() + d;
    if (k < 0) this.goMark(0);
    else if (k >= this.marks().length) this.toBottom();
    else this.goMark(k);
  }

  toBottom() {
    const el = this.log()?.nativeElement;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  }

  private loadTheme(): Theme {
    try { const t = localStorage.getItem('infrachat_theme') as Theme; if (THEMES.includes(t)) return t; } catch { /* noop */ }
    return 'auto';
  }

  private async refresh() { this.status.set(await this.api.status()); }
  private push(i: Item) { this.items.update(a => [...a, i]); }
  private patch(id: string, p: Partial<Item>) {
    this.items.update(a => a.map(i => (i.kind === 'step' && i.id === id ? { ...i, ...p } : i)));
  }

  cycleSort() { this.serverSort.update(d => (d === 'none' ? 'asc' : d === 'asc' ? 'desc' : 'none')); }

  onConfigChanged() { this.refresh().catch(() => undefined); }

  async loadChats() { this.chats.set(await this.api.chats().catch(() => [])); }

  async openChat(id: string) {
    this.stick = true;
    if (this.busy() || id === this.sid()) return;
    try {
      const c = await this.api.getChat(id);
      this.items.set([]);
      this.sid.set(id);
      for (const [ev, data] of c.events) this.handle({ ev, data } as ChatEvent);
      this.pending.set('');  // replaying 'route' must not leave the "processing" state behind
    } catch (e) { this.push({ kind: 'err', text: (e as Error).message }); }
  }

  async removeChat(id: string, ev: Event) {
    ev.stopPropagation();
    if (this.busy() && id === this.sid()) return;
    await this.api.deleteChat(id).catch(() => undefined);
    if (id === this.sid()) this.newChat();
    await this.loadChats();
  }

  async stop() {
    this.stopping.set(true);
    this.pending.set('⏹ stopping…');
    await this.api.stop(this.sid()).catch(() => undefined);
  }

  cycleTheme() { this.theme.update(t => THEMES[(THEMES.indexOf(t) + 1) % THEMES.length]); }

  async onProvider(ev: Event) {
    const provider = (ev.target as HTMLSelectElement).value;
    try {
      await this.api.setProvider(provider);
      this.newChat();
    } catch (e) { this.push({ kind: 'err', text: (e as Error).message }); }
    await this.refresh().catch(() => undefined);
  }

  async onModel(ev: Event) {
    try { await this.api.setModel((ev.target as HTMLSelectElement).value); }
    catch (e) { this.push({ kind: 'err', text: (e as Error).message }); await this.refresh().catch(() => undefined); }
  }

  newChat() {
    this.stick = true;
    if (this.busy()) return;
    this.sid.set(uuid());
    this.items.set([]);
  }

  onKey(ev: KeyboardEvent) {
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); this.submit(); }
  }

  onInput(ev: Event) {
    const a = ev.target as HTMLTextAreaElement;
    this.draft.set(a.value);
    a.style.height = 'auto';
    a.style.height = Math.min(a.scrollHeight, 200) + 'px';
  }

  async submit() {
    this.stick = true;
    const text = this.draft().trim();
    if (!text || this.busy()) return;
    const ta = this.input()?.nativeElement;
    if (ta) { ta.value = ''; ta.style.height = 'auto'; }
    this.draft.set('');
    this.busy.set(true);
    this.stopping.set(false);
    this.pending.set('⏳ processing…');
    this.t0 = performance.now();
    try {
      await this.api.chat(text, this.sid(), e => this.handle(e));
    } catch (e) { this.push({ kind: 'err', text: String((e as Error).message ?? e) }); }
    this.pending.set('');
    this.live.set('');
    this.busy.set(false);
    this.stopping.set(false);
    this.loadChats();
    queueMicrotask(() => this.input()?.nativeElement.focus());
  }

  private handle(e: ChatEvent) {
    switch (e.ev) {
      case 'user': this.push({ kind: 'user', text: e.data.text }); break;
      case 'token':
        if (!this.live()) console.debug(`[infrachat] first token at +${((performance.now() - this.t0) / 1000).toFixed(1)}s`);
        this.live.update(t => t + e.data.text);
        break;
      case 'stopped': this.live.set(''); this.push({ kind: 'meta', text: `⏹ stopped after ${e.data.sec}s` }); break;
      case 'llm': break;
      case 'route': this.pending.set('🧭 MCP: ' + e.data.domains.join(', ') + ' — processing…'); break;
      case 'tool_call':
        this.live.set('');  // text streamed before a tool call is not part of the final answer
        this.push({ kind: 'step', id: e.data.id, name: e.data.name, args: JSON.stringify(e.data.args, null, 2) });
        break;
      case 'tool_result':
        this.patch(e.data.id, { done: true, failed: e.data.error, sec: e.data.sec, result: e.data.result });
        break;
      case 'answer':
        console.debug(`[infrachat] answer at +${((performance.now() - this.t0) / 1000).toFixed(1)}s`);
        this.live.set(''); this.push({ kind: 'bot', html: md(e.data.text || '(empty response)') }); break;
      case 'done': this.push({ kind: 'meta', text: `⏱ ${e.data.sec}s · tokens: ${e.data.in} in, ${e.data.out} out` }); break;
      case 'error': this.live.set(''); this.push({ kind: 'err', text: e.data.message }); break;
    }
  }
}

function parseServer(line: string): { label: string; info: string[] } {
  const kv: Record<string, string> = {};
  line.replace(/(\w+)=(?:"([^"]*)"|(\S*))/g, (_m, k: string, q: string | undefined, v: string) => { kv[k] = q ?? v; return ''; });
  if (kv['tags']) kv['tags'] = kv['tags'].split(/[,;]/).map(x => x.trim()).filter(Boolean).join(', ');
  return {
    label: kv['label'] || kv['host'] || 'server ' + kv['server_id'],
    info: ['server_id', 'host', 'port', 'user','vmid','tags'].filter(k => kv[k]).map(k => `${k}: ${kv[k]}`),
  };
}


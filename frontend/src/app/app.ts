import { ChangeDetectionStrategy, Component, ElementRef, computed, effect, inject, signal, viewChild } from '@angular/core';
import { ApiService, AuthConfig, ChatEvent, ChatInfo, Status, User } from './api.service';
import { md } from './markdown';
import { ConfigPage } from './config';
import { LoginPage } from './login';
import { ProfilePage } from './profile';
import { UsersPage } from './users';
import { AuditPage } from './audit';
import { MemoryPage } from './memory';

interface Item {
  kind: 'user' | 'bot' | 'err' | 'step' | 'meta';
  text?: string;   // user/err text, or the markdown source of an answer
  html?: string;
  // step
  id?: string;
  name?: string;
  args?: string;
  purpose?: string;   // what the step is for: stated by the model, or derived from the arguments
  derived?: boolean;  // true when the model gave no purpose and `purpose` was derived
  result?: string;
  sec?: number;
  failed?: boolean;
  done?: boolean;
}

type Theme = 'auto' | 'light' | 'dark';
const THEMES: Theme[] = ['auto', 'light', 'dark'];
const THEME_LABEL: Record<Theme, string> = { auto: '🌓 Auto', light: '☀️ Light', dark: '🌙 Dark' };

/** Everything about one conversation on screen. Each chat has its own, so a request keeps running (and
 *  keeps filling its own state) while you look at another page or another chat. */
class ChatState {
  items = signal<Item[]>([]);
  live = signal('');       // text of the answer being streamed, token by token
  pending = signal('');
  busy = signal(false);
  stopping = signal(false);
  t0 = 0;
  push(i: Item) { this.items.update(a => [...a, i]); }
  patch(id: string, p: Partial<Item>) {
    this.items.update(a => a.map(i => (i.kind === 'step' && i.id === id ? { ...i, ...p } : i)));
  }
}

/** Step title when the model did not state a purpose: the most telling arguments, shortened. */
const STEP_KEYS = ['server_id', 'node', 'vmid', 'name', 'service', 'path', 'command'];
function describeArgs(args: unknown): string {
  if (!args || typeof args !== 'object') return '';
  const a = args as Record<string, unknown>;
  const keys = [...STEP_KEYS.filter(k => k in a), ...Object.keys(a).filter(k => !STEP_KEYS.includes(k))];
  const parts: string[] = [];
  for (const k of keys) {
    const v = a[k];
    if (v === null || v === undefined || v === '' || typeof v === 'object') continue;
    const line = String(v).split('\n')[0];
    parts.push(`${k}=${line.length > 60 ? line.slice(0, 59) + '…' : line}`);
    if (parts.length === 3) break;
  }
  return parts.join(' · ');
}

const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2));

@Component({
  selector: 'app-root',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ConfigPage, LoginPage, ProfilePage, UsersPage, AuditPage, MemoryPage],
  templateUrl: './app.html',
})
export class App {
  private api = inject(ApiService);

  status = signal<Status | null>(null);
  private states = new Map<string, ChatState>();
  private cur = signal(new ChatState());   // the chat on screen
  items = computed(() => this.cur().items());
  busy = computed(() => this.cur().busy());
  pending = computed(() => this.cur().pending());
  live = computed(() => this.cur().live());
  stopping = computed(() => this.cur().stopping());
  liveHtml = computed(() => (this.live() ? md(this.live()) : ''));
  draft = signal('');
  theme = signal<Theme>(this.loadTheme());
  themeLabel = computed(() => THEME_LABEL[this.theme()]);
  view = signal<'chat' | 'config' | 'profile' | 'users' | 'audit' | 'memory'>('chat');
  authCfg = signal<AuthConfig | null>(null);
  user = signal<User | null>(null);   // null = not signed in (while authentication is on)
  ready = signal(false);
  chats = signal<ChatInfo[]>([]);
  query = signal('');
  copied = signal('');   // which button was just used: 'chat' or the index of an answer
  private searchTimer?: ReturnType<typeof setTimeout>;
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
  private show(id: string, st: ChatState) { this.states.set(id, st); this.sid.set(id); this.cur.set(st); this.stick = true; }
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
    this.loadChats().then(() => {   // after a reload, go back to the request that is still running
      const running = this.chats().find(c => c.running);
      if (running && !this.items().length) this.openChat(running.id);
    });
    this.refresh().catch(e => this.push({ kind: 'err', text: 'Status error: ' + e.message }));
  }

  private resetState() { this.states.clear(); this.show(uuid(), new ChatState()); this.chats.set([]); this.status.set(null); this.view.set('chat'); }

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
  private push(i: Item) { this.cur().push(i); }

  onConfigChanged() { this.refresh().catch(() => undefined); }

  async loadChats() {
    const q = this.query();
    const list = await this.api.chats(q).catch(() => []);
    if (q === this.query()) this.chats.set(list);   // ignore the answer to a query that has been replaced
  }
  search(q: string) {
    this.query.set(q);
    clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => this.loadChats(), 250);
  }

  /** The whole conversation as markdown (questions, tool calls, answers). */
  chatMarkdown(): string {
    const out: string[] = [];
    for (const i of this.items()) {
      if (i.kind === 'user') out.push('## You\n\n' + (i.text ?? ''));
      else if (i.kind === 'bot') out.push('## Assistant\n\n' + (i.text ?? ''));
      else if (i.kind === 'err') out.push('> Error: ' + (i.text ?? ''));
      else if (i.kind === 'step') out.push(`> Tool call: \`${i.name}\`${i.purpose && !i.derived ? ' — ' + i.purpose : ''}\n\n\`\`\`json\n${i.args ?? ''}\n\`\`\``);
    }
    return out.join('\n\n') + '\n';
  }
  copyChat() { return this.copy(this.chatMarkdown(), 'chat'); }
  copyAnswer(i: Item, idx: number) { return this.copy((i.text ?? '') + '\n', 'a' + idx); }
  private async copy(text: string, mark: string) {
    try { await navigator.clipboard.writeText(text); }
    catch {   // clipboard API needs https or localhost; fall back to a temporary textarea
      const ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
    this.copied.set(mark);
    setTimeout(() => { if (this.copied() === mark) this.copied.set(''); }, 1500);
  }
  isRunning(c: ChatInfo) { return !!(c.running || this.states.get(c.id)?.busy()); }

  async openChat(id: string) {
    if (id === this.sid()) return;
    const existing = this.states.get(id);
    if (existing?.busy()) { this.show(id, existing); return; }   // still running in this tab: just show it
    try {
      const c = await this.api.getChat(id);
      const st = new ChatState();
      this.show(id, st);
      if (c.running) {                                             // running on the server (page reload, other tab)
        st.busy.set(true);
        st.pending.set('⏳ processing…');
        this.follow(id, st, () => this.api.attach(id, e => this.handle(e, st)));
      } else {
        for (const [ev, data] of c.events) this.handle({ ev, data } as ChatEvent, st);
        st.pending.set('');  // replaying 'route' must not leave the "processing" state behind
      }
    } catch (e) { this.push({ kind: 'err', text: (e as Error).message }); }
  }

  /** Run a request stream to its end, keeping `st` up to date even when it is not the chat on screen. */
  private async follow(id: string, st: ChatState, stream: () => Promise<void>) {
    try { await stream(); }
    catch (e) { st.push({ kind: 'err', text: String((e as Error).message ?? e) }); }
    st.pending.set('');
    st.live.set('');
    st.busy.set(false);
    st.stopping.set(false);
    this.loadChats();
    if (this.cur() === st) queueMicrotask(() => this.input()?.nativeElement.focus());
  }

  async removeChat(id: string, ev: Event) {
    ev.stopPropagation();
    if (this.states.get(id)?.busy()) return;
    await this.api.deleteChat(id).catch(() => undefined);
    this.states.delete(id);
    if (id === this.sid()) this.newChat();
    await this.loadChats();
  }

  async stop() {
    this.cur().stopping.set(true);
    this.cur().pending.set('⏹ stopping…');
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
    this.show(uuid(), new ChatState());   // a request still running in another chat carries on in the background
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
    const st = this.cur(), id = this.sid();
    if (!text || st.busy()) return;
    const ta = this.input()?.nativeElement;
    if (ta) { ta.value = ''; ta.style.height = 'auto'; }
    this.draft.set('');
    st.busy.set(true);
    st.stopping.set(false);
    st.pending.set('⏳ processing…');
    st.t0 = performance.now();
    await this.follow(id, st, () => this.api.chat(text, id, e => {
      this.handle(e, st);
      if (e.ev === 'user') this.loadChats();   // the new chat shows up in the history, marked as running
    }));
  }

  private handle(e: ChatEvent, st: ChatState) {
    switch (e.ev) {
      case 'snapshot':   // joining a running request: what already happened, then the live events
        st.items.set([]);
        st.live.set('');
        for (const [ev, data] of e.data.events) this.handle({ ev, data } as ChatEvent, st);
        st.live.set(e.data.live);
        st.pending.set(e.data.live ? '' : '⏳ processing…');
        break;
      case 'user': st.push({ kind: 'user', text: e.data.text }); break;
      case 'token':
        if (!st.live()) console.debug(`[infrachat] first token at +${((performance.now() - st.t0) / 1000).toFixed(1)}s`);
        st.live.update(t => t + e.data.text);
        break;
      case 'stopped': st.live.set(''); st.push({ kind: 'meta', text: `⏹ stopped after ${e.data.sec}s` }); break;
      case 'llm': break;
      case 'memory': st.push({ kind: 'meta', text: `🧠 ${e.data.facts} fact${e.data.facts === 1 ? '' : 's'} from memory` }); break;
      case 'route': st.pending.set('🧭 MCP: ' + e.data.domains.join(', ') + ' — processing…'); break;
      case 'tool_call':
        st.live.set('');  // text streamed before a tool call is not part of the final answer
        {
          const why = (e.data.purpose ?? '').trim();
          st.push({ kind: 'step', id: e.data.id, name: e.data.name, args: JSON.stringify(e.data.args, null, 2),
                    purpose: why || describeArgs(e.data.args), derived: !why });
        }
        break;
      case 'tool_result':
        st.patch(e.data.id, { done: true, failed: e.data.error, sec: e.data.sec, result: e.data.result });
        break;
      case 'answer':
        console.debug(`[infrachat] answer at +${((performance.now() - st.t0) / 1000).toFixed(1)}s`);
        st.live.set(''); st.push({ kind: 'bot', text: e.data.text || '(empty response)', html: md(e.data.text || '(empty response)') }); break;
      case 'done': st.push({ kind: 'meta', text: `⏱ ${e.data.sec}s · tokens: ${e.data.in} in, ${e.data.out} out` }); break;
      case 'error': st.live.set(''); st.push({ kind: 'err', text: e.data.message }); break;
    }
  }
}

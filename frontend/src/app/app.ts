import { ChangeDetectionStrategy, Component, ElementRef, computed, effect, inject, signal, viewChild } from '@angular/core';
import { ApiService, Approval, AuthConfig, ChatEvent, ChatFile, ChatInfo, ChatMode, MemRef, MemUsed, Prefs, PromptToFill, SavedPrompt, Status, Upload, User } from './api.service';
import { md } from './markdown';
import { ConfigPage } from './config';
import { LoginPage } from './login';
import { ProfilePage } from './profile';
import { UsersPage } from './users';
import { AuditPage } from './audit';
import { MemoryPage } from './memory';
import { HostsPage } from './hosts';
import { PromptFill, PromptsPage, escapeVariable } from './prompts';

interface Item {
  kind: 'user' | 'bot' | 'err' | 'step' | 'meta' | 'memory' | 'approval';
  mode?: ChatMode;        // user: the mode the request ran in
  approval?: Approval;    // approval: the action waiting for the user
  decision?: 'approve' | 'deny' | 'timeout' | '';   // approval: what was decided ('' = waiting)
  by?: string;
  text?: string;   // user/err text, or the markdown source of an answer
  files?: ChatFile[];   // user: attached files
  facts?: { entity: string; items: MemUsed[] }[];   // memory: the facts given to the model, by entity
  recipes?: MemRef[];     // memory: recipes and documents offered to the model
  documents?: MemRef[];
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
  blocked?: boolean;   // step: not run (plan mode, denied)
}

const MAX_FILES = 10;
const MAX_FILE_MB = 20;
const IMAGE_MAX_SIDE = 1600;   // vision models work on ~1–2 Mpixel anyway: smaller uploads, faster reading

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((ok, ko) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result));
    r.onerror = () => ko(r.error);
    r.readAsDataURL(blob);
  });
}

/** Shrink a big image (keeping PNG for screenshots, whose text must stay sharp). */
async function shrink(file: File): Promise<Blob> {
  if (!/^image\/(png|jpeg|webp)$/.test(file.type)) return file;
  const bmp = await createImageBitmap(file).catch(() => null);
  if (!bmp) return file;
  const k = Math.min(1, IMAGE_MAX_SIDE / Math.max(bmp.width, bmp.height));
  if (k === 1 && file.size < 3_000_000) { bmp.close(); return file; }
  const c = document.createElement('canvas');
  c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
  c.getContext('2d')!.drawImage(bmp, 0, 0, c.width, c.height);
  bmp.close();
  const type = file.type === 'image/png' ? 'image/png' : 'image/jpeg';
  const out = await new Promise<Blob | null>(ok => c.toBlob(ok, type, 0.9));
  if (out && type === 'image/png' && out.size > 4_000_000)
    return (await new Promise<Blob | null>(ok => c.toBlob(ok, 'image/jpeg', 0.9))) ?? file;
  return out ?? file;
}

export function fileIcon(kind: string) { return kind === 'image' ? '🖼' : kind === 'pdf' ? '📕' : kind === 'docx' ? '📘' : '📄'; }
function sizeLabel(n: number) { return n < 1024 ? n + ' B' : n < 1048576 ? Math.round(n / 1024) + ' KB' : (n / 1048576).toFixed(1) + ' MB'; }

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
    this.items.update(a => a.map(i => ((i.kind === 'step' || i.kind === 'approval') && i.id === id ? { ...i, ...p } : i)));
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
  imports: [ConfigPage, LoginPage, ProfilePage, UsersPage, AuditPage, MemoryPage, HostsPage, PromptsPage, PromptFill],
  templateUrl: './app.html',
})
export class App {
  /** Why the memory gave a fact to the model, in words. */
  factWhy(f: MemUsed): string {
    switch (f.why) {
      case 'named': return 'named in the request';
      case 'linked': return 'linked to a host named in the request';
      case 'general': return 'general fact, given with every request';
      case 'topic': return 'about: ' + (f.match ?? []).join(', ');
      default: return '';
    }
  }

  /** Why a recipe or document was offered. */
  refWhy(r: MemRef): string {
    const w = r.why ?? {};
    return [w.of ? 'of ' + w.of : '', w.match?.length ? 'words: ' + w.match.join(', ') : '',
      w.similar !== undefined ? 'similar in meaning (' + Math.round(w.similar * 100) + '%)' : ''].filter(Boolean).join(' · ');
  }

  staleTitle(f: MemUsed): string {
    return 'not confirmed since ' + (f.updated ? new Date(f.updated * 1000).toLocaleDateString() : 'a long time') + ': possibly outdated';
  }

  async markWrong(f: MemUsed) {
    const undo = this.wrongFacts().has(f.id);
    if (!undo && !confirm(`Mark "${f.entity} · ${f.attribute} = ${f.value}" as wrong? It will no longer be given to the model and will be offered for deletion in Memory › Cleanup.`)) return;
    try {
      await this.api.disputeFact(f.id, !undo);
      this.wrongFacts.update(s => { const n = new Set(s); if (undo) n.delete(f.id); else n.add(f.id); return n; });
    } catch (e) { alert((e as Error).message); }
  }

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
  uploads = signal<Upload[]>([]);
  dragging = signal(false);
  readonly fileIcon = fileIcon;
  readonly sizeLabel = sizeLabel;
  theme = signal<Theme>(this.loadTheme());
  themeLabel = computed(() => THEME_LABEL[this.theme()]);
  view = signal<'chat' | 'config' | 'profile' | 'users' | 'audit' | 'memory' | 'hosts' | 'prompts'>('chat');
  /** Memory facts marked wrong from the 🧠 list of a request. */
  wrongFacts = signal<ReadonlySet<number>>(new Set());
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
  private show(id: string, st: ChatState) { this.states.set(id, st); this.sid.set(id); this.cur.set(st); this.stick = true; this.report.set(null); }
  private stick = true;                // the view follows new content while it is at the bottom
  atBottom = signal(true);
  active = signal(0);                   // index in marks() of the message at the top of the view
  /** One entry per user message / answer: what the scroll rail shows. `idx` is the position in items(). */
  marks = computed(() => this.items()
    .map((it, idx) => ({ idx, kind: it.kind, tip: it.kind === 'user' ? (it.text ?? '').slice(0, 70) : it.kind === 'err' ? 'error' : 'answer' }))
    .filter(m => m.kind === 'user' || m.kind === 'bot' || m.kind === 'err'));
  private log = viewChild<ElementRef<HTMLElement>>('log');
  private input = viewChild<ElementRef<HTMLTextAreaElement>>('input');
  private paletteInput = viewChild<ElementRef<HTMLInputElement>>('paletteInput');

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
    this.loadPrefs();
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

  onConfigChanged() { this.refresh().catch(() => undefined); this.loadPrefs(); }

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
      if (i.kind === 'user') out.push('## You\n\n' + (i.text ?? '') + (i.files?.length ? '\n\n📎 ' + i.files.map(f => f.name).join(', ') : ''));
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
        this.follow(id, st, () => this.api.attach(id, e => { this.handle(e, st); this.notify(e, id); }));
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

  /** The caller's preferences, and the mode of the next request (remembered in the preferences). */
  prefs = signal<Prefs>({ mode: 'auto', confirm_destructive: true, notify: true });
  mode = signal<ChatMode>('auto');
  readonly modes: { id: ChatMode; icon: string; label: string; hint: string }[] = [
    { id: 'plan', icon: '📋', label: 'plan', hint: 'Plan: analysis only, with read-only commands; ends with a report of what to do. Nothing is changed.' },
    { id: 'auto', icon: '⚡', label: 'auto', hint: 'Auto: does everything without asking (destructive actions are confirmed if set in My preferences).' },
    { id: 'ask', icon: '✋', label: 'ask', hint: 'Ask: every command or tool call waits for your approval before it runs.' },
  ];

  async loadPrefs() {
    try { const p = (await this.api.prefs()).prefs; this.prefs.set(p); this.mode.set(p.mode); } catch { /* defaults */ }
  }

  setMode(m: ChatMode) {
    this.mode.set(m);
    this.prefs.update(p => ({ ...p, mode: m }));
    this.api.savePrefs({ mode: m }).catch(() => undefined);
  }

  modeOf(m?: ChatMode) { return this.modes.find(x => x.id === m); }

  async decide(i: Item, decision: 'approve' | 'deny' | 'approve_all') {
    const a = i.approval;
    if (!a) return;
    try { await this.api.approve(this.sid(), a.id, decision); }
    catch (e) { this.cur().push({ kind: 'err', text: (e as Error).message }); }
  }

  approvalCommand(a: Approval) { return typeof a.args['command'] === 'string' ? a.args['command'] as string : ''; }
  approvalArgs(a: Approval) {
    return Object.entries(a.args).filter(([k]) => k !== 'command').map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`).join(' · ');
  }

  /** Browser notification when a request ends or waits for an approval, if the page is not in view. */
  private notify(e: ChatEvent, chat: string) {
    if (!['done', 'error', 'stopped', 'approval'].includes(e.ev) || !this.prefs().notify) return;
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    const inView = !document.hidden && document.hasFocus() && this.sid() === chat && this.view() === 'chat';
    if (inView) return;
    const title = this.chats().find(c => c.id === chat)?.title || 'InfraChat';
    let body = '';
    switch (e.ev) {
      case 'done': body = `Finished in ${e.data.sec}s`; break;
      case 'error': body = 'Ended with an error: ' + e.data.message; break;
      case 'stopped': body = 'Stopped'; break;
      case 'approval': body = `Waiting for your approval: ${e.data.destructive ? '⚠ ' : ''}${e.data.purpose || e.data.name}`; break;
      default: return;
    }
    try {
      const n = new Notification(title, { body, tag: 'infrachat-' + chat, icon: '/icon-192.png' });
      n.onclick = () => { window.focus(); this.view.set('chat'); if (this.sid() !== chat) this.openChat(chat); n.close(); };
    } catch { /* some browsers only allow notifications from a service worker */ }
  }

  report = signal<{ loading: boolean; markdown?: string; html?: string; error?: string; model?: string; title?: string } | null>(null);

  async makeReport() {
    const id = this.sid();
    this.report.set({ loading: true });
    try {
      const r = await this.api.chatReport(id);
      if (this.sid() === id) this.report.set({ loading: false, markdown: r.markdown, html: md(r.markdown), model: r.model, title: r.title });
    } catch (e) { this.report.set({ loading: false, error: (e as Error).message }); }
  }

  copyReport() { const r = this.report(); if (r?.markdown) this.copy(r.markdown, 'report'); }

  downloadReport() {
    const r = this.report();
    if (!r?.markdown) return;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([r.markdown], { type: 'text/markdown' }));
    a.download = `report-${(r.title || 'chat').toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 50)}-${new Date().toISOString().slice(0, 10)}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  /** Ask the model, in this chat, to save the fix as a recipe. */
  reportToRecipe() {
    this.report.set(null);
    this.draft.set('Save the fix or configuration done in this conversation as a recipe with recipe_save: generic, with '
      + '{{parameters}} instead of host-specific values, the exact commands and files, and how to verify it.');
    setTimeout(() => this.submit(true));
  }

  /** Start a request in a new conversation (from another page: a recipe to apply to servers, a report…). */
  startInNewChat(text: string) {
    this.view.set('chat');
    this.newChat();
    this.draft.set(text);
    setTimeout(() => this.submit(true));   // written by the app: its brackets are not variables
  }

  newChat() {
    this.show(uuid(), new ChatState());   // a request still running in another chat carries on in the background
  }

  /** Add files from the 📎 button, a paste or a drop. */
  async addFiles(list: FileList | File[] | null | undefined) {
    const files = [...(list ?? [])];
    if (!files.length) return;
    const st = this.cur();
    const room = MAX_FILES - this.uploads().length;
    if (files.length > room) st.push({ kind: 'err', text: `At most ${MAX_FILES} files per message.` });
    for (const f of files.slice(0, Math.max(room, 0))) {
      try {
        const blob = f.type.startsWith('image/') ? await shrink(f) : f;
        if (blob.size > MAX_FILE_MB * 1048576) { st.push({ kind: 'err', text: `${f.name}: larger than ${MAX_FILE_MB} MB.` }); continue; }
        const url = await readAsDataUrl(blob);
        const name = f.name || `pasted-${new Date().toISOString().slice(11, 19).replace(/:/g, '')}.${blob.type.split('/')[1] || 'png'}`;
        this.uploads.update(u => [...u, { name, type: blob.type || f.type, data: url.split(',', 2)[1] ?? '', size: blob.size,
          preview: blob.type.startsWith('image/') ? url : undefined }]);
      } catch { st.push({ kind: 'err', text: `${f.name}: cannot be read.` }); }
    }
    this.input()?.nativeElement.focus();
  }

  removeUpload(i: number) { this.uploads.update(u => u.filter((_, k) => k !== i)); }

  onPaste(ev: ClipboardEvent) {
    const files = [...(ev.clipboardData?.files ?? [])];
    if (files.length) { ev.preventDefault(); this.addFiles(files); }   // a screenshot pasted with Ctrl+V
  }

  onDrop(ev: DragEvent) {
    ev.preventDefault();
    this.dragging.set(false);
    if (!this.busy()) this.addFiles(ev.dataTransfer?.files);
  }

  onDragOver(ev: DragEvent) {
    if (!ev.dataTransfer?.types.includes('Files')) return;
    ev.preventDefault();
    this.dragging.set(true);
  }

  fileUrl(f: ChatFile) { return `/api/chats/${this.sid()}/files/${f.id}`; }

  onKey(ev: KeyboardEvent) {
    if (this.palette() && this.paletteFromSlash && this.paletteKey(ev)) return;
    if (ev.key === 'Escape' && this.fill()) { ev.preventDefault(); this.closeFill(); return; }
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); this.submit(); }
  }

  onInput(ev: Event) {
    const a = ev.target as HTMLTextAreaElement;
    this.draft.set(a.value);
    a.style.height = 'auto';
    a.style.height = Math.min(a.scrollHeight, 200) + 'px';
    // "/" at the start of a one-line message searches the prompt library
    if (/^\/[^\n]*$/.test(a.value)) {
      this.paletteFromSlash = true;
      this.palette.set(true);
      this.paletteSearch(a.value.slice(1));
    } else if (this.palette() && this.paletteFromSlash) {
      this.palette.set(false);
    }
  }

  // ── prompt library: the palette (📚 or "/"), the fill panel, saving a message ──
  fill = signal<PromptToFill | null>(null);
  palette = signal(false);
  paletteQ = signal('');
  paletteItems = signal<SavedPrompt[]>([]);
  paletteIdx = signal(0);
  /** Text for a new prompt in the 📚 page (a message saved with "save as prompt"). */
  promptDraft = signal<string | null>(null);
  private paletteFromSlash = false;
  private paletteTimer?: ReturnType<typeof setTimeout>;
  private checking = false;

  private async loadPalette(q: string) {
    try {
      const r = await this.api.prompts(q);
      if (q !== this.paletteQ()) return;   // a newer search follows
      this.paletteItems.set(r.prompts.slice(0, 8));
      this.paletteIdx.set(0);
    } catch { this.paletteItems.set([]); }
  }

  togglePalette() {
    if (this.palette()) { this.closePalette(); return; }
    this.paletteFromSlash = false;
    this.palette.set(true);
    this.paletteQ.set('');
    this.loadPalette('');
    setTimeout(() => this.paletteInput()?.nativeElement.focus());
  }

  paletteSearch(q: string) {
    this.paletteQ.set(q);
    clearTimeout(this.paletteTimer);
    this.paletteTimer = setTimeout(() => this.loadPalette(q), 150);
  }

  /** Arrows, Enter and Esc in the palette (its search box, or the message box while it starts with "/"). */
  paletteKey(ev: KeyboardEvent): boolean {
    const items = this.paletteItems(), n = items.length;
    switch (ev.key) {
      case 'ArrowDown': if (!n) return false; this.paletteIdx.update(i => (i + 1) % n); break;
      case 'ArrowUp': if (!n) return false; this.paletteIdx.update(i => (i - 1 + n) % n); break;
      case 'Enter': if (!n || ev.shiftKey || ev.isComposing) return false; this.choosePrompt(items[this.paletteIdx()] ?? items[0]); break;
      case 'Escape': this.closePalette(); break;
      default: return false;
    }
    ev.preventDefault();
    return true;
  }

  closePalette() {
    this.palette.set(false);
    this.input()?.nativeElement.focus();
  }

  private setComposer(text: string) {
    this.draft.set(text);
    const ta = this.input()?.nativeElement;
    if (!ta) return;
    ta.value = text;
    ta.style.height = 'auto';
    ta.style.height = Math.min(ta.scrollHeight, 200) + 'px';
    ta.focus();
  }

  choosePrompt(p: SavedPrompt) {
    if (this.paletteFromSlash) this.setComposer('');
    this.palette.set(false);
    this.paletteFromSlash = false;
    this.fill.set({ id: p.id, name: p.name, text: p.text, mode: p.mode, variables: p.variables });
  }

  /** ▶ use, from the 📚 page. */
  usePrompt(p: SavedPrompt) {
    this.view.set('chat');
    this.choosePrompt(p);
  }

  sendFilled(r: { text: string; mode: '' | ChatMode }) {
    this.fill.set(null);
    this.draft.set(r.text);
    this.submit(true, r.mode || undefined);
  }

  editFilled(r: { text: string; mode: '' | ChatMode }) {
    this.fill.set(null);
    if (r.mode) this.mode.set(r.mode);   // for this message: the saved preference is not changed
    this.setComposer(r.text);
  }

  sendAsTyped() {
    this.fill.set(null);
    this.submit(true);
  }

  /** ✕ not a variable: that bracket is text (a log, a command). With nothing left to fill, the message is sent as
   *  typed; otherwise the form keeps the other variables and that one is escaped, so it is sent unchanged. */
  async notAVariable(name: string) {
    const f = this.fill();
    if (!f || f.id) return;
    const text = escapeVariable(f.text, name);
    try {
      const r = await this.api.parsePrompt(text);
      if (!r.variables.length && !r.errors.length) { this.sendAsTyped(); return; }
      this.fill.set({ ...f, text, variables: r.variables, errors: r.errors });
    } catch { this.sendAsTyped(); }   // the check is a convenience: if it fails the message is sent as typed
  }

  closeFill() {
    this.fill.set(null);
    this.input()?.nativeElement.focus();
  }

  saveAsPrompt(text: string) {
    this.promptDraft.set(text);
    this.view.set('prompts');
  }

  /** Send the message. `raw`: send it as it is, without looking for [variables] (already filled, or written by the
   *  app). `mode`: the mode of a saved prompt, for this request only. */
  async submit(raw = false, mode?: ChatMode) {
    this.stick = true;
    const text = this.draft().trim();
    const files = this.uploads();
    const st = this.cur(), id = this.sid();
    if ((!text && !files.length) || st.busy() || this.checking) return;
    if (!raw && text.includes('[')) {
      this.checking = true;
      try {
        const r = await this.api.parsePrompt(text);
        if (r.variables.length || r.errors.length) {
          this.fill.set({ name: '', text, mode: '', variables: r.variables, errors: r.errors });
          return;
        }
      } catch { /* the check is a convenience: if it fails the message is sent as typed */ }
      finally { this.checking = false; }
    }
    this.fill.set(null);
    this.uploads.set([]);
    const ta = this.input()?.nativeElement;
    if (ta) { ta.value = ''; ta.style.height = 'auto'; }
    this.draft.set('');
    st.busy.set(true);
    st.stopping.set(false);
    st.pending.set(files.length ? `⏳ reading ${files.length} attachment${files.length === 1 ? '' : 's'}…` : '⏳ processing…');
    st.t0 = performance.now();
    if (this.prefs().notify && 'Notification' in window && Notification.permission === 'default')
      Notification.requestPermission().catch(() => undefined);   // asked once, on a click (browsers require it)
    await this.follow(id, st, () => this.api.chat(text, id, e => {
      this.handle(e, st);
      this.notify(e, id);
      if (e.ev === 'user') this.loadChats();   // the new chat shows up in the history, marked as running
    }, files, mode ?? this.mode()));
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
      case 'user': st.push({ kind: 'user', text: e.data.text, files: e.data.files, mode: e.data.mode }); break;
      case 'approval':
        st.live.set('');
        st.push({ kind: 'approval', id: 'ap-' + e.data.id, approval: e.data, decision: '' });
        break;
      case 'approval_result': st.patch('ap-' + e.data.id, { decision: e.data.decision, by: e.data.by }); break;
      case 'attachment': {
        const d = e.data;
        const what = d.error ? `⚠ ${d.name}: ${d.error}`
          : d.kind === 'image' ? `${fileIcon(d.kind)} ${d.name} read by ${d.model} in ${d.sec}s`
          : `${fileIcon(d.kind)} ${d.name}: ${d.chars?.toLocaleString()} characters${d.truncated ? ' (long: beginning and end only)' : ''}`;
        st.push({ kind: 'meta', text: what });
        st.pending.set('⏳ processing…');
        break;
      }
      case 'token':
        if (!st.live()) console.debug(`[infrachat] first token at +${((performance.now() - st.t0) / 1000).toFixed(1)}s`);
        st.live.update(t => t + e.data.text);
        break;
      case 'stopped': st.live.set(''); st.push({ kind: 'meta', text: `⏹ stopped after ${e.data.sec}s` }); break;
      case 'llm': break;
      case 'memory': {
        const more = (e.data.available ?? 0) > e.data.facts;
        const rec = e.data.recipes ?? [], docs = e.data.documents ?? [];
        // raising the limit helps only when the facts of the host asked about were cut; less relevant ones are noise
        const cut = (e.data.named_given ?? 0) < (e.data.named_available ?? 0);
        const left = (e.data.available ?? 0) - e.data.facts;
        const text = `🧠 ${e.data.facts} fact${e.data.facts === 1 ? '' : 's'}`
          + (rec.length ? ` · ${rec.length} recipe${rec.length === 1 ? '' : 's'}` : '')
          + (docs.length ? ` · ${docs.length} document${docs.length === 1 ? '' : 's'}` : '') + ' from memory'
          + (cut ? ` (limit reached: ${e.data.named_available! - e.data.named_given!} facts of the host you named left out, raise it in Configuration › General)`
            : more ? ` (${left} less relevant left out)` : '');
        const groups = new Map<string, MemUsed[]>();
        for (const f of e.data.items ?? []) groups.set(f.entity, [...(groups.get(f.entity) ?? []), f]);
        st.push(groups.size || rec.length || docs.length
          ? { kind: 'memory', text, facts: [...groups].map(([entity, items]) => ({ entity, items })), recipes: rec, documents: docs }
          : { kind: 'meta', text });   // chats saved before the list existed
        break;
      }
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
        st.patch(e.data.id, { done: true, failed: e.data.error, sec: e.data.sec, result: e.data.result, blocked: e.data.blocked });
        break;
      case 'answer':
        console.debug(`[infrachat] answer at +${((performance.now() - st.t0) / 1000).toFixed(1)}s`);
        st.live.set(''); st.push({ kind: 'bot', text: e.data.text || '(empty response)', html: md(e.data.text || '(empty response)') }); break;
      case 'done': st.push({ kind: 'meta', text: `⏱ ${e.data.sec}s · tokens: ${e.data.in} in, ${e.data.out} out` }); break;
      case 'error': st.live.set(''); st.push({ kind: 'err', text: e.data.message }); break;
    }
  }
}

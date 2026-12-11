import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, MemEntity, MemFact, MemFactInput, MemGraph, MemStatus, MemSuggestion } from './api.service';
import { DocumentsPanel, RecipesPanel } from './knowhow';

interface GNode { id: number; name: string; kind: string; facts: number; x: number; y: number }
interface GEdge { id: number; a: GNode; b: GNode; label: string }
interface Box { x: number; y: number; w: number; h: number }

const KIND_COLOR: Record<string, string> = {
  infrastructure: '#d4a017', host: '#2e9d5b', vm: '#3a7bd5', container: '#7b5cd6', service: '#d0603a',
  network: '#1fa2a8', storage: '#a5673f', cluster: '#c2417d', site: '#6b8e23', user: '#888', other: '#999',
};
const emptyFact = (): MemFactInput =>
  ({ subject: '', kind: 'host', attribute: '', value: '', statement: '', related: '', multi_valued: false, private: false });

/** Force-directed layout of one connected group, centred on 0,0. */
function force(nodes: GNode[], edges: GEdge[]) {
  const n = nodes.length;
  if (n === 1) { nodes[0].x = 0; nodes[0].y = 0; return; }
  nodes.forEach((v, i) => {
    v.x = Math.cos((2 * Math.PI * i) / n) * 30 * Math.sqrt(n);
    v.y = Math.sin((2 * Math.PI * i) / n) * 30 * Math.sqrt(n);
  });
  const K = 90, iters = n > 150 ? 150 : 300;
  for (let it = 0; it < iters; it++) {
    const t = 1 - it / iters;
    const dx = new Map<GNode, number>(), dy = new Map<GNode, number>();
    for (const v of nodes) { dx.set(v, 0); dy.set(v, 0); }
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
      const u = nodes[i], v = nodes[j];
      let ddx = u.x - v.x, ddy = u.y - v.y;
      const d2 = Math.max(ddx * ddx + ddy * ddy, 1);
      const f = (K * K) / d2;
      ddx *= f; ddy *= f;
      dx.set(u, dx.get(u)! + ddx); dy.set(u, dy.get(u)! + ddy);
      dx.set(v, dx.get(v)! - ddx); dy.set(v, dy.get(v)! - ddy);
    }
    for (const e of edges) {
      const ddx = e.a.x - e.b.x, ddy = e.a.y - e.b.y;
      const f = Math.max(Math.hypot(ddx, ddy), 1) / K;   // attraction d²/K along the edge
      dx.set(e.a, dx.get(e.a)! - ddx * f); dy.set(e.a, dy.get(e.a)! - ddy * f);
      dx.set(e.b, dx.get(e.b)! + ddx * f); dy.set(e.b, dy.get(e.b)! + ddy * f);
    }
    for (const v of nodes) {
      const mx = dx.get(v)! - v.x * 0.05, my = dy.get(v)! - v.y * 0.05;
      const m = Math.max(Math.hypot(mx, my), 1), step = Math.min(m, 25 * t + 1);
      v.x += (mx / m) * step; v.y += (my / m) * step;
    }
  }
  const cx = nodes.reduce((a, v) => a + v.x, 0) / n, cy = nodes.reduce((a, v) => a + v.y, 0) / n;
  for (const v of nodes) { v.x -= cx; v.y -= cy; }
}

/** Lay out each connected group on its own, then pack the groups in rows (largest first) so that no
 *  space is wasted between them; entities without links (when shown) fill a grid at the end. */
function layout(g: MemGraph, linkedOnly: boolean): { nodes: GNode[]; edges: GEdge[]; box: Box; hidden: number } {
  const linked = new Set(g.edges.flatMap(e => [e.source, e.target]));
  const src = linkedOnly ? g.nodes.filter(x => linked.has(x.id)) : g.nodes;
  const nodes: GNode[] = src.map(x => ({ ...x, x: 0, y: 0 }));
  const byId = new Map(nodes.map(x => [x.id, x]));
  const edges: GEdge[] = g.edges.filter(e => byId.has(e.source) && byId.has(e.target) && e.source !== e.target)
    .map(e => ({ id: e.id, a: byId.get(e.source)!, b: byId.get(e.target)!, label: e.label }));
  // connected groups (union-find)
  const parent = new Map(nodes.map(v => [v, v]));
  const root = (v: GNode): GNode => { while (parent.get(v) !== v) v = parent.get(v)!; return v; };
  for (const e of edges) parent.set(root(e.a), root(e.b));
  const groups = new Map<GNode, GNode[]>();
  for (const v of nodes) { const r = root(v); groups.set(r, [...(groups.get(r) ?? []), v]); }
  const comps = [...groups.values()].sort((x, y) => y.length - x.length);
  const singles = comps.filter(c => c.length === 1).flat();
  const blocks: { nodes: GNode[]; w: number; h: number }[] = [];
  for (const c of comps.filter(c => c.length > 1)) {
    const set = new Set(c);
    force(c, edges.filter(e => set.has(e.a)));
    const xs = c.map(v => v.x), ys = c.map(v => v.y), pad = 70;
    const x0 = Math.min(...xs) - pad, y0 = Math.min(...ys) - pad;
    for (const v of c) { v.x -= x0; v.y -= y0; }
    blocks.push({ nodes: c, w: Math.max(...xs) - x0 + pad, h: Math.max(...ys) - y0 + pad });
  }
  if (singles.length) {   // a grid of unlinked entities
    const cols = Math.ceil(Math.sqrt(singles.length * 1.6)), cw = 150, ch = 70;
    singles.forEach((v, i) => { v.x = (i % cols) * cw + cw / 2; v.y = Math.floor(i / cols) * ch + ch / 2; });
    blocks.push({ nodes: singles, w: cols * cw, h: Math.ceil(singles.length / cols) * ch });
  }
  // shelf packing, row width ~ the square root of the total area (a bit wider: screens are landscape)
  const area = blocks.reduce((a, b) => a + b.w * b.h, 0);
  const rowW = Math.max(Math.sqrt(area * 1.5), ...blocks.map(b => b.w));
  let x = 0, y = 0, rowH = 0, W = 0;
  for (const b of blocks) {
    if (x > 0 && x + b.w > rowW) { x = 0; y += rowH; rowH = 0; }
    for (const v of b.nodes) { v.x += x; v.y += y; }
    x += b.w; rowH = Math.max(rowH, b.h); W = Math.max(W, x);
  }
  const H = y + rowH;
  return { nodes, edges, box: { x: -20, y: -20, w: Math.max(W, 200) + 40, h: Math.max(H, 150) + 40 }, hidden: g.nodes.length - nodes.length };
}

@Component({
  selector: 'app-memory',
  imports: [FormsModule, RecipesPanel, DocumentsPanel],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="cfg memory">
      <div class="cfg-head">
        <h1>Memory</h1>
        <button type="button" (click)="close.emit()">← Back to chat</button>
      </div>
      <div class="meta">Facts learned from the conversations and given to the model when a request mentions them.
        Shared with every user unless marked 🔒 private. Facts you edit here are never overwritten by the automatic
        extraction.</div>

      @if (st(); as s) {
        <div class="card row">
          @if (!s.enabled) { <span class="err">The memory is turned off (Configuration › General).</span> }
          <span><b>{{ s.facts }}</b> facts · <b>{{ s.entities }}</b> entities · <b>{{ s.recipes }}</b> recipes · <b>{{ s.documents }}</b> documents</span>
          <span class="meta">history read: {{ s.scanned }}/{{ s.chats }} chats{{ s.errors ? ' · ' + s.errors + ' with errors' : '' }}</span>
          @if (s.queued) { <span class="meta">⏳ reading {{ s.queued }} chat{{ s.queued === 1 ? '' : 's' }}…</span> }
          <span class="meta">model: {{ s.provider }} / {{ s.model }}</span>
          <span class="grow"></span>
          <button type="button" [disabled]="!s.enabled || busy()" (click)="rescan(false)" title="Read the messages not read yet (and the chats read by an older version of the extractor)">Read new messages</button>
          <button type="button" [disabled]="!s.enabled || busy()" (click)="rescan(true)" title="Read every chat again from the start">Re-read all history</button>
          <a class="btn" href="/api/memory/export" download title="Download the memory as JSON (shared facts and your private ones)">⬇ Export</a>
          <button type="button" [disabled]="busy()" (click)="file.click()" title="Merge a memory export into this one">⬆ Import</button>
          <input #file type="file" accept=".json,application/json" hidden (change)="importFile(file)">
          @if (s.last_error) { <div class="meta err" style="flex-basis:100%">last error: {{ s.last_error }}</div> }
        </div>
      }
      @if (msg(); as m) { <div class="note" [class.bad]="!m.ok">{{ m.text }}</div> }

      <div class="tabs" role="tablist">
        <button type="button" class="tab" [class.active]="mode() === 'list'" (click)="mode.set('list')">Facts</button>
        <button type="button" class="tab" [class.active]="mode() === 'recipes'" (click)="mode.set('recipes')">Recipes</button>
        <button type="button" class="tab" [class.active]="mode() === 'documents'" (click)="mode.set('documents')">Documents</button>
        <button type="button" class="tab" [class.active]="mode() === 'graph'" (click)="showGraph()">Graph</button>
        <button type="button" class="tab" [class.active]="mode() === 'cleanup'" (click)="showCleanup()">Cleanup{{ sugg()?.length ? ' (' + sugg()!.length + ')' : '' }}</button>
      </div>

      @if (mode() === 'recipes') { <app-recipes (changed)="status()" (run)="run.emit($event)" /> }
      @if (mode() === 'documents') { <app-documents (changed)="status()" /> }

      @if (mode() === 'recipes' || mode() === 'documents') {
      } @else if (mode() === 'cleanup') {
        <div class="meta">Suggested fixes: facts marked 👎 wrong, near-duplicates (same value under two names) and general
          facts that are really about one host. Nothing changes until you apply a suggestion.</div>
        @if (sugg(); as list) {
          @if (list.length) {
            <div class="row"><span class="grow"></span>
              <button type="button" [disabled]="busy()" (click)="applyAll()">Apply all {{ list.length }}</button></div>
            @for (x of list; track x.op.fact) {
              <div class="card sugg">
                <span class="badge">{{ x.type === 'wrong' ? '👎 wrong' : x.type === 'duplicate' ? 'duplicate' : 'misplaced' }}</span>
                <div class="grow">
                  @for (f of x.facts; track f.id; let i = $index) {
                    <div class="mono" [class.meta]="x.type === 'duplicate' && i === 0">{{ f.entity }} · {{ f.attribute }} = {{ f.value }}
                      @if (x.type === 'duplicate') { <span class="meta">{{ i === 0 ? '(kept)' : '(removed)' }}</span> }</div>
                  }
                  <div class="meta">{{ x.text }}</div>
                </div>
                <button type="button" class="mini primary" [disabled]="busy()" (click)="applyOne(x)">{{ x.op.op === 'move' ? 'Move' : 'Delete' }}</button>
                @if (x.type === 'wrong') { <button type="button" class="mini" [disabled]="busy()" (click)="confirmRight(x.op.fact)" title="The fact is right after all: give it to the model again">It's right</button> }
              </div>
            }
          } @else { <div class="meta">nothing to clean up 👍</div> }
        } @else { <div class="meta">loading…</div> }
      } @else if (mode() === 'list') {
        <form class="card auditbar" (submit)="$event.preventDefault(); load()">
          <input class="grow" name="q" [(ngModel)]="q" placeholder="Search host, IP, service, attribute…" aria-label="Search">
          <select name="kind" [(ngModel)]="kind" (change)="load()" aria-label="Kind"><option value="">all kinds</option>
            @for (k of kinds(); track k) { <option [value]="k">{{ k }}</option> }</select>
          <select name="scope" [(ngModel)]="scope" (change)="load()" aria-label="Visibility">
            <option value="">shared and private</option><option value="shared">shared</option><option value="private">🔒 private</option></select>
          <button class="primary" type="submit">Search</button>
          <button type="button" (click)="q = ''; kind = ''; scope = ''; load()">Reset</button>
        </form>

        <details class="card">
          <summary>＋ Add a fact</summary>
          <div class="memform">
            <input [(ngModel)]="nf.subject" placeholder="subject (host, VM, service… or infrastructure)" aria-label="Subject">
            <select [(ngModel)]="nf.kind" aria-label="Kind">@for (k of kinds(); track k) { <option [value]="k">{{ k }}</option> }</select>
            <input [(ngModel)]="nf.attribute" placeholder="attribute (ip, dns_servers, http_proxy…)" aria-label="Attribute">
            <input [(ngModel)]="nf.value" placeholder="value" aria-label="Value">
            <input class="wide" [(ngModel)]="nf.statement" placeholder="the fact as a sentence (optional)" aria-label="Statement">
            <input [(ngModel)]="nf.related" placeholder="related entity (optional, links the graph)" aria-label="Related entity">
            <label class="check meta"><input type="checkbox" [(ngModel)]="nf.multi_valued"> several values allowed</label>
            <label class="check meta"><input type="checkbox" [(ngModel)]="nf.private"> 🔒 private</label>
            <button type="button" class="primary" [disabled]="busy() || !nf.subject || !nf.attribute || !nf.value" (click)="add()">Add</button>
          </div>
        </details>

        @for (e of entities(); track e.id) {
          <div class="card ment">
            @if (editEnt() === e.id) {
              <div class="row">
                <input [(ngModel)]="ed.name" aria-label="Name">
                <select [(ngModel)]="ed.kind" aria-label="Kind">@for (k of kinds(); track k) { <option [value]="k">{{ k }}</option> }</select>
                <input class="grow" [(ngModel)]="ed.aliases" placeholder="aliases, comma separated" aria-label="Aliases">
                <button type="button" class="mini primary" (click)="saveEntity(e)">Save</button>
                <button type="button" class="mini" (click)="editEnt.set(0)">Cancel</button>
              </div>
            } @else {
              <div class="row">
                <span class="dot" [style.background]="color(e.kind)"></span>
                <b>{{ e.name }}</b><span class="badge">{{ e.kind }}</span>
                @if (e.aliases.length) { <span class="meta">aka {{ e.aliases.join(', ') }}</span> }
                <span class="grow"></span>
                <button type="button" class="mini" title="Rename, change kind or aliases" (click)="startEntity(e)">✎</button>
                <button type="button" class="mini danger" title="Delete the entity and its facts" (click)="removeEntity(e)">✕</button>
              </div>
            }
            @if (e.facts.length) {
              <table class="kv mfacts">
                @for (f of e.facts; track f.id) {
                  @if (editFact() === f.id) {
                    <tr><td colspan="3"><div class="memform">
                      <input [(ngModel)]="fd.attribute" aria-label="Attribute">
                      <input [(ngModel)]="fd.value" aria-label="Value">
                      <input class="wide" [(ngModel)]="fd.statement" aria-label="Statement">
                      <input [(ngModel)]="fd.related" placeholder="related entity" aria-label="Related entity">
                      <button type="button" class="mini primary" (click)="saveFact(f)">Save</button>
                      <button type="button" class="mini" (click)="editFact.set(0)">Cancel</button>
                    </div></td></tr>
                  } @else {
                    <tr [title]="f.statement" [class.wrong]="f.disputed">
                      <td class="mono">{{ f.attribute }}</td>
                      <td><span class="mono">{{ f.value }}</span>
                        @if (f.target && f.target !== f.value) { <span class="meta"> → {{ f.target }}</span> }
                        <div class="meta">{{ f.statement }}
                          @if (f.previous) { <span title="previous value"> (was {{ f.previous }})</span> }</div></td>
                      <td class="macts">
                        @if (f.disputed) { <span class="badge err" [title]="'marked wrong' + (f.disputed_by ? ' by ' + f.disputed_by : '') + ': not given to the model'">👎 wrong</span>
                          <button type="button" class="mini" title="The fact is right: give it to the model again" (click)="confirmRight(f.id)">↶</button> }
                        @else if (f.stale) { <span class="badge" title="Not confirmed for a long time: possibly outdated (the model is told to verify it)">⏳ old</span> }
                        @if (f.private) { <span class="badge" title="Visible only to you">🔒</span> }
                        <span class="badge" [title]="srcTitle(f)">{{ f.source === 'extract' ? 'learned' : f.source === 'chat' ? 'chat' : 'manual' }}</span>
                        <button type="button" class="mini" title="Edit" (click)="startFact(f)">✎</button>
                        <button type="button" class="mini" [title]="f.private ? 'Share with everyone' : 'Make private (only you will see it)'"
                          (click)="togglePrivate(f)">{{ f.private ? '🌐' : '🔒' }}</button>
                        <button type="button" class="mini danger" title="Delete" (click)="removeFact(f)">✕</button>
                      </td>
                    </tr>
                  }
                }
              </table>
            } @else { <div class="meta">no facts of its own: other facts point to it</div> }
          </div>
        } @empty { <div class="meta">{{ loaded() ? 'no facts yet: they are learned from the conversations' : 'loading…' }}</div> }
      } @else {
        @if (graph(); as g) {
          @if (g.nodes.length) {
            <div class="card mgraph">
              <div class="row gtools">
                <button type="button" class="mini" title="Zoom in" (click)="zoom(1 / 1.4)">＋</button>
                <button type="button" class="mini" title="Zoom out" (click)="zoom(1.4)">－</button>
                <button type="button" class="mini" title="Fit the whole graph" (click)="fit()">⤢ fit</button>
                <label class="check meta"><input type="checkbox" [checked]="linkedOnly()" (change)="toggleLinked()"> only linked entities</label>
                @if (g.hidden) { <span class="meta">{{ g.hidden }} without links hidden</span> }
                <span class="grow"></span>
                <input class="gfind" [(ngModel)]="find" (keydown.enter)="locate()" placeholder="find an entity…" aria-label="Find an entity" list="gnames">
                <datalist id="gnames">@for (v of g.nodes; track v.id) { <option [value]="v.name"></option> }</datalist>
                <button type="button" class="mini" (click)="locate()">go</button>
              </div>
              <svg #svg [attr.viewBox]="viewBox()" role="img" aria-label="Graph of the entities and their relations"
                [class.panning]="panning()" (wheel)="onWheel($event, svg)" (pointerdown)="onDown($event)"
                (pointermove)="onMove($event, svg)" (pointerup)="onUp()" (pointerleave)="onUp()">
                @for (e of g.edges; track e.id) {
                  <line [attr.x1]="e.a.x" [attr.y1]="e.a.y" [attr.x2]="e.b.x" [attr.y2]="e.b.y" class="gedge"
                    [class.hot]="hot() === e.a.id || hot() === e.b.id" [attr.stroke-width]="1.5 * scale()"></line>
                  @if (scale() < 1.2 || hot() === e.a.id || hot() === e.b.id) {
                    <text [attr.x]="(e.a.x + e.b.x) / 2" [attr.y]="(e.a.y + e.b.y) / 2 - 3 * scale()" class="glabel"
                      [attr.font-size]="10 * scale()">{{ e.label }}</text>
                  }
                }
                @for (v of g.nodes; track v.id) {
                  <g class="gnode" [class.hot]="hot() === v.id" (click)="pick(v)" (mouseenter)="hot.set(v.id)" (mouseleave)="hot.set(0)"
                    tabindex="0" (keydown.enter)="focus(v.name)">
                    <title>{{ v.name }} ({{ v.kind }}) — {{ v.facts }} facts · click to see them</title>
                    <circle [attr.cx]="v.x" [attr.cy]="v.y" [attr.r]="6 + Math.min(v.facts, 12)" [attr.fill]="color(v.kind)"></circle>
                    <text [attr.x]="v.x" [attr.y]="v.y + 6 + Math.min(v.facts, 12) + 13 * scale()" class="gname"
                      [attr.font-size]="12 * scale()">{{ v.name }}</text>
                  </g>
                }
              </svg>
              <div class="row meta">
                @for (k of usedKinds(); track k) { <span><span class="dot" [style.background]="color(k)"></span> {{ k }}</span> }
                <span class="grow"></span><span>wheel or ＋/－ to zoom · drag to move · click an entity to see its facts</span>
              </div>
            </div>
          } @else { <div class="meta">nothing to draw yet</div> }
        } @else { <div class="meta">loading…</div> }
      }
    </div>`,
})
export class MemoryPage {
  private api = inject(ApiService);
  close = output<void>();
  /** A request to start in a new conversation (e.g. apply a recipe to servers). */
  run = output<string>();
  protected readonly Math = Math;

  mode = signal<'list' | 'graph' | 'recipes' | 'documents' | 'cleanup'>('list');
  sugg = signal<MemSuggestion[] | null>(null);
  st = signal<MemStatus | null>(null);
  entities = signal<MemEntity[]>([]);
  kinds = signal<string[]>([]);
  loaded = signal(false);
  graph = signal<ReturnType<typeof layout> | null>(null);
  private raw: MemGraph | null = null;
  linkedOnly = signal(true);
  view = signal<Box>({ x: 0, y: 0, w: 1, h: 1 });
  viewBox = computed(() => { const v = this.view(); return `${v.x} ${v.y} ${v.w} ${v.h}`; });
  /** Graph units per screen pixel: text and strokes are multiplied by it so they keep their size whatever the zoom. */
  private px = signal({ w: 800, h: 560 });
  scale = computed(() => { const v = this.view(), p = this.px(); return Math.max(v.w / p.w, v.h / p.h); });
  hot = signal(0);
  panning = signal(false);
  find = '';
  private drag: { x: number; y: number; moved: boolean } | null = null;
  private dragged = false;
  usedKinds = computed(() => [...new Set((this.graph()?.nodes ?? []).map(n => n.kind))].sort());
  msg = signal<{ ok: boolean; text: string } | null>(null);
  busy = signal(false);
  editEnt = signal(0);
  editFact = signal(0);
  q = ''; kind = ''; scope = '';
  nf: MemFactInput = emptyFact();
  ed = { name: '', kind: '', aliases: '' };
  fd = { attribute: '', value: '', statement: '', related: '' };
  private timer: ReturnType<typeof setInterval> | null = null;

  constructor() {
    this.load();
    this.status();
    this.api.memoryCleanup().then(r => this.sugg.set(r.suggestions)).catch(() => undefined);   // count in the tab
    this.timer = setInterval(() => this.status(), 4000);
    inject(DestroyRef).onDestroy(() => { if (this.timer) clearInterval(this.timer); });
  }

  color(kind: string) { return KIND_COLOR[kind] ?? KIND_COLOR['other']; }
  srcTitle(f: MemFact) {
    const when = new Date(f.updated * 1000).toLocaleString(undefined, { hour12: false });
    const how = f.source === 'extract' ? 'learned from a conversation' : f.source === 'chat' ? 'saved by the model during a chat' : 'entered by hand';
    return `${how}${f.author ? ' (' + f.author + ')' : ''}, ${when} · confidence ${Math.round(f.confidence * 100)}% · seen ${f.seen}×`;
  }

  async status() {
    try {
      const before = this.st()?.facts;
      const s = await this.api.memoryStatus();
      this.st.set(s);
      if (before !== undefined && before !== s.facts && !this.editEnt() && !this.editFact()) this.refresh();
    } catch { /* shown by load() */ }
  }

  async load() {
    try {
      const r = await this.api.memory(this.q.trim(), this.kind, this.scope);
      this.entities.set(r.entities); this.kinds.set(r.kinds); this.loaded.set(true);
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  private refresh() { return this.mode() === 'graph' ? this.showGraph() : this.mode() === 'list' ? this.load() : undefined; }

  async showGraph() {
    this.mode.set('graph');
    try { this.raw = await this.api.memoryGraph(); this.draw(); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  private draw() {
    if (!this.raw) return;
    const g = layout(this.raw, this.linkedOnly());
    this.graph.set(g);
    this.view.set({ ...g.box });
    setTimeout(() => this.measure());
  }

  private measure(svg?: Element | null) {
    const el = svg ?? document.querySelector<Element>('.mgraph svg');
    const r = el?.getBoundingClientRect();
    if (r && r.width > 0 && (r.width !== this.px().w || r.height !== this.px().h)) this.px.set({ w: r.width, h: r.height });
  }

  toggleLinked() { this.linkedOnly.update(v => !v); this.draw(); }
  fit() { const g = this.graph(); if (g) this.view.set({ ...g.box }); }

  /** Zoom by `f` (<1 in, >1 out) around a point of the graph (default: the centre of the view). */
  zoom(f: number, cx?: number, cy?: number) {
    const v = this.view(), g = this.graph();
    if (!g) return;
    const w = Math.min(Math.max(v.w * f, 60), g.box.w * 4), k = w / v.w;
    const px = cx ?? v.x + v.w / 2, py = cy ?? v.y + v.h / 2;
    this.view.set({ x: px - (px - v.x) * k, y: py - (py - v.y) * k, w, h: v.h * k });
  }

  /** Graph coordinates of a mouse event (the SVG keeps the aspect ratio: xMidYMid meet). */
  private point(ev: MouseEvent, svg: Element) {
    this.measure(svg);
    const r = svg.getBoundingClientRect(), v = this.view();
    const s = Math.max(v.w / r.width, v.h / r.height);
    return { x: v.x + v.w / 2 + (ev.clientX - r.left - r.width / 2) * s,
             y: v.y + v.h / 2 + (ev.clientY - r.top - r.height / 2) * s, s };
  }

  onWheel(ev: WheelEvent, svg: Element) {
    ev.preventDefault();
    const p = this.point(ev, svg);
    this.zoom(Math.exp(Math.sign(ev.deltaY) * Math.min(Math.abs(ev.deltaY), 120) / 300), p.x, p.y);
  }

  onDown(ev: PointerEvent) {
    if (ev.button !== 0) return;
    this.drag = { x: ev.clientX, y: ev.clientY, moved: false };
    this.dragged = false;
  }

  onMove(ev: PointerEvent, svg: Element) {
    const d = this.drag;
    if (!d) return;
    const dx = ev.clientX - d.x, dy = ev.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) < 4) return;   // a click, not a drag
    if (!d.moved) { d.moved = true; this.panning.set(true); svg.setPointerCapture(ev.pointerId); }
    const s = this.point(ev, svg).s, v = this.view();
    this.view.set({ ...v, x: v.x - dx * s, y: v.y - dy * s });
    d.x = ev.clientX; d.y = ev.clientY;
  }

  onUp() {
    if (this.drag?.moved) this.dragged = true;
    this.drag = null;
    this.panning.set(false);
  }

  pick(v: GNode) {
    if (this.dragged) { this.dragged = false; return; }   // end of a pan, not a click
    this.focus(v.name);
  }

  /** Centre and zoom on the entity typed in the search box. */
  locate() {
    const g = this.graph(), q = this.find.trim().toLowerCase();
    if (!g || !q) return;
    const v = g.nodes.find(n => n.name.toLowerCase() === q) ?? g.nodes.find(n => n.name.toLowerCase().includes(q));
    if (!v) {
      const hidden = this.raw?.nodes.some(n => n.name.toLowerCase().includes(q));
      this.msg.set({ ok: false, text: hidden ? `"${this.find}" has no links: untick "only linked entities"` : `"${this.find}" not found` });
      return;
    }
    const w = Math.min(g.box.w, 500), h = w * g.box.h / g.box.w;
    this.view.set({ x: v.x - w / 2, y: v.y - h / 2, w, h });
    this.hot.set(v.id);
  }

  async importFile(input: HTMLInputElement) {
    const f = input.files?.[0];
    input.value = '';
    if (!f) return;
    if (!confirm(`Merge "${f.name}" into the memory? New facts are added, the ones already known are kept.`)) return;
    return this.act('', async () => {
      const r = await this.api.memoryImport(await f.text());
      this.msg.set({ ok: true, text: `Imported ${r.facts} facts, ${r.entities} entities, ${r.recipes} recipes and ${r.documents} documents` +
        (r.unchanged ? ` · ${r.unchanged} already known` : '') + (r.skipped ? ` · ${r.skipped} skipped` : '') });
      if (this.mode() === 'graph') await this.showGraph();
    });
  }

  async showCleanup() {
    this.mode.set('cleanup');
    try { this.sugg.set((await this.api.memoryCleanup()).suggestions); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  applyOne(x: MemSuggestion) {
    return this.act(x.op.op === 'move' ? `Moved to ${x.op.entity}` : 'Fact deleted',
      async () => { await this.api.applyCleanup(x.op); await this.showCleanup(); });
  }

  applyAll() {
    const list = this.sugg() ?? [];
    if (!confirm(`Apply all ${list.length} suggestions? Deleted facts cannot be restored.`)) return;
    return this.act(`${list.length} suggestions applied`, async () => {
      for (const x of list) { try { await this.api.applyCleanup(x.op); } catch { /* already gone */ } }
      await this.showCleanup();
    });
  }

  confirmRight(id: number) {
    return this.act('The fact is given to the model again', async () => {
      await this.api.disputeFact(id, false);
      if (this.mode() === 'cleanup') await this.showCleanup();
    });
  }

  focus(name: string) { this.q = name; this.kind = ''; this.scope = ''; this.mode.set('list'); this.load(); }

  private async act(ok: string, fn: () => Promise<unknown>) {
    this.busy.set(true);
    try { await fn(); this.msg.set(ok ? { ok: true, text: ok } : null); await this.load(); this.status(); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }

  rescan(all: boolean) {
    if (all && !confirm('Read every conversation again from the start? Facts, recipes and documents are kept and refreshed; it costs one model call per chat or more.')) return;
    return this.act('', async () => {
      const r = await this.api.memoryRescan(all);
      this.msg.set({ ok: true, text: r.queued ? `${r.queued} chats queued` : 'nothing new to read' });
    });
  }

  add() {
    return this.act('Fact added', async () => { await this.api.addFact(this.nf); this.nf = { ...emptyFact(), kind: this.nf.kind }; });
  }

  startEntity(e: MemEntity) { this.ed = { name: e.name, kind: e.kind, aliases: e.aliases.join(', ') }; this.editEnt.set(e.id); }
  saveEntity(e: MemEntity) {
    return this.act('', async () => { await this.api.editEntity(e.id, this.ed); this.editEnt.set(0); });
  }
  removeEntity(e: MemEntity) {
    if (!confirm(`Delete ${e.name} and its ${e.facts.length} facts?`)) return;
    return this.act(`${e.name} deleted`, () => this.api.deleteEntity(e.id));
  }

  startFact(f: MemFact) {
    this.fd = { attribute: f.attribute, value: f.value, statement: f.statement, related: f.target ?? '' };
    this.editFact.set(f.id);
  }
  saveFact(f: MemFact) {
    return this.act('', async () => { await this.api.editFact(f.id, this.fd); this.editFact.set(0); });
  }
  togglePrivate(f: MemFact) {
    return this.act(f.private ? 'Fact shared with everyone' : 'Fact is now private: only you see it',
      () => this.api.editFact(f.id, { private: !f.private }));
  }
  removeFact(f: MemFact) {
    if (!confirm(`Delete "${f.attribute} = ${f.value}"?`)) return;
    return this.act('Fact deleted', () => this.api.deleteFact(f.id));
  }
}

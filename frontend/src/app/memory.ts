import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, MemEntity, MemFact, MemFactInput, MemGraph, MemStatus } from './api.service';

interface GNode { id: number; name: string; kind: string; facts: number; x: number; y: number }
interface GEdge { id: number; a: GNode; b: GNode; label: string }

const KIND_COLOR: Record<string, string> = {
  infrastructure: '#d4a017', host: '#2e9d5b', vm: '#3a7bd5', container: '#7b5cd6', service: '#d0603a',
  network: '#1fa2a8', storage: '#a5673f', cluster: '#c2417d', site: '#6b8e23', user: '#888', other: '#999',
};
const emptyFact = (): MemFactInput =>
  ({ subject: '', kind: 'host', attribute: '', value: '', statement: '', related: '', multi_valued: false, private: false });

/** Force-directed layout, computed once (the graph is small: tens to a few hundred entities). */
function layout(g: MemGraph): { nodes: GNode[]; edges: GEdge[]; box: string } {
  const n = g.nodes.length;
  const nodes: GNode[] = g.nodes.map((x, i) => ({
    ...x, x: Math.cos((2 * Math.PI * i) / Math.max(n, 1)) * 40 * Math.sqrt(n + 1),
    y: Math.sin((2 * Math.PI * i) / Math.max(n, 1)) * 40 * Math.sqrt(n + 1),
  }));
  const byId = new Map(nodes.map(x => [x.id, x]));
  const edges: GEdge[] = g.edges.filter(e => byId.has(e.source) && byId.has(e.target))
    .map(e => ({ id: e.id, a: byId.get(e.source)!, b: byId.get(e.target)!, label: e.label }));
  const K = 90;
  for (let it = 0; it < 300; it++) {
    const t = 1 - it / 300;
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
    for (const v of nodes) {   // gravity keeps unconnected nodes on screen
      const mx = dx.get(v)! - v.x * 0.02, my = dy.get(v)! - v.y * 0.02;
      const m = Math.max(Math.hypot(mx, my), 1), step = Math.min(m, 25 * t + 1);
      v.x += (mx / m) * step; v.y += (my / m) * step;
    }
  }
  const xs = nodes.map(v => v.x), ys = nodes.map(v => v.y);
  const pad = 80;
  const x0 = Math.min(0, ...xs) - pad, y0 = Math.min(0, ...ys) - pad;
  const w = Math.max(...xs, 0) - x0 + pad, h = Math.max(...ys, 0) - y0 + pad;
  return { nodes, edges, box: `${x0} ${y0} ${w} ${h}` };
}

@Component({
  selector: 'app-memory',
  imports: [FormsModule],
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
          <span><b>{{ s.facts }}</b> facts · <b>{{ s.entities }}</b> entities</span>
          <span class="meta">history read: {{ s.scanned }}/{{ s.chats }} chats{{ s.errors ? ' · ' + s.errors + ' with errors' : '' }}</span>
          @if (s.queued) { <span class="meta">⏳ reading {{ s.queued }} chat{{ s.queued === 1 ? '' : 's' }}…</span> }
          <span class="meta">model: {{ s.provider }} / {{ s.model }}</span>
          <span class="grow"></span>
          <button type="button" [disabled]="!s.enabled || busy()" (click)="rescan(false)" title="Read the messages not read yet">Read new messages</button>
          <button type="button" [disabled]="!s.enabled || busy()" (click)="rescan(true)" title="Read every chat again from the start">Re-read all history</button>
          @if (s.last_error) { <div class="meta err" style="flex-basis:100%">last error: {{ s.last_error }}</div> }
        </div>
      }
      @if (msg(); as m) { <div class="note" [class.bad]="!m.ok">{{ m.text }}</div> }

      <div class="tabs" role="tablist">
        <button type="button" class="tab" [class.active]="mode() === 'list'" (click)="mode.set('list')">Facts</button>
        <button type="button" class="tab" [class.active]="mode() === 'graph'" (click)="showGraph()">Graph</button>
      </div>

      @if (mode() === 'list') {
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
                    <tr [title]="f.statement">
                      <td class="mono">{{ f.attribute }}</td>
                      <td><span class="mono">{{ f.value }}</span>
                        @if (f.target && f.target !== f.value) { <span class="meta"> → {{ f.target }}</span> }
                        <div class="meta">{{ f.statement }}
                          @if (f.previous) { <span title="previous value"> (was {{ f.previous }})</span> }</div></td>
                      <td class="macts">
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
              <svg [attr.viewBox]="g.box" role="img" aria-label="Graph of the entities and their relations">
                @for (e of g.edges; track e.id) {
                  <line [attr.x1]="e.a.x" [attr.y1]="e.a.y" [attr.x2]="e.b.x" [attr.y2]="e.b.y" class="gedge"></line>
                  <text [attr.x]="(e.a.x + e.b.x) / 2" [attr.y]="(e.a.y + e.b.y) / 2 - 3" class="glabel">{{ e.label }}</text>
                }
                @for (v of g.nodes; track v.id) {
                  <g class="gnode" (click)="focus(v.name)" tabindex="0" (keydown.enter)="focus(v.name)">
                    <title>{{ v.name }} ({{ v.kind }}) — {{ v.facts }} facts</title>
                    <circle [attr.cx]="v.x" [attr.cy]="v.y" [attr.r]="6 + Math.min(v.facts, 12)" [attr.fill]="color(v.kind)"></circle>
                    <text [attr.x]="v.x" [attr.y]="v.y + 20 + Math.min(v.facts, 12)" class="gname">{{ v.name }}</text>
                  </g>
                }
              </svg>
              <div class="row meta">
                @for (k of usedKinds(); track k) { <span><span class="dot" [style.background]="color(k)"></span> {{ k }}</span> }
                <span class="grow"></span><span>click an entity to see its facts</span>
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
  protected readonly Math = Math;

  mode = signal<'list' | 'graph'>('list');
  st = signal<MemStatus | null>(null);
  entities = signal<MemEntity[]>([]);
  kinds = signal<string[]>([]);
  loaded = signal(false);
  graph = signal<ReturnType<typeof layout> | null>(null);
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

  private refresh() { return this.mode() === 'graph' ? this.showGraph() : this.load(); }

  async showGraph() {
    this.mode.set('graph');
    try { this.graph.set(layout(await this.api.memoryGraph())); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  focus(name: string) { this.q = name; this.kind = ''; this.scope = ''; this.mode.set('list'); this.load(); }

  private async act(ok: string, fn: () => Promise<unknown>) {
    this.busy.set(true);
    try { await fn(); this.msg.set(ok ? { ok: true, text: ok } : null); await this.load(); this.status(); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }

  rescan(all: boolean) {
    if (all && !confirm('Read every conversation again from the start? Facts are kept and refreshed; it costs one model call per chat or more.')) return;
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

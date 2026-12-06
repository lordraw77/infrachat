import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, AuditFilters, AuditItem } from './api.service';

interface Day { label: string; items: AuditItem[] }

@Component({
  selector: 'app-audit',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="cfg audit">
      <div class="cfg-head">
        <h1>Audit trail</h1>
        <button type="button" (click)="close.emit()">← Back to chat</button>
      </div>
      <div class="meta">Every sign-in, message, model call, tool call and configuration change, by every user, in one
        append-only timeline. Entries cannot be edited or deleted. Secrets are masked.</div>

      <form class="card auditbar" (submit)="$event.preventDefault(); apply()">
        <input class="grow" name="q" [(ngModel)]="f.q" placeholder="Search user, action, target, details…" aria-label="Search">
        <select name="user" [(ngModel)]="f.user" aria-label="User"><option value="">all users</option>
          @for (x of facets().users; track x) { <option [value]="x">{{ x }}</option> }</select>
        <select name="category" [(ngModel)]="f.category" aria-label="Category"><option value="">all categories</option>
          @for (x of facets().categories; track x) { <option [value]="x">{{ x }}</option> }</select>
        <select name="action" [(ngModel)]="f.action" aria-label="Action"><option value="">all actions</option>
          @for (x of facets().actions; track x) { <option [value]="x">{{ x }}</option> }</select>
        <select name="status" [(ngModel)]="f.status" aria-label="Status"><option value="">any status</option>
          @for (x of facets().statuses; track x) { <option [value]="x">{{ x }}</option> }</select>
        <label class="meta">from <input name="since" type="datetime-local" [(ngModel)]="since"></label>
        <label class="meta">to <input name="until" type="datetime-local" [(ngModel)]="until"></label>
        <button class="primary" type="submit">Search</button>
        <button type="button" (click)="reset()">Reset</button>
      </form>

      <div class="row">
        <span class="meta">{{ total() }} event{{ total() === 1 ? '' : 's' }}@if (f.chat) { · chat <span class="mono">{{ f.chat }}</span>
          <button type="button" class="mini" (click)="f.chat = ''; apply()">✕</button> }</span>
        <span class="grow"></span>
        <label class="check meta"><input type="checkbox" [checked]="live()" (change)="toggleLive()"> live (5 s)</label>
        <button type="button" (click)="load()">Refresh</button>
        <a class="btn" [href]="exportUrl('csv')" download>Export CSV</a>
        <a class="btn" [href]="exportUrl('json')" download>Export JSON</a>
      </div>
      @if (error()) { <div class="note bad">{{ error() }}</div> }

      @for (d of days(); track d.label) {
        <h2>{{ d.label }}</h2>
        <div class="timeline">
          @for (i of d.items; track i.id) {
            <div class="ev" [class.open]="open() === i.id">
              <button type="button" class="evhead" (click)="open.set(open() === i.id ? 0 : i.id)" [attr.aria-expanded]="open() === i.id">
                <span class="when mono">{{ time(i.ts) }}</span>
                <span class="who">{{ i.user || '—' }}</span>
                <span class="badge cat-{{ i.category }}">{{ i.category }}</span>
                <span class="act mono">{{ i.action }}</span>
                <span class="tgt">{{ i.target }}</span>
                @if (i.duration_ms !== null) { <span class="meta">{{ dur(i.duration_ms) }}</span> }
                <span class="st st-{{ i.status }}">{{ i.status }}</span>
              </button>
              @if (open() === i.id) {
                <div class="evbody">
                  <table class="kv">
                    <tr><td>time</td><td>{{ full(i.ts) }} (#{{ i.id }})</td></tr>
                    <tr><td>user</td><td>{{ i.user || '—' }}</td></tr>
                    <tr><td>address</td><td>{{ i.ip || '—' }}</td></tr>
                    <tr><td>browser</td><td>{{ i.ua || '—' }}</td></tr>
                    <tr><td>session</td><td class="mono">{{ i.session || '—' }}</td></tr>
                    @if (i.chat) { <tr><td>chat</td><td class="mono">{{ i.chat }}
                      <button type="button" class="mini" (click)="filterChat(i.chat)">show only this chat</button></td></tr> }
                  </table>
                  @if (i.detail) { <pre class="res mono">{{ pretty(i.detail) }}</pre> }
                </div>
              }
            </div>
          }
        </div>
      } @empty { <div class="meta">no events match</div> }
      @if (next()) { <button type="button" (click)="more()">Load older events</button> }
    </div>`,
})
export class AuditPage {
  private api = inject(ApiService);
  close = output<void>();

  f: AuditFilters = { q: '', user: '', category: '', action: '', status: '', chat: '' };
  since = ''; until = '';
  items = signal<AuditItem[]>([]);
  total = signal(0);
  next = signal<number | null>(null);
  open = signal(0);
  live = signal(false);
  error = signal('');
  facets = signal<{ users: string[]; categories: string[]; actions: string[]; statuses: string[] }>(
    { users: [], categories: [], actions: [], statuses: [] });
  private timer: ReturnType<typeof setInterval> | null = null;

  days = computed<Day[]>(() => {
    const out: Day[] = [];
    for (const i of this.items()) {
      const label = new Date(i.ts * 1000).toLocaleDateString(undefined, { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' });
      const last = out[out.length - 1];
      if (last && last.label === label) last.items.push(i); else out.push({ label, items: [i] });
    }
    return out;
  });

  constructor() {
    inject(DestroyRef).onDestroy(() => this.stopLive());
    this.api.auditFacets().then(x => this.facets.set(x)).catch(() => undefined);
    this.load();
  }

  private filters(): AuditFilters {
    const secs = (v: string) => (v ? String(new Date(v).getTime() / 1000) : '');
    return { ...this.f, since: secs(this.since), until: secs(this.until) };
  }

  async load() {
    try {
      const r = await this.api.audit(this.filters());
      this.items.set(r.items); this.total.set(r.total); this.next.set(r.next); this.error.set('');
      this.api.auditFacets().then(x => this.facets.set(x)).catch(() => undefined);
    } catch (e) { this.error.set((e as Error).message); }
  }

  async more() {
    const before = this.next();
    if (!before) return;
    try {
      const r = await this.api.audit(this.filters(), before);
      this.items.update(a => [...a, ...r.items]); this.next.set(r.next);
    } catch (e) { this.error.set((e as Error).message); }
  }

  apply() { this.open.set(0); return this.load(); }
  reset() { this.f = { q: '', user: '', category: '', action: '', status: '', chat: '' }; this.since = this.until = ''; return this.apply(); }
  filterChat(id: string) { this.f.chat = id; return this.apply(); }

  toggleLive() {
    if (this.live()) { this.stopLive(); return; }
    this.live.set(true);
    this.timer = setInterval(() => this.load(), 5000);
  }
  private stopLive() { if (this.timer) clearInterval(this.timer); this.timer = null; this.live.set(false); }

  exportUrl(fmt: 'csv' | 'json') { return this.api.auditExportUrl(this.filters(), fmt); }
  time(ts: number) { return new Date(ts * 1000).toLocaleTimeString(undefined, { hour12: false }); }
  full(ts: number) { return new Date(ts * 1000).toLocaleString(undefined, { hour12: false }); }
  dur(ms: number) { return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`; }
  pretty(v: unknown) { return JSON.stringify(v, null, 2); }
}

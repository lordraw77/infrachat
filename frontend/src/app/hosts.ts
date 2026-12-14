import { ChangeDetectionStrategy, Component, computed, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, HostCall, HostInfo } from './api.service';

/** What was done on each server through InfraChat: the tool calls of the audit trail, by host. */
@Component({
  selector: 'app-hosts',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="cfg hosts">
      <div class="cfg-head">
        <h1>Hosts</h1>
        <button type="button" (click)="close.emit()">← Back to chat</button>
      </div>
      <div class="meta">What was done on each server through InfraChat: every command and tool call, when, by whom and
        from which chat (from the audit trail). <b>Changes</b> are the calls that modify something (installs, edits,
        restarts…), recognised from the command. You can also ask in the chat: <i>"cosa è stato cambiato su vmpyprod01?"</i></div>
      @if (error()) { <div class="note bad">{{ error() }}</div> }

      <div class="hostgrid">
        <aside class="card hostlist">
          <div class="findbox">
            <input class="hostfind" [(ngModel)]="find" placeholder="filter hosts…" aria-label="Filter hosts"
              (keydown.escape)="find = ''">
            @if (find) { <button type="button" class="findclear" (click)="find = ''" title="Clear the filter (Esc)" aria-label="Clear the filter">✕</button> }
          </div>
          <div class="hostitems">
            @for (h of filtered(); track h.name) {
              <button type="button" class="hostbtn" [class.active]="h.name === host()" [class.idle]="!h.calls" (click)="pick(h.name)"
                [title]="h.calls ? h.name : h.name + ': no calls recorded yet'">
                <span class="hrow"><span class="hname">{{ h.name }}</span><span class="hago">{{ ago(h.last) }}</span></span>
                @if (h.calls) {
                  <span class="hrow hstats"><span class="badge">{{ h.calls }} call{{ h.calls === 1 ? '' : 's' }}</span>
                    <span class="badge" [class.chg]="h.changes">{{ h.changes }} change{{ h.changes === 1 ? '' : 's' }}</span></span>
                }
              </button>
            } @empty { <div class="meta">{{ loaded() ? 'no hosts match' : 'loading…' }}</div> }
          </div>
        </aside>

        <section class="hostmain">
          @if (host(); as h) {
            <div class="card hosthead">
              <div class="hosttitle">
                <span class="hname big">{{ h }}</span>
                @if (info(); as i) { <span class="meta">{{ i.calls }} call{{ i.calls === 1 ? '' : 's' }} · {{ i.changes }} change{{ i.changes === 1 ? '' : 's' }}@if (i.last) { · last {{ ago(i.last) }} }</span> }
              </div>
              <div class="hostfilters">
                <label class="check meta"><input type="checkbox" [(ngModel)]="changesOnly" (change)="load()"> only changes</label>
                <select [(ngModel)]="days" (change)="load()" aria-label="Period">
                  <option value="">all time</option><option value="1">last 24 hours</option><option value="7">last 7 days</option>
                  <option value="30">last 30 days</option><option value="90">last 90 days</option></select>
              </div>
            </div>

            @for (d of byDay(); track d.label) {
              <div class="hday">{{ d.label }}</div>
              <div class="hcalls">
                @for (c of d.items; track c.id) {
                  <div class="hcall" [class.open]="open() === c.id" [class.fail]="c.status !== 'ok'">
                    <button type="button" class="hhead" (click)="open.set(open() === c.id ? 0 : c.id)" [attr.aria-expanded]="open() === c.id">
                      <span class="hline">
                        <span class="mono hwhen">{{ time(c.ts) }}</span>
                        <span class="hwho">{{ c.user || '—' }}</span>
                        <span class="badge" [class.chg]="c.change">{{ c.change ? 'change' : 'check' }}</span>
                        <span class="mono htool">{{ c.tool }}</span>
                        <span class="grow"></span>
                        <span class="st st-{{ c.status }}">{{ c.status }}</span>
                      </span>
                      @if (c.command) { <code class="hcmd">{{ c.command }}</code> }
                      @if (c.purpose) { <span class="hwhy">{{ c.purpose }}</span> }
                    </button>
                    @if (open() === c.id) {
                      <div class="hbody">
                        @if (c.command) { <div class="meta">command</div><pre class="res mono">{{ c.command }}</pre> }
                        <table class="kv">
                          @if (argList(c).length) { <tr><td>arguments</td><td class="mono">{{ argList(c).join(' · ') }}</td></tr> }
                          <tr><td>hosts</td><td>{{ c.hosts.join(', ') }}</td></tr>
                          <tr><td>when</td><td>{{ full(c.ts) }}@if (c.duration_ms !== null) { · {{ (c.duration_ms / 1000).toFixed(1) }} s }</td></tr>
                          @if (c.chat) { <tr><td>chat</td><td><button type="button" class="mini" (click)="openChat.emit(c.chat)">open the chat</button></td></tr> }
                        </table>
                        @if (c.result) { <div class="meta">result</div><pre class="res mono">{{ c.result }}</pre> }
                      </div>
                    }
                  </div>
                }
              </div>
            } @empty { <div class="meta">{{ busy() ? 'loading…' : changesOnly ? 'no changes recorded in this period' : 'no calls recorded in this period' }}</div> }
            @if (next()) { <button type="button" (click)="more()">Load older</button> }
          } @else { <div class="meta">choose a host</div> }
        </section>
      </div>
    </div>`,
})
export class HostsPage {
  private api = inject(ApiService);
  close = output<void>();
  openChat = output<string>();

  list = signal<HostInfo[]>([]);
  loaded = signal(false);
  host = signal('');
  calls = signal<HostCall[]>([]);
  next = signal<number | null>(null);
  open = signal(0);
  busy = signal(false);
  error = signal('');
  find = '';
  /** The calls grouped by day, newest first. */
  byDay = computed(() => {
    const out: { label: string; items: HostCall[] }[] = [];
    for (const c of [...this.calls()].sort((a, b) => b.ts - a.ts)) {
      const label = new Date(c.ts * 1000).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
      const last = out[out.length - 1];
      if (last?.label === label) last.items.push(c); else out.push({ label, items: [c] });
    }
    return out;
  });
  info = computed(() => this.list().find(h => h.name === this.host()));
  changesOnly = true;
  days = '';

  constructor() { this.init(); }

  private async init() {
    try {
      const r = await this.api.hosts();
      this.list.set(r.hosts); this.loaded.set(true);
      const first = r.hosts.find(h => h.calls);
      if (first) this.pick(first.name);
    } catch (e) { this.error.set((e as Error).message); }
  }

  /** Hosts matching the filter; those never touched go last (they are sorted by last use already). */
  filtered() { const q = this.find.trim().toLowerCase(); return this.list().filter(h => !q || h.name.toLowerCase().includes(q)); }

  pick(name: string) { this.host.set(name); this.load(); }

  async load() {
    this.busy.set(true); this.error.set(''); this.calls.set([]);
    try {
      const r = await this.api.hostHistory(this.host(), this.changesOnly, this.days);
      this.calls.set(r.items); this.next.set(r.next);
    } catch (e) { this.error.set((e as Error).message); }
    finally { this.busy.set(false); }
  }

  async more() {
    const n = this.next();
    if (!n) return;
    try {
      const r = await this.api.hostHistory(this.host(), this.changesOnly, this.days, n);
      this.calls.update(c => [...c, ...r.items]); this.next.set(r.next);
    } catch (e) { this.error.set((e as Error).message); }
  }

  argList(c: HostCall) { return Object.entries(c.args).filter(([k]) => k !== 'purpose').map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`); }
  time(ts: number) { return new Date(ts * 1000).toLocaleTimeString(undefined, { hour12: false, hour: '2-digit', minute: '2-digit' }); }
  full(ts: number) { return new Date(ts * 1000).toLocaleString(undefined, { hour12: false }); }
  ago(ts: number | null) {
    if (!ts) return '';
    const s = Date.now() / 1000 - ts;
    return s < 3600 ? Math.max(1, Math.round(s / 60)) + ' min ago' : s < 86400 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago';
  }
}

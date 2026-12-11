import { ChangeDetectionStrategy, Component, inject, output, signal } from '@angular/core';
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
        from which chat. Built from the audit trail. "Changes" are the calls that modify something (installs, edits,
        restarts…), detected from the command. You can also ask in the chat: <i>"cosa è stato cambiato su vmpyprod01?"</i></div>
      @if (error()) { <div class="note bad">{{ error() }}</div> }

      <div class="hostgrid">
        <div class="card hostlist">
          <input [(ngModel)]="find" placeholder="filter hosts…" aria-label="Filter hosts">
          @for (h of filtered(); track h.name) {
            <button type="button" class="hostbtn" [class.active]="h.name === host()" (click)="pick(h.name)">
              <b>{{ h.name }}</b>
              <span class="meta">{{ h.calls ? h.calls + ' calls · ' + h.changes + ' changes · ' + ago(h.last) : 'no calls yet' }}</span>
            </button>
          } @empty { <div class="meta">{{ loaded() ? 'no hosts' : 'loading…' }}</div> }
        </div>

        <div class="hostmain">
          @if (host()) {
            <div class="row">
              <h2 style="margin:0">{{ host() }}</h2><span class="grow"></span>
              <label class="check meta"><input type="checkbox" [(ngModel)]="changesOnly" (change)="load()"> only changes</label>
              <select [(ngModel)]="days" (change)="load()" aria-label="Period">
                <option value="">all time</option><option value="1">last 24 hours</option><option value="7">last 7 days</option>
                <option value="30">last 30 days</option><option value="90">last 90 days</option></select>
            </div>
            <div class="timeline">
              @for (c of calls(); track c.id) {
                <div class="ev" [class.open]="open() === c.id">
                  <button type="button" class="evhead" (click)="open.set(open() === c.id ? 0 : c.id)">
                    <span class="when mono">{{ when(c.ts) }}</span>
                    <span class="who">{{ c.user || '—' }}</span>
                    @if (c.change) { <span class="badge chg" title="changed something on the host">change</span> }
                    <span class="act mono">{{ c.command || c.tool }}</span>
                    <span class="tgt meta">{{ c.purpose }}</span>
                    <span class="st st-{{ c.status }}">{{ c.status }}</span>
                  </button>
                  @if (open() === c.id) {
                    <div class="evbody">
                      <table class="kv">
                        <tr><td>tool</td><td class="mono">{{ c.tool }}</td></tr>
                        @if (c.command) { <tr><td>command</td><td><pre class="res mono">{{ c.command }}</pre></td></tr> }
                        @if (argList(c).length) { <tr><td>arguments</td><td class="mono">{{ argList(c).join(' · ') }}</td></tr> }
                        <tr><td>hosts</td><td>{{ c.hosts.join(', ') }}</td></tr>
                        @if (c.chat) { <tr><td>chat</td><td><button type="button" class="mini" (click)="openChat.emit(c.chat)">open the chat</button></td></tr> }
                      </table>
                      @if (c.result) { <pre class="res mono">{{ c.result }}</pre> }
                    </div>
                  }
                </div>
              } @empty { <div class="meta">{{ busy() ? 'loading…' : changesOnly ? 'no changes recorded' : 'no calls recorded' }}</div> }
            </div>
            @if (next()) { <button type="button" (click)="more()">Load older</button> }
          } @else { <div class="meta">choose a host</div> }
        </div>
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
  when(ts: number) { return new Date(ts * 1000).toLocaleString(undefined, { hour12: false, dateStyle: 'short', timeStyle: 'short' }); }
  ago(ts: number | null) {
    if (!ts) return '';
    const s = Date.now() / 1000 - ts;
    return s < 3600 ? Math.max(1, Math.round(s / 60)) + ' min ago' : s < 86400 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago';
  }
}

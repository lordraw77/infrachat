import { ChangeDetectionStrategy, Component, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, MemDocument, MemRecipe } from './api.service';
import { md } from './markdown';

const when = (t: number | null) => (t ? new Date(t * 1000).toLocaleString(undefined, { hour12: false }) : '');
const sourceLabel = (s: string) => (s === 'extract' ? 'learned' : s === 'chat' ? 'chat' : s === 'import' ? 'imported' : 'manual');

interface RecipeForm { name: string; goal: string; applies_to: string; params: string; steps: string; verify: string; tags: string; private: boolean }
const emptyRecipe = (): RecipeForm => ({ name: '', goal: '', applies_to: '', params: '', steps: '', verify: '', tags: '', private: false });
const paramsText = (r: MemRecipe) => r.params.map(p => p.name + (p.description ? ': ' + p.description : '')).join('\n');

/** Reusable procedures: written by the chat model after a configuration, learned from the history, or by hand. */
@Component({
  selector: 'app-recipes',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <form class="card auditbar" (submit)="$event.preventDefault(); load()">
      <input class="grow" name="q" [(ngModel)]="q" placeholder="Search recipes (proxy, docker, certificate…)" aria-label="Search recipes">
      <button class="primary" type="submit">Search</button>
      <button type="button" (click)="q = ''; load()">Reset</button>
      <button type="button" (click)="startNew()">＋ New recipe</button>
    </form>
    <p class="meta">A recipe is a procedure that can be repeated on another server. The model writes one after doing a
      configuration with you (or when you ask: <i>"save this as a recipe"</i>), and follows it when you ask the same
      thing for another host, improving it when it has to deviate. Recipes edited here are never replaced by the
      automatic extraction.</p>
    @if (msg(); as m) { <div class="note" [class.bad]="!m.ok">{{ m.text }}</div> }

    @if (editing() !== null) {
      <div class="card">
        <div class="memform">
          <input class="wide" [(ngModel)]="f.name" placeholder="name, e.g. Configure system proxy (Debian/Ubuntu)" aria-label="Name">
          <input class="wide" [(ngModel)]="f.goal" placeholder="what it achieves" aria-label="Goal">
          <input class="wide" [(ngModel)]="f.applies_to" placeholder="applies to: OS, kind of host, prerequisites" aria-label="Applies to">
          <input [(ngModel)]="f.tags" placeholder="tags: proxy, apt, docker" aria-label="Tags">
        </div>
        <label class="meta">Parameters — one per line, <span class="mono">name: description</span>; use them in the steps as <span class="mono">{{ '{{name}}' }}</span>
          <textarea class="mono" rows="3" [(ngModel)]="f.params" aria-label="Parameters"></textarea></label>
        <label class="meta">Steps (markdown: numbered steps, commands and files in code blocks)
          <textarea class="mono" rows="14" [(ngModel)]="f.steps" aria-label="Steps"></textarea></label>
        <label class="meta">How to verify
          <textarea class="mono" rows="3" [(ngModel)]="f.verify" aria-label="Verify"></textarea></label>
        <div class="row">
          <label class="check meta"><input type="checkbox" [(ngModel)]="f.private"> 🔒 private</label>
          <span class="grow"></span>
          <button type="button" class="primary" [disabled]="busy() || !f.name || !f.steps" (click)="save()">Save</button>
          <button type="button" (click)="editing.set(null)">Cancel</button>
        </div>
      </div>
    }

    @for (r of recipes(); track r.id) {
      <div class="card ment">
        <div class="row">
          <b>{{ r.name }}</b>
          @if (r.private) { <span class="badge" title="Visible only to you">🔒</span> }
          <span class="badge" [title]="'by ' + (r.author || '—') + ' · ' + when(r.updated)">{{ sourceLabel(r.source) }} · v{{ r.version }}</span>
          @if (r.uses) { <span class="meta" [title]="'last used ' + when(r.last_used)">used {{ r.uses }}×</span> }
          <span class="grow"></span>
          <button type="button" class="mini" (click)="toggle(r.id)">{{ open() === r.id ? '▾ hide' : '▸ show' }}</button>
          <button type="button" class="mini primary" title="Apply this recipe to one or more servers, with a report per host" (click)="startRun(r)">▶ run on hosts</button>
          <button type="button" class="mini" title="Edit" (click)="edit(r)">✎</button>
          <button type="button" class="mini" [title]="r.private ? 'Share with everyone' : 'Make private'" (click)="togglePrivate(r)">{{ r.private ? '🌐' : '🔒' }}</button>
          <button type="button" class="mini danger" title="Delete" (click)="remove(r)">✕</button>
        </div>
        @if (running() === r.id) {
          <div class="card runform">
            <div class="meta">Choose the servers and the parameters: a new conversation starts and the model applies the
              recipe to each server in turn (checking first what is already in place), then reports ✓/✗ per host.</div>
            <div class="row hostpick">
              @for (s of servers(); track s.id) {
                <label class="check"><input type="checkbox" [checked]="picked().has(s.id)" (change)="togglePick(s.id)">
                  {{ s.label }}<span class="meta"> ({{ s.host }})</span></label>
              } @empty { <span class="meta">no SSH servers configured (Configuration › SSH servers)</span> }
            </div>
            @if (servers().length > 1) {
              <div class="row"><button type="button" class="mini" (click)="pickAll()">select all</button>
                <button type="button" class="mini" (click)="pickNone()">none</button></div>
            }
            @for (p of r.params; track p.name) {
              <label class="meta">{{ p.name }}@if (p.description) { — {{ p.description }} }
                <input [(ngModel)]="params[p.name]" [placeholder]="p.example || 'ask me / take it from the memory'" [attr.aria-label]="p.name"></label>
            }
            @if (picked().size > 5) { <div class="meta">⚠ many servers in one request can hit the tool-round limit
              (Configuration › General): raise it or run the recipe in smaller groups.</div> }
            <div class="row">
              <button type="button" class="primary" [disabled]="!picked().size" (click)="launch(r)">Start on {{ picked().size }} host{{ picked().size === 1 ? '' : 's' }}</button>
              <button type="button" (click)="running.set(0)">Cancel</button>
            </div>
          </div>
        }
        @if (r.goal) { <div>{{ r.goal }}</div> }
        <div class="meta">
          @if (r.applies_to) { <span>for: {{ r.applies_to }}</span> }
          @for (p of r.params; track p.name) { <span class="badge mono" [title]="p.description">{{ '{{' + p.name + '}}' }}</span> }
          @if (r.tags) { <span>· {{ r.tags }}</span> }
        </div>
        @if (open() === r.id) {
          <div class="recipe-body" [innerHTML]="html(r.steps)"></div>
          @if (r.verify) { <div class="meta"><b>Verify</b></div><div class="recipe-body" [innerHTML]="html(r.verify)"></div> }
          @if (r.previous) {
            <details><summary class="meta">previous version of the steps</summary><pre class="mono res">{{ r.previous }}</pre></details>
          }
        }
      </div>
    } @empty { <div class="meta">{{ loaded() ? 'no recipes yet: they are written while you configure things in the chat' : 'loading…' }}</div> }
  `,
})
export class RecipesPanel {
  private api = inject(ApiService);
  changed = output<void>();
  /** A request to start in a new conversation (apply a recipe to servers). */
  run = output<string>();
  running = signal(0);
  servers = signal<{ id: string; label: string; host: string }[]>([]);
  picked = signal<ReadonlySet<string>>(new Set());
  params: Record<string, string> = {};
  recipes = signal<MemRecipe[]>([]);
  loaded = signal(false);
  open = signal(0);
  editing = signal<number | null>(null);   // 0 = new
  busy = signal(false);
  msg = signal<{ ok: boolean; text: string } | null>(null);
  q = '';
  f: RecipeForm = emptyRecipe();
  readonly when = when;
  readonly sourceLabel = sourceLabel;

  constructor() { this.load(); }

  html(src: string) { return md(src); }
  toggle(id: number) { this.open.update(o => (o === id ? 0 : id)); }

  async load() {
    try { this.recipes.set((await this.api.recipes(this.q.trim())).recipes); this.loaded.set(true); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  async startRun(r: MemRecipe) {
    this.params = Object.fromEntries(r.params.map(p => [p.name, '']));
    this.picked.set(new Set());
    this.running.set(r.id);
    try {
      // the status lists the SSH servers as `server_id="1" label="web" host="10.0.0.5" …`
      const lines = (await this.api.status()).servers ?? [];
      this.servers.set(lines.map(l => {
        const f = Object.fromEntries([...l.matchAll(/(\w+)="([^"]*)"/g)].map(m => [m[1], m[2]]));
        return { id: f['server_id'] ?? '', label: f['label'] ?? f['host'] ?? '', host: f['host'] ?? '' };
      }).filter(s => s.id));
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }
  togglePick(id: string) { this.picked.update(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; }); }
  pickAll() { this.picked.set(new Set(this.servers().map(s => s.id))); }
  pickNone() { this.picked.set(new Set()); }

  launch(r: MemRecipe) {
    const hosts = this.servers().filter(s => this.picked().has(s.id)).map(s => `${s.label} (server_id ${s.id})`);
    const given = Object.entries(this.params).filter(([, v]) => v.trim()).map(([k, v]) => `${k} = ${v.trim()}`);
    const missing = r.params.map(p => p.name).filter(n => !this.params[n]?.trim());
    let lang = '';
    try { lang = new Intl.DisplayNames(['en'], { type: 'language' }).of(navigator.language.split('-')[0]) ?? ''; } catch { /* default */ }
    this.run.emit([
      `Apply the recipe R#${r.id} "${r.name}" to these servers, one at a time: ${hosts.join(', ')}.`,
      given.length ? `Parameters: ${given.join('; ')}.` : '',
      missing.length ? `Parameters not given (${missing.join(', ')}): take them from the memory, or ask me before starting.` : '',
      'Get the recipe with recipe_find first. For each server: check what is already in place, run the steps adapted to it '
        + '(OS, paths, versions), then run the verification. If a server fails, note why and go on with the next one.',
      'At the end write a table: server | result (✓ done / ✓ already in place / ✗ failed) | notes. '
        + 'If you had to fix or adapt the recipe, save the improved version with recipe_save (same name).',
      lang && lang !== 'English' ? `Write your messages and the report in ${lang}.` : '',
    ].filter(Boolean).join('\n'));
    this.running.set(0);
  }

  startNew() { this.f = emptyRecipe(); this.editing.set(0); }
  edit(r: MemRecipe) {
    this.f = { name: r.name, goal: r.goal, applies_to: r.applies_to, params: paramsText(r), steps: r.steps, verify: r.verify,
      tags: r.tags, private: r.private };
    this.editing.set(r.id);
  }

  private async act(ok: string, fn: () => Promise<unknown>) {
    this.busy.set(true);
    try { await fn(); this.msg.set({ ok: true, text: ok }); await this.load(); this.changed.emit(); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }

  save() {
    const id = this.editing();
    return this.act('Recipe saved', async () => {
      if (id) await this.api.editRecipe(id, this.f); else await this.api.addRecipe(this.f);
      this.editing.set(null);
    });
  }
  togglePrivate(r: MemRecipe) {
    return this.act(r.private ? 'Recipe shared with everyone' : 'Recipe is now private', () => this.api.editRecipe(r.id, { private: !r.private }));
  }
  remove(r: MemRecipe) {
    if (!confirm(`Delete the recipe "${r.name}"?`)) return;
    return this.act('Recipe deleted', () => this.api.deleteRecipe(r.id));
  }
}

interface DocForm { name: string; kind: string; entity: string; description: string; content: string; private: boolean }
const emptyDoc = (): DocForm => ({ name: '', kind: 'certificate', entity: '', description: '', content: '', private: false });

/** Reference texts: public certificates (a proxy's CA), configuration files, scripts. */
@Component({
  selector: 'app-documents',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <form class="card auditbar" (submit)="$event.preventDefault(); load()">
      <input class="grow" name="q" [(ngModel)]="q" placeholder="Search documents" aria-label="Search documents">
      <button class="primary" type="submit">Search</button>
      <button type="button" (click)="q = ''; load()">Reset</button>
      <button type="button" (click)="startNew()">＋ New document</button>
      <button type="button" (click)="file.click()" title="Create a document from a file (certificate, config, script)">⬆ From file</button>
      <input #file type="file" hidden (change)="fromFile(file)">
    </form>
    <p class="meta">Documents the model can use: the CA certificate of a proxy to trust on a new host, a reference
      configuration, a script. Linked to an entity, they are offered to the model when a request is about it. Private
      keys and credentials are refused.</p>
    @if (msg(); as m) { <div class="note" [class.bad]="!m.ok">{{ m.text }}</div> }

    @if (editing() !== null) {
      <div class="card">
        <div class="memform">
          <input [(ngModel)]="f.name" placeholder="name, e.g. corp-proxy-ca.crt" aria-label="Name">
          <select [(ngModel)]="f.kind" aria-label="Kind">@for (k of kinds(); track k) { <option [value]="k">{{ k }}</option> }</select>
          <input [(ngModel)]="f.entity" placeholder="belongs to (entity, optional)" aria-label="Entity">
          <input class="wide" [(ngModel)]="f.description" placeholder="what it is and where it is used" aria-label="Description">
        </div>
        <textarea class="mono" rows="14" [(ngModel)]="f.content" aria-label="Content" placeholder="-----BEGIN CERTIFICATE-----…"></textarea>
        <div class="row">
          <label class="check meta"><input type="checkbox" [(ngModel)]="f.private"> 🔒 private</label>
          <span class="grow"></span>
          <button type="button" class="primary" [disabled]="busy() || !f.name || !f.content" (click)="save()">Save</button>
          <button type="button" (click)="editing.set(null)">Cancel</button>
        </div>
      </div>
    }

    @for (d of docs(); track d.id) {
      <div class="card ment">
        <div class="row">
          <b class="mono">{{ d.name }}</b><span class="badge">{{ d.kind }}</span>
          @if (d.entity) { <span class="meta">of {{ d.entity }}</span> }
          @if (d.private) { <span class="badge" title="Visible only to you">🔒</span> }
          <span class="meta" [title]="'by ' + (d.author || '—') + ' · ' + when(d.updated)">{{ size(d.size) }} · {{ sourceLabel(d.source) }}</span>
          <span class="grow"></span>
          <button type="button" class="mini" (click)="show(d)">{{ open() === d.id ? '▾ hide' : '▸ show' }}</button>
          <a class="btn mini" [href]="'/api/memory/documents/' + d.id + '?download=1'" title="Download">⬇</a>
          <button type="button" class="mini" title="Edit" (click)="edit(d)">✎</button>
          <button type="button" class="mini" [title]="d.private ? 'Share with everyone' : 'Make private'" (click)="togglePrivate(d)">{{ d.private ? '🌐' : '🔒' }}</button>
          <button type="button" class="mini danger" title="Delete" (click)="remove(d)">✕</button>
        </div>
        @if (d.description) { <div class="meta">{{ d.description }}</div> }
        @if (open() === d.id) { <pre class="mono res doc-body">{{ content() }}</pre> }
      </div>
    } @empty { <div class="meta">{{ loaded() ? 'no documents yet' : 'loading…' }}</div> }
  `,
})
export class DocumentsPanel {
  private api = inject(ApiService);
  changed = output<void>();
  docs = signal<MemDocument[]>([]);
  kinds = signal<string[]>(['certificate', 'config', 'script', 'note', 'other']);
  loaded = signal(false);
  open = signal(0);
  content = signal('');
  editing = signal<number | null>(null);
  busy = signal(false);
  msg = signal<{ ok: boolean; text: string } | null>(null);
  q = '';
  f: DocForm = emptyDoc();
  readonly when = when;
  readonly sourceLabel = sourceLabel;

  constructor() { this.load(); }

  size(n: number) { return n < 1024 ? n + ' B' : Math.round(n / 1024) + ' KB'; }

  async load() {
    try { const r = await this.api.documents(this.q.trim()); this.docs.set(r.documents); this.kinds.set(r.kinds); this.loaded.set(true); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  async show(d: MemDocument) {
    if (this.open() === d.id) { this.open.set(0); return; }
    try { this.content.set((await this.api.document(d.id)).document.content ?? ''); this.open.set(d.id); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  startNew() { this.f = emptyDoc(); this.editing.set(0); }
  async edit(d: MemDocument) {
    try {
      const full = (await this.api.document(d.id)).document;
      this.f = { name: full.name, kind: full.kind, entity: full.entity ?? '', description: full.description, content: full.content ?? '', private: full.private };
      this.editing.set(d.id);
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  async fromFile(input: HTMLInputElement) {
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    if (file.size > 256 * 1024) { this.msg.set({ ok: false, text: `${file.name}: larger than 256 KB` }); return; }
    const text = await file.text();
    const kind = /BEGIN CERTIFICATE/.test(text) ? 'certificate' : /\.(sh|ps1|py|bat)$/i.test(file.name) ? 'script' : 'config';
    this.f = { ...emptyDoc(), name: file.name, kind, content: text };
    this.editing.set(0);
  }

  private async act(ok: string, fn: () => Promise<unknown>) {
    this.busy.set(true);
    try { await fn(); this.msg.set({ ok: true, text: ok }); await this.load(); this.changed.emit(); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }

  save() {
    const id = this.editing();
    return this.act('Document saved', async () => {
      if (id) await this.api.editDocument(id, this.f); else await this.api.addDocument(this.f);
      this.editing.set(null);
      this.open.set(0);
    });
  }
  togglePrivate(d: MemDocument) {
    return this.act(d.private ? 'Document shared with everyone' : 'Document is now private', () => this.api.editDocument(d.id, { private: !d.private }));
  }
  remove(d: MemDocument) {
    if (!confirm(`Delete the document "${d.name}"?`)) return;
    return this.act('Document deleted', () => this.api.deleteDocument(d.id));
  }
}

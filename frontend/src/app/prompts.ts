import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, Injector, afterNextRender, computed, effect, inject, input, output, signal, untracked, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiError, ApiService, ChatMode, GeneratedPrompt, GenericCandidate, GenericChoice, PromptGenEvent, PromptIssue, PromptToFill, PromptVar, SavedPrompt } from './api.service';

type Values = Record<string, string | string[]>;

/** One line describing a variable: required or not, type, default. */
export function varSummary(v: PromptVar): string {
  const t = v.type === 'choice' ? v.choices.join(' | ') : v.type === 'server' ? 'SSH server' : v.type === 'vm' ? 'VM / container' : v.type;
  return [v.required ? 'required' : 'optional', t + (v.multiple ? ' (several)' : ''), v.default !== null ? 'default ' + v.default : '']
    .filter(Boolean).join(' · ');
}

/** The text with every [name…] written as \[name…]: kept as text, never a variable. */
export function escapeVariable(text: string, name: string): string {
  const n = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return text.replace(new RegExp(`(^|[^\\\\])\\[(${n}(?:[?+:=][^\\[\\]\\n]*)?)\\]`, 'gu'), '$1\\[$2]');
}

/** The values a form starts from: the defaults. */
function initialValues(vars: PromptVar[]): Values {
  const out: Values = {};
  for (const v of vars) out[v.name] = v.multiple ? (v.default ?? '').split(',').map(s => s.trim()).filter(Boolean) : (v.default ?? '');
  return out;
}

function filled(v: string | string[] | undefined): boolean {
  return Array.isArray(v) ? v.length > 0 : !!(v ?? '').trim();
}

/**
 * The form to fill in the variables of a prompt before it is sent: a saved prompt chosen from the library, or a
 * message typed in the chat that contains [variables]. The server renders the text (and checks the values).
 */
@Component({
  selector: 'app-prompt-fill',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card pfill" (keydown.escape)="cancel.emit()" (keydown.control.enter)="go()" (keydown.meta.enter)="go()">
      <div class="row">
        <b>📚 {{ prompt().name || 'Variables in your message' }}</b>
        @if (prompt().mode) { <span class="modechip m-{{ prompt().mode }}" title="Mode of this prompt">{{ prompt().mode }}</span> }
        <span class="grow"></span>
        <button type="button" class="mini" (click)="cancel.emit()" title="Close (Esc)" aria-label="Close">✕</button>
      </div>
      @if (prompt().errors?.length) {
        <div class="note bad">@for (e of prompt().errors; track $index) { <div>line {{ e.line }}: {{ e.message }}</div> }</div>
      }
      @if (prompt().variables.length) {
        <div class="pfields">
          @for (v of prompt().variables; track v.name) {
            <div class="pfield" [class.bad]="fields()[v.name]">
              <div class="row pfhead">
                <label [attr.for]="'pv-' + v.name">
                  <span [class.req]="v.required" [title]="v.required ? 'required' : 'optional'">{{ v.required ? '●' : '○' }}</span>
                  {{ v.label || v.name }}@if (v.label) { <span class="meta mono"> [{{ v.name }}]</span> }
                </label>
                @if (!prompt().id) {
                  <button type="button" class="mini" (click)="notVar.emit(v.name)"
                    [title]="'[' + v.name + '] is part of the text (a log, a command…): keep it as it is'">✕ not a variable</button>
                }
              </div>
              @if (v.multiple && options(v).length && v.type !== 'vm') {
                <div class="row pchecks">
                  @for (o of options(v); track o) {
                    <label class="check"><input type="checkbox" [checked]="isPicked(v, o)" (change)="toggle(v, o)"> {{ o }}</label>
                  }
                </div>
              } @else if (!v.multiple && (v.type === 'choice' || (v.type === 'server' && options(v).length))) {
                <select [id]="'pv-' + v.name" [(ngModel)]="values[v.name]" (ngModelChange)="changed()">
                  <option value="">{{ v.required ? '— choose —' : '— none —' }}</option>
                  @for (o of options(v); track o) { <option [value]="o">{{ o }}</option> }
                </select>
              } @else {
                <input [id]="'pv-' + v.name" [attr.list]="v.type === 'vm' ? 'pv-vms' : null"
                  [attr.inputmode]="v.type === 'number' ? 'decimal' : null"
                  [placeholder]="v.multiple ? 'several, separated by commas' : v.type === 'number' ? 'a number' : v.default ?? ''"
                  [ngModel]="asText(values[v.name])" (ngModelChange)="values[v.name] = $event; changed()">
              }
              @if (fields()[v.name]) { <span class="perr">{{ fields()[v.name] }}</span> }
              @else if (v.help) { <span class="meta">{{ v.help }}</span> }
            </div>
          }
        </div>
        <datalist id="pv-vms">@for (o of choices().vms; track o) { <option [value]="o"></option> }</datalist>
      }
      <details class="ppreview" [open]="!prompt().variables.length">
        <summary class="meta">preview</summary>
        <pre class="mono res">{{ preview() || '…' }}</pre>
        @if (previewNote()) { <div class="meta">{{ previewNote() }}</div> }
      </details>
      @if (error()) { <div class="note bad">{{ error() }}</div> }
      <div class="row">
        <button type="button" class="primary" [disabled]="busy() || missing().length > 0 || !!prompt().errors?.length" (click)="go()"
          [title]="missing().length ? 'Still to fill: ' + missing().join(', ') : 'Send (Ctrl+Enter)'">Send{{ prompt().mode ? ' · ' + prompt().mode : '' }}</button>
        <button type="button" [disabled]="busy() || missing().length > 0 || !!prompt().errors?.length" (click)="toComposer()" title="Put the filled text in the message box to change it before sending">✎ edit before sending</button>
        @if (!prompt().id) {
          <button type="button" (click)="asIs.emit()" title="The brackets are not variables: send the message exactly as typed">send as typed</button>
          <button type="button" (click)="save.emit(prompt().text)" title="Keep this message in the prompt library">📚 save as prompt</button>
        }
        <span class="grow"></span>
        @if (missing().length) { <span class="meta">to fill: {{ missing().join(', ') }}</span> }
      </div>
    </div>`,
})
export class PromptFill {
  private api = inject(ApiService);
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  private injector = inject(Injector);
  prompt = input.required<PromptToFill>();
  /** The rendered text, ready to send in this mode ('' = the mode selected in the chat). */
  send = output<{ text: string; mode: '' | ChatMode }>();
  /** The rendered text, to be changed in the message box. */
  edit = output<{ text: string; mode: '' | ChatMode }>();
  asIs = output<void>();
  /** A [variable] of a typed message that is really text (a log, a command): keep it as it is. */
  notVar = output<string>();
  save = output<string>();
  cancel = output<void>();

  choices = signal<{ servers: string[]; vms: string[] }>({ servers: [], vms: [] });
  values: Values = {};
  private tick = signal(0);   // bumped on every change: `missing` is computed from the plain `values` object
  fields = signal<Record<string, string>>({});
  preview = signal('');
  previewNote = signal('');
  busy = signal(false);
  error = signal('');
  private timer?: ReturnType<typeof setTimeout>;

  missing = computed(() => {
    this.tick();
    return this.prompt().variables.filter(v => v.required && !filled(this.values[v.name])).map(v => v.label || v.name);
  });

  constructor() {
    // the fields of @server variables change from a text box to a list when the choices arrive: wait for them
    const ready = this.api.promptChoices().then(c => this.choices.set(c)).catch(() => undefined);
    effect(() => {
      const p = this.prompt();
      untracked(() => {
        this.values = initialValues(p.variables);
        this.fields.set({});
        this.error.set('');
        this.changed();
        // the first field gets the focus, so the form is filled from the keyboard and Esc closes it
        ready.then(() => afterNextRender(
          () => this.host.nativeElement.querySelector<HTMLElement>('.pfield input, .pfield select, button.primary')?.focus(),
          { injector: this.injector }));
      });
    });
  }

  options(v: PromptVar): string[] {
    return v.type === 'choice' ? v.choices : v.type === 'server' ? this.choices().servers : v.type === 'vm' ? this.choices().vms : [];
  }

  asText(v: string | string[] | undefined) { return Array.isArray(v) ? v.join(', ') : v ?? ''; }
  isPicked(v: PromptVar, o: string) { const cur = this.values[v.name]; return Array.isArray(cur) && cur.includes(o); }

  toggle(v: PromptVar, o: string) {
    const cur = Array.isArray(this.values[v.name]) ? this.values[v.name] as string[] : [];
    this.values[v.name] = cur.includes(o) ? cur.filter(x => x !== o) : [...cur, o];
    this.changed();
  }

  changed() {
    this.tick.update(n => n + 1);
    if (Object.keys(this.fields()).length) this.fields.set({});
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.refreshPreview(), 250);
  }

  /** The text as it would be sent (rendered by the server from the text, so it is not counted as a use). */
  private async refreshPreview() {
    const p = this.prompt();
    if (p.errors?.length) { this.preview.set(p.text); this.previewNote.set('the text has errors: it can only be sent as typed'); return; }
    const missing = this.missing();
    if (missing.length) { this.previewNote.set('to fill: ' + missing.join(', ')); if (!this.preview()) this.preview.set(p.text); return; }
    try {
      this.preview.set((await this.api.renderPrompt({ text: p.text, values: this.values })).text);
      this.previewNote.set('');
    } catch (e) {
      const f = (e as ApiError).body?.fields;
      this.previewNote.set(f ? 'not ready: ' + Object.entries(f).map(([k, m]) => `${k} ${m}`).join(', ') : (e as Error).message);
    }
  }

  private async rendered(): Promise<{ text: string; mode: '' | ChatMode } | null> {
    const p = this.prompt();
    if (p.errors?.length || this.missing().length) return null;
    this.busy.set(true);
    this.error.set('');
    try {
      const r = await this.api.renderPrompt(p.id ? { id: p.id, values: this.values } : { text: p.text, values: this.values });
      return { text: r.text, mode: (r.mode || p.mode) as '' | ChatMode };
    } catch (e) {
      const f = (e as ApiError).body?.fields;
      if (f) this.fields.set(f); else this.error.set((e as Error).message);
      return null;
    } finally { this.busy.set(false); }
  }

  async go() { const r = await this.rendered(); if (r) this.send.emit(r); }
  async toComposer() { const r = await this.rendered(); if (r) this.edit.emit(r); }
}


/** What the model is doing while it writes a prompt: shown in a box with the steps and the text as it arrives. */
export interface GenLive {
  where: 'library' | 'editor';
  title: string;
  model: string;
  t0: number;
  steps: { at: number; text: string }[];
  out: string;
}

/** The box shown while the chat model writes a prompt: model, time, steps, the text written so far, a stop button. */
@Component({
  selector: 'app-prompt-gen-progress',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card pprogress" role="status" aria-live="polite">
      <div class="row">
        <b>⏳ {{ live().title }}</b>
        <span class="meta">{{ live().model || 'connecting…' }} · {{ secs(now()) }}</span>
        <span class="grow"></span>
        <button type="button" class="mini danger" (click)="stop.emit()" title="Stop the model call: nothing is changed">■ stop</button>
      </div>
      @if (live().steps.length) {
        <ol class="psteps meta">
          @for (s of live().steps; track $index) { <li><span class="mono">+{{ secs(s.at) }}</span> {{ s.text }}</li> }
        </ol>
      }
      @if (live().out) {
        <pre class="mono res pgenout">{{ tail() }}</pre>
        <div class="meta">{{ live().out.length }} characters written by the model</div>
      } @else {
        <div class="meta">waiting for the first words of the model: a local model on CPU, or a model that thinks before
          answering, can take minutes before it starts writing</div>
      }
    </div>`,
})
export class PromptGenProgress {
  live = input.required<GenLive>();
  stop = output<void>();
  now = signal(Date.now());
  /** The end of the text: the model writes at the bottom. */
  tail = computed(() => { const o = this.live().out; return o.length > 2000 ? '…' + o.slice(-2000) : o; });

  constructor() {
    const t = setInterval(() => this.now.set(Date.now()), 1000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  /** Seconds since the start, from an absolute time in ms. */
  secs(at: number) {
    const s = Math.max(0, Math.round((at - this.live().t0) / 1000));
    return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
  }
}


interface PromptForm { name: string; description: string; tags: string; mode: '' | ChatMode; private: boolean; text: string }
const emptyForm = (text = ''): PromptForm => ({ name: '', description: '', tags: '', mode: '', private: true, text });

/** 📚 The prompt library: saved prompts with [variables], to recall in the chat with "/" or the 📚 button. */
@Component({
  selector: 'app-prompts',
  imports: [FormsModule, PromptGenProgress],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="cfg prompts">
      <div class="cfg-head">
        <h1>Prompts</h1>
        <button type="button" (click)="close.emit()">← Back to chat</button>
      </div>
      <div class="meta">Requests you use often, with <span class="mono">[variables]</span> filled in when you use them. In the
        chat, type <span class="mono">/</span> or press 📚 next to the message box to recall one.</div>

      <div class="card row">
        <div class="findbox grow">
          <input [(ngModel)]="q" (ngModelChange)="search()" (keydown.escape)="q = ''; search()" placeholder="search by name, tag or text…" aria-label="Search prompts">
          @if (q) { <button type="button" class="findclear" (click)="q = ''; search()" title="Clear (Esc)" aria-label="Clear the search">✕</button> }
        </div>
        <button type="button" class="primary" (click)="startNew()">＋ New prompt</button>
        <button type="button" (click)="startGeneric()" title="Paste a request that worked for one host: its concrete values become [variables]">🪄 Make generic</button>
        <button type="button" (click)="gen.set(!gen())" [class.on]="gen()" title="Describe what you need: the chat model writes the prompt">✨ Generate</button>
        <button type="button" [disabled]="busy()" (click)="addExamples()" title="Add the example prompts that are not in the library yet (shared)">＋ Examples</button>
        <a class="btn" href="/api/prompts/export" download title="Download the prompts you can see as JSON">⬇ Export</a>
        <button type="button" [disabled]="busy()" (click)="file.click()" title="Add the prompts of an export">⬆ Import</button>
        <input #file type="file" accept="application/json,.json" hidden (change)="importFile(file.files); file.value = ''">
      </div>
      @if (gen()) {
        <div class="card pgen">
          <label class="meta">What should the prompt do? The chat model writes it with its [variables]; you check it in the editor before saving.
            <textarea class="ptext" rows="3" [(ngModel)]="goal" [disabled]="generating()" (keydown.control.enter)="generate()"
              placeholder="e.g. check that the backups of a VM are recent and that the backup storage is not full"></textarea></label>
          <div class="row">
            <button type="button" class="primary" [disabled]="generating() || !goal.trim()" (click)="generate()">{{ generating() ? '⏳ writing…' : '✨ Generate' }}</button>
            <button type="button" [disabled]="generating()" (click)="gen.set(false)">Cancel</button>
          </div>
          @if (live(); as l) { @if (l.where === 'library') { <app-prompt-gen-progress [live]="l" (stop)="stopGenerate()" /> } }
        </div>
      }
      @if (msg(); as m) { <div class="note" [class.bad]="!m.ok">{{ m.text }}</div> }

      @for (p of items(); track p.id) {
        <div class="card ment">
          <div class="row">
            <b>{{ p.name }}</b>
            @if (p.private) { <span class="badge" title="Visible only to you">🔒</span> }
            @if (p.mode) { <span class="modechip m-{{ p.mode }}" title="Sent in this mode">{{ p.mode }}</span> }
            @if (p.uses) { <span class="meta" [title]="'last used ' + when(p.last_used)">used {{ p.uses }}×</span> }
            <span class="grow"></span>
            <button type="button" class="mini primary" (click)="use.emit(p)" title="Fill in the variables and send it in the chat">▶ use</button>
            <button type="button" class="mini" (click)="open.set(open() === p.id ? 0 : p.id)">{{ open() === p.id ? '▾ hide' : '▸ text' }}</button>
            <button type="button" class="mini" title="Edit" (click)="edit(p)">✎</button>
            <button type="button" class="mini" title="Duplicate" (click)="duplicate(p)">⧉</button>
            <button type="button" class="mini" [title]="p.private ? 'Share with everyone' : 'Make private'" (click)="togglePrivate(p)">{{ p.private ? '🌐' : '🔒' }}</button>
            <button type="button" class="mini danger" title="Delete" (click)="remove(p)">✕</button>
          </div>
          @if (p.description) { <div>{{ p.description }}</div> }
          <div class="row pvars">
            @for (v of p.variables; track v.name) {
              <span class="badge mono" [class.req]="v.required" [title]="(v.label ? v.label + ' — ' : '') + summary(v)">{{ v.required ? '●' : '○' }} {{ v.name }}</span>
            } @empty { <span class="meta">no variables</span> }
            @if (p.tags) { <span class="meta">· {{ p.tags }}</span> }
            <span class="meta">· by {{ p.author || '—' }}, {{ when(p.updated) }}</span>
          </div>
          @if (open() === p.id) { <pre class="mono res">{{ p.text }}</pre> }
        </div>
      } @empty {
        <div class="meta">{{ !loaded() ? 'loading…' : q ? 'no prompt matches' : 'no prompts yet: create one, let the model write one (✨ Generate), save a message of the chat with 📚, or start from the examples.' }}</div>
        @if (loaded() && !q) { <div><button type="button" [disabled]="busy()" (click)="addExamples()">＋ Add the example prompts</button></div> }
      }
    </div>

    <dialog #dlg class="modal pdialog" aria-labelledby="pdlg-title" (cancel)="onCancel($event)">
      <form method="dialog" (submit)="$event.preventDefault(); save()">
        <div class="row">
          <h2 id="pdlg-title" class="grow">{{ editing() ? 'Edit prompt' : 'New prompt' }}</h2>
          <button type="button" class="mini" [disabled]="busy()" (click)="closeEditor()" aria-label="Close">✕</button>
        </div>
        <div class="grid">
          <label>Name <input name="name" [(ngModel)]="f.name" required placeholder="e.g. Disk check"></label>
          <label>Tags <input name="tags" [(ngModel)]="f.tags" placeholder="disk, health"></label>
          <label>Mode
            <select name="mode" [(ngModel)]="f.mode">
              <option value="">the mode selected in the chat</option>
              <option value="plan">plan (read only)</option><option value="auto">auto</option><option value="ask">ask (approve each call)</option>
            </select></label>
          <label class="check pcheck"><input type="checkbox" name="private" [(ngModel)]="f.private" [disabled]="!signedIn()"> 🔒 private</label>
        </div>
        <label class="meta">Description <input name="description" [(ngModel)]="f.description" class="wide" placeholder="what it is for"></label>
        <div class="row ptexthead">
          <span class="meta grow">Text</span>
          @if (genNote()) { <span class="meta">{{ genNote() }}</span> }
          <button type="button" class="mini" [disabled]="busy() || generating() || !f.text.trim()" (click)="genericFromEditor()"
            title="Find the concrete values of the text (names, addresses, sizes, users, passwords) and choose which become [variables], without the model">🪄 make generic</button>
          <button type="button" class="mini" [disabled]="busy() || generating() || !f.text.trim()" (click)="variablize()"
            title="The chat model replaces the concrete values of the text (hosts, services, paths, numbers) with [variables]">{{ generating() ? '⏳ writing…' : '✨ turn values into variables' }}</button>
        </div>
        @if (live(); as l) { @if (l.where === 'editor') { <app-prompt-gen-progress [live]="l" (stop)="stopGenerate()" /> } }
        <label class="meta">
          <textarea #text name="text" class="mono ptext" rows="10" [(ngModel)]="f.text" (ngModelChange)="parseSoon()" [readonly]="generating()"
            placeholder="Check the disks of [hosts+:@server] and list the mounts above [pct:number=80]% full"></textarea></label>
        <details class="meta">
          <summary>variable syntax</summary>
          <table class="kv mono psyntax">
            <tr><td>[host]</td><td>required</td></tr>
            <tr><td>[service?]</td><td>optional (its line is removed when left empty)</td></tr>
            <tr><td>[port=5432]</td><td>with a default</td></tr>
            <tr><td>[hours:number]</td><td>a number</td></tr>
            <tr><td>[distro:debian|rhel=debian]</td><td>a choice (with a default)</td></tr>
            <tr><td>[host:@server] [vm:@vm]</td><td>an SSH server · a VM or container</td></tr>
            <tr><td>[hosts+:@server]</td><td>several servers</td></tr>
            <tr><td>\\[text]</td><td>not a variable</td></tr>
          </table>
          <div>The same name used again (<span class="mono">[host]</span>) is the same variable. Brackets in code, links
            and commands like <span class="mono">[ -f x ]</span> are not variables.</div>
        </details>
        @for (e of issues().errors; track $index) { <div class="perr">✗ line {{ e.line }}: {{ e.message }}</div> }
        @for (w of issues().warnings; track $index) { <div class="meta">⚠ line {{ w.line }}: {{ w.message }}</div> }
        @if (vars().length) {
          <table class="grid-table pvtable">
            <thead><tr><th>variable</th><th>kind</th><th>label shown in the form</th><th>help</th></tr></thead>
            <tbody>
              @for (v of vars(); track v.name) {
                <tr>
                  <td class="mono"><span [class.req]="v.required">{{ v.required ? '●' : '○' }}</span> {{ v.name }}</td>
                  <td class="meta">{{ summary(v) }}</td>
                  <td><input [name]="'label-' + v.name" [(ngModel)]="labels[v.name]" [placeholder]="v.name" [attr.aria-label]="'Label of ' + v.name"></td>
                  <td><input [name]="'help-' + v.name" [(ngModel)]="helps[v.name]" placeholder="optional hint" [attr.aria-label]="'Help for ' + v.name"></td>
                </tr>
              }
            </tbody>
          </table>
        } @else if (f.text.trim() && !issues().errors.length) { <div class="meta">no variables: the text is sent as it is</div> }
        @if (dlgMsg()) { <div class="note bad">{{ dlgMsg() }}</div> }
        <div class="row">
          <span class="grow"></span>
          <button type="button" [disabled]="busy()" (click)="closeEditor()">Cancel</button>
          <button type="submit" class="primary" [disabled]="busy() || !f.name.trim() || !f.text.trim() || issues().errors.length > 0">Save</button>
        </div>
      </form>
    </dialog>

    <dialog #gdlg class="modal pdialog pgeneric" aria-labelledby="gdlg-title" (cancel)="onGenericCancel($event)">
      <form method="dialog" (submit)="$event.preventDefault(); acceptGeneric()">
        <div class="row">
          <h2 id="gdlg-title" class="grow">🪄 Make generic</h2>
          <button type="button" class="mini" [disabled]="busy()" (click)="closeGeneric()" aria-label="Close">✕</button>
        </div>
        <div class="meta">Paste a request that worked for one host or VM: its concrete values (names, addresses, sizes,
          users, passwords, bridges, storage, images) become <span class="mono">[variables]</span>, without the model.
          Untick a value to leave it in the text; untick <i>default</i> to be asked for it every time.</div>
        <details class="meta" [open]="!gCands().length">
          <summary>original text</summary>
          <textarea name="gsource" class="mono ptext" rows="8" [(ngModel)]="gSource" (ngModelChange)="analyseSoon()"
            placeholder="e.g. Create a VM on node pve-02 named web-07, 8 GB of RAM, IP 10.0.0.17/24, gateway 10.0.0.1…"></textarea>
        </details>
        @if (gCands().length) {
          <table class="grid-table pvtable pgtable">
            <thead><tr><th>use</th><th>value found</th><th>variable</th><th>default</th><th>found as</th></tr></thead>
            <tbody>
              @for (c of gCands(); track c.id) {
                <tr [class.off]="!c.use">
                  <td><input type="checkbox" [name]="'guse-' + c.id" [ngModel]="c.use" (ngModelChange)="choose(c, { use: $event })"
                    [attr.aria-label]="'Make ' + (c.secret ? 'the password ' + c.name : c.value) + ' a variable'"></td>
                  <td class="mono">{{ c.value }}@if (c.count > 1) { <span class="meta"> ×{{ c.count }}</span> }</td>
                  <td><input [name]="'gname-' + c.id" [ngModel]="gNames[c.id] ?? c.name" (ngModelChange)="rename(c, $event)"
                    [disabled]="!c.use" [attr.aria-label]="'Variable name for ' + (c.secret ? 'the password' : c.value)"></td>
                  <td><label class="check"><input type="checkbox" [name]="'gdef-' + c.id" [ngModel]="c.default"
                    (ngModelChange)="choose(c, { default: $event })" [disabled]="!c.use || !c.can_default"
                    [attr.aria-label]="'Keep ' + c.name + ' as the default'">
                    {{ c.secret ? 'never' : c.default ? 'kept' : 'asked' }}</label></td>
                  <td class="meta">{{ c.kind }} · line {{ c.line }}@if (c.note) { <div class="perr">{{ c.note }}</div> }</td>
                </tr>
              }
            </tbody>
          </table>
        } @else if (gSource.trim() && !gBusy()) { <div class="meta">no concrete values found: pick them below</div> }
        <div class="row">
          <input name="gpick" class="grow" [(ngModel)]="gPick" (keydown.enter)="$event.preventDefault(); addPick()"
            placeholder="a value that was not found, e.g. 16" aria-label="A value of the text to make a variable">
          <button type="button" [disabled]="!gPick.trim()" (click)="addPick()">＋ make it a variable</button>
          @for (x of gExtra(); track x) {
            <span class="badge mono">{{ x }} <button type="button" class="mini" (click)="dropPick(x)" [attr.aria-label]="'Do not make ' + x + ' a variable'">✕</button></span>
          }
        </div>
        <div class="meta">the prompt that will be saved @if (gBusy()) { <span>· ⏳</span> }</div>
        <pre class="mono res pgpreview">@for (s of gSegs(); track $index) {@if (s.v) {<mark class="pvar">{{ s.t }}</mark>} @else {{{ s.t }}}}</pre>
        @for (e of gIssues().errors; track $index) { <div class="perr">✗ line {{ e.line }}: {{ e.message }}</div> }
        @for (w of gIssues().warnings; track $index) { <div class="meta">⚠ @if (w.line) {line {{ w.line }}: }{{ w.message }}</div> }
        @if (gVars().length) {
          <div class="row pvars">
            @for (v of gVars(); track v.name) {
              <span class="badge mono" [class.req]="v.required" [title]="summary(v)">{{ v.required ? '●' : '○' }} {{ v.name }}</span>
            }
          </div>
        }
        <div class="grid">
          <label>Name <input name="gname" [(ngModel)]="gf.name" required placeholder="e.g. Create a cloud-init VM"></label>
          <label>Tags <input name="gtags" [(ngModel)]="gf.tags" placeholder="vm, proxmox"></label>
          <label>Mode
            <select name="gmode" [(ngModel)]="gf.mode">
              <option value="">the mode selected in the chat</option>
              <option value="plan">plan (read only)</option><option value="auto">auto</option><option value="ask">ask (approve each call)</option>
            </select></label>
          <label class="check pcheck"><input type="checkbox" name="gprivate" [(ngModel)]="gf.private" [disabled]="!signedIn()"> 🔒 private</label>
        </div>
        @if (gMsg()) { <div class="note bad">{{ gMsg() }}</div> }
        <div class="row">
          <span class="grow"></span>
          <button type="button" [disabled]="busy()" (click)="closeGeneric()">Cancel</button>
          <button type="button" [disabled]="busy() || !gText().trim()" (click)="genericToEditor()" title="Open the result in the editor to change it before saving">✎ open in editor</button>
          <button type="submit" class="primary" [disabled]="busy() || gBusy() || !gf.name.trim() || !gText().trim() || gIssues().errors.length > 0">✓ Accept and save</button>
        </div>
      </form>
    </dialog>`,
})
export class PromptsPage {
  private api = inject(ApiService);
  close = output<void>();
  use = output<SavedPrompt>();
  /** Text to start a new prompt from (a chat message saved with 📚), or null. */
  draft = input<string | null>(null);
  draftUsed = output<void>();
  /** Without sign-in every prompt is shared. */
  signedIn = input(true);

  items = signal<SavedPrompt[]>([]);
  loaded = signal(false);
  open = signal(0);
  busy = signal(false);
  msg = signal<{ ok: boolean; text: string } | null>(null);
  q = '';
  private searchTimer?: ReturnType<typeof setTimeout>;

  private dlg = viewChild<ElementRef<HTMLDialogElement>>('dlg');
  private textArea = viewChild<ElementRef<HTMLTextAreaElement>>('text');
  editing = signal<SavedPrompt | null>(null);
  f: PromptForm = emptyForm();
  labels: Record<string, string> = {};
  helps: Record<string, string> = {};
  vars = signal<PromptVar[]>([]);
  issues = signal<{ errors: PromptIssue[]; warnings: PromptIssue[] }>({ errors: [], warnings: [] });
  dlgMsg = signal('');
  private parseTimer?: ReturnType<typeof setTimeout>;
  readonly summary = varSummary;
  gen = signal(false);
  goal = '';
  generating = signal(false);
  genNote = signal('');
  /** The model call in progress (✨ Generate, ✨ turn values into variables), shown in a box. */
  live = signal<GenLive | null>(null);
  private genAbort?: AbortController;

  // 🪄 Make generic
  private gdlg = viewChild<ElementRef<HTMLDialogElement>>('gdlg');
  gSource = '';
  gf: PromptForm = emptyForm();
  private gEditing: SavedPrompt | null = null;
  /** Label and help of the variables, by name: the ones typed in the editor, else the saved ones. */
  private gMeta: Record<string, { label: string; help: string }> = {};
  private gChoices: Record<string, GenericChoice> = {};
  gNames: Record<string, string> = {};
  gPick = '';
  gExtra = signal<string[]>([]);
  gCands = signal<GenericCandidate[]>([]);
  gText = signal('');
  gVars = signal<PromptVar[]>([]);
  gIssues = signal<{ errors: PromptIssue[]; warnings: PromptIssue[] }>({ errors: [], warnings: [] });
  gBusy = signal(false);
  gMsg = signal('');
  private gTimer?: ReturnType<typeof setTimeout>;
  private gSeq = 0;
  /** The preview split in plain text and [variables], to highlight them. */
  gSegs = computed(() => this.gText().split(/(\[[^\[\]\n]+\])/).filter(Boolean).map(t => ({ t, v: /^\[\p{L}[\p{L}\p{N}_.-]*[?+:=\]]/u.test(t) })));

  constructor() {
    this.load();
    effect(() => {
      const d = this.draft();
      if (d !== null) untracked(() => { this.startNew(d); this.draftUsed.emit(); });
    });
  }

  async load() {
    try {
      this.items.set((await this.api.prompts(this.q)).prompts);
      this.loaded.set(true);
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  search() { clearTimeout(this.searchTimer); this.searchTimer = setTimeout(() => this.load(), 200); }

  when(t: number | null) { return t ? new Date(t * 1000).toLocaleString() : 'never'; }

  startNew(text = '') {
    this.editing.set(null);
    this.f = { ...emptyForm(text), private: this.signedIn() };
    this.openEditor({});
  }

  edit(p: SavedPrompt) {
    this.editing.set(p);
    this.f = { name: p.name, description: p.description, tags: p.tags, mode: p.mode, private: p.private, text: p.text };
    this.openEditor(Object.fromEntries(p.variables.map(v => [v.name, v])));
  }

  duplicate(p: SavedPrompt) {
    this.editing.set(null);
    this.f = { name: p.name + ' (copy)', description: p.description, tags: p.tags, mode: p.mode, private: this.signedIn(), text: p.text };
    this.openEditor(Object.fromEntries(p.variables.map(v => [v.name, v])));
  }

  private openEditor(meta: Record<string, { label: string; help: string }>) {
    this.labels = Object.fromEntries(Object.entries(meta).map(([k, v]) => [k, v.label]));
    this.helps = Object.fromEntries(Object.entries(meta).map(([k, v]) => [k, v.help]));
    this.dlgMsg.set('');
    this.genNote.set('');
    this.vars.set([]);
    this.issues.set({ errors: [], warnings: [] });
    this.parseNow();
    this.dlg()?.nativeElement.showModal();
    setTimeout(() => this.textArea()?.nativeElement.focus());
  }

  closeEditor() {
    if (this.busy()) return;
    this.stopGenerate();
    const d = this.dlg()?.nativeElement;
    if (d?.open) d.close();
    this.editing.set(null);
  }

  onCancel(ev: Event) { if (this.busy()) { ev.preventDefault(); return; } this.closeEditor(); }

  parseSoon() { clearTimeout(this.parseTimer); this.parseTimer = setTimeout(() => this.parseNow(), 300); }

  private async parseNow() {
    const text = this.f.text;
    if (!text.trim()) { this.vars.set([]); this.issues.set({ errors: [], warnings: [] }); return; }
    try {
      const r = await this.api.parsePrompt(text);
      if (text !== this.f.text) return;   // the text changed meanwhile: a newer parse follows
      this.vars.set(r.variables);
      this.issues.set({ errors: r.errors, warnings: r.warnings });
    } catch (e) { this.dlgMsg.set((e as Error).message); }
  }

  async save() {
    clearTimeout(this.parseTimer);
    await this.parseNow();
    if (this.issues().errors.length) return;
    const body = {
      ...this.f,
      variables: this.vars().map(v => ({ name: v.name, label: this.labels[v.name] ?? '', help: this.helps[v.name] ?? '' })),
    };
    this.busy.set(true);
    this.dlgMsg.set('');
    try {
      const cur = this.editing();
      const r = cur ? await this.api.editPrompt(cur.id, body) : await this.api.addPrompt(body);
      this.busy.set(false);
      this.closeEditor();
      this.msg.set({ ok: true, text: `Prompt “${r.prompt.name}” saved` });
      await this.load();
    } catch (e) {
      this.dlgMsg.set((e as Error).message);
      this.busy.set(false);
    }
  }

  /** One model call that writes a prompt, streamed into the box; null when the user stopped it. */
  private async writeLive(b: { goal?: string; message?: string }, where: GenLive['where'], title: string): Promise<GeneratedPrompt | null> {
    const ctl = new AbortController();
    this.genAbort = ctl;
    this.generating.set(true);
    let cur: GenLive = { where, title, model: '', t0: Date.now(), steps: [], out: '' };
    this.live.set(cur);
    let pending = '', flush: ReturnType<typeof setTimeout> | undefined, gap = false;
    const show = () => { flush = undefined; cur = { ...cur, out: cur.out + pending }; pending = ''; this.live.set(cur); };
    const onEvent = (e: PromptGenEvent) => {
      if (ctl.signal.aborted) return;
      if (e.ev === 'token') {
        if (gap) { pending += '\n\n· · · next reply · · ·\n\n'; gap = false; }
        pending += e.text;
        flush ??= setTimeout(show, 120);   // a few updates per second, not one per token
        return;
      }
      if (pending) { clearTimeout(flush); show(); }
      if (e.ev === 'start') cur = { ...cur, model: `${e.provider} · ${e.model}` };
      else if (e.ev === 'step') { cur = { ...cur, steps: [...cur.steps, { at: Date.now(), text: e.text }] }; if (cur.out) gap = true; }
      this.live.set(cur);
    };
    try {
      return await this.api.generatePromptLive(b, onEvent, ctl.signal);
    } catch (e) {
      if (ctl.signal.aborted) return null;
      throw e;
    } finally {
      clearTimeout(flush);
      if (this.genAbort === ctl) { this.genAbort = undefined; this.generating.set(false); this.live.set(null); }
    }
  }

  /** ■ stop: the model call is stopped on the server too; nothing is changed. */
  stopGenerate() {
    const ctl = this.genAbort;
    if (!ctl) return;
    ctl.abort();
    this.genAbort = undefined;
    this.generating.set(false);
    this.live.set(null);
  }

  /** ✨ Generate: the model writes a prompt from the description; the editor opens with it, not saved. */
  async generate() {
    if (!this.goal.trim()) return;
    this.msg.set(null);
    try {
      const r = await this.writeLive({ goal: this.goal }, 'library', 'The model is writing the prompt');
      if (!r) { this.msg.set({ ok: true, text: 'Stopped: no prompt written' }); return; }
      this.gen.set(false);
      this.goal = '';
      this.editing.set(null);
      this.f = { ...r.prompt, private: this.signedIn() };
      this.openEditor({});
      this.genNote.set(`written by ${r.model}: check it before saving`);
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  /** ✨ In the editor: the concrete values of the text become [variables]. Fields already filled in are kept. */
  async variablize() {
    this.dlgMsg.set('');
    this.genNote.set('');
    try {
      const r = await this.writeLive({ message: this.f.text }, 'editor', 'The model is turning the values into [variables]');
      if (!r) { this.genNote.set('stopped: the text is unchanged'); return; }
      this.f = { ...this.f, text: r.prompt.text, name: this.f.name.trim() || r.prompt.name,
        description: this.f.description.trim() || r.prompt.description, tags: this.f.tags.trim() || r.prompt.tags,
        mode: this.f.mode || r.prompt.mode };
      this.genNote.set(`rewritten by ${r.model}: check it before saving`);
      await this.parseNow();
    } catch (e) { this.dlgMsg.set((e as Error).message); }
  }

  /** 🪄 Open "make generic" on a text; `form` and `editing` when it comes from the editor (saving edits that prompt). */
  startGeneric(text = '', form?: PromptForm, editing: SavedPrompt | null = null) {
    this.gSource = text;
    this.gf = form ? { ...form } : { ...emptyForm(), private: this.signedIn() };
    this.gEditing = editing;
    this.gMeta = Object.fromEntries((editing?.variables ?? []).map(v => [v.name, { label: v.label, help: v.help }]));
    this.gChoices = {};
    this.gNames = {};
    this.gPick = '';
    this.gExtra.set([]);
    this.gCands.set([]);
    this.gText.set('');
    this.gVars.set([]);
    this.gIssues.set({ errors: [], warnings: [] });
    this.gMsg.set('');
    this.gdlg()?.nativeElement.showModal();
    if (text.trim()) this.analyseNow();
    else setTimeout(() => this.gdlg()?.nativeElement.querySelector<HTMLTextAreaElement>('textarea')?.focus());
  }

  genericFromEditor() {
    const form = { ...this.f }, editing = this.editing();
    const typed = Object.fromEntries(this.vars().map(v => [v.name, { label: this.labels[v.name] ?? '', help: this.helps[v.name] ?? '' }]));
    this.closeEditor();
    this.startGeneric(form.text, form, editing);
    this.gMeta = { ...this.gMeta, ...typed };
  }

  analyseSoon() { clearTimeout(this.gTimer); this.gTimer = setTimeout(() => this.analyseNow(), 350); }

  /** True when the preview now matches the source text and the choices (false: failed, or a newer one follows). */
  async analyseNow(): Promise<boolean> {
    clearTimeout(this.gTimer);
    const seq = ++this.gSeq;
    if (!this.gSource.trim()) { this.gCands.set([]); this.gText.set(''); this.gVars.set([]); return true; }
    this.gBusy.set(true);
    try {
      const r = await this.api.generalizePrompt({ text: this.gSource, overrides: this.gChoices, extra: this.gExtra() });
      if (seq !== this.gSeq) return false;   // a newer analysis follows
      this.gCands.set(r.candidates);
      this.gText.set(r.text);
      this.gVars.set(r.variables);
      this.gIssues.set({ errors: r.errors, warnings: r.warnings });
      this.gMsg.set('');
      return true;
    } catch (e) {
      if (seq === this.gSeq) this.gMsg.set((e as Error).message);
      return false;
    } finally { if (seq === this.gSeq) this.gBusy.set(false); }
  }

  choose(c: GenericCandidate, patch: GenericChoice) {
    this.gChoices[c.id] = { ...this.gChoices[c.id], ...patch };
    this.analyseNow();
  }

  rename(c: GenericCandidate, name: string) {
    this.gNames[c.id] = name;
    this.gChoices[c.id] = { ...this.gChoices[c.id], name: name.trim() };
    this.analyseSoon();
  }

  addPick() {
    const v = this.gPick.trim();
    if (!v) return;
    if (!this.gExtra().includes(v)) this.gExtra.update(l => [...l, v]);
    this.gPick = '';
    this.analyseNow();
  }

  dropPick(v: string) { this.gExtra.update(l => l.filter(x => x !== v)); this.analyseNow(); }

  closeGeneric() {
    if (this.busy()) return;
    clearTimeout(this.gTimer);
    this.gSeq++;
    const d = this.gdlg()?.nativeElement;
    if (d?.open) d.close();
  }

  onGenericCancel(ev: Event) { if (this.busy()) { ev.preventDefault(); return; } this.closeGeneric(); }

  /** ✓ The preview is accepted: the template is saved (a new prompt, or the one being edited). */
  async acceptGeneric() {
    if (!(await this.analyseNow())) return;   // never save a preview older than the text and the choices
    if (this.gIssues().errors.length || !this.gf.name.trim() || !this.gText().trim()) return;
    this.busy.set(true);
    this.gMsg.set('');
    try {
      const body = { ...this.gf, text: this.gText(), variables: this.gVars().map(v => ({ name: v.name, label: this.gMeta[v.name]?.label ?? '', help: this.gMeta[v.name]?.help ?? '' })) };
      const cur = this.gEditing;
      const r = cur ? await this.api.editPrompt(cur.id, body) : await this.api.addPrompt(body);
      this.busy.set(false);
      this.closeGeneric();
      this.msg.set({ ok: true, text: `Prompt “${r.prompt.name}” saved, with ${r.prompt.variables.length} variable${r.prompt.variables.length === 1 ? '' : 's'}` });
      await this.load();
    } catch (e) {
      this.gMsg.set((e as Error).message);
      this.busy.set(false);
    }
  }

  /** ✎ The result goes to the editor, to add labels and help or change the text before saving. */
  genericToEditor() {
    const form = { ...this.gf, text: this.gText() }, editing = this.gEditing;
    this.closeGeneric();
    this.editing.set(editing);
    this.f = form;
    this.openEditor(this.gMeta);
    this.genNote.set('made generic: check it before saving');
  }

  async addExamples() {
    this.busy.set(true);
    try {
      const r = await this.api.promptExamples();
      this.msg.set({ ok: true, text: r.added.length ? `Added ${r.added.length} example prompt${r.added.length === 1 ? '' : 's'}, shared: ${r.added.join(', ')}` : 'The examples are already in the library' });
      await this.load();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }

  async togglePrivate(p: SavedPrompt) {
    try {
      await this.api.editPrompt(p.id, { private: !p.private });
      await this.load();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  async remove(p: SavedPrompt) {
    if (!confirm(`Delete the prompt “${p.name}”?${p.private ? '' : ' It is shared: it is deleted for everyone.'}`)) return;
    try {
      await this.api.deletePrompt(p.id);
      this.msg.set({ ok: true, text: `Prompt “${p.name}” deleted` });
      await this.load();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  async importFile(list: FileList | null) {
    const file = list?.[0];
    if (!file) return;
    this.busy.set(true);
    try {
      const r = await this.api.promptsImport(await file.text());
      const skipped = r.skipped.length ? `, ${r.skipped.length} skipped (${r.skipped.slice(0, 3).map(s => `${s.name}: ${s.reason}`).join('; ')}${r.skipped.length > 3 ? '…' : ''})` : '';
      this.msg.set({ ok: r.added > 0 || !r.skipped.length, text: `${r.added} prompt${r.added === 1 ? '' : 's'} imported${skipped}` });
      await this.load();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }
}


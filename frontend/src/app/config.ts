import { ChangeDetectionStrategy, Component, ElementRef, computed, effect, inject, output, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, ChatMode, Config, Prefs } from './api.service';

type ConfigTab = 'prefs' | 'mcp' | 'models' | 'llm' | 'proxmox' | 'ssh' | 'general' | 'auth';
const TAB_KEY = 'infrachat_config_tab';
interface ProviderDraft { api_key: string; model: string; base_url: string }
const emptyServer = () => ({ label: '', host: '', port: '22', user: '', password: '', sudo_password: '', key_path: '', vmid: '', tags: '' });

@Component({
  selector: 'app-config',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './config.html',
})
export class ConfigPage {
  private api = inject(ApiService);
  changed = output<void>();
  close = output<void>();

  cfg = signal<Config | null>(null);
  msg = signal<{ ok: boolean; text: string } | null>(null);
  busy = signal(false);

  // form drafts (mutable objects bound with ngModel)
  pdraft: Record<string, ProviderDraft> = {};
  ollama = { host: '', model: '' };
  newProv = { name: '', base_url: '', api_key: '', model: '' };
  pve = { host: '', port: '8006', user: '', password: '', verify_ssl: '', token_id: '', token_secret: '', image: '' };
  linuxImage = '';
  srv = emptyServer();       // the "New server" form
  ed = emptyServer();        // the server being edited, in the modal dialog
  editing = signal<number | null>(null);
  editMsg = signal('');      // an error while saving, shown inside the dialog
  private editDialog = viewChild<ElementRef<HTMLDialogElement>>('editDialog');
  serverSort = signal<'none' | 'asc' | 'desc'>('none');
  sortLabel = computed(() => ({ none: '⇅ sort', asc: '↓ A→Z', desc: '↑ Z→A' })[this.serverSort()]);
  serverQuery = signal('');
  servers = computed(() => {
    // search: every word must appear in the label, host, user, tags or VMID (case-insensitive)
    const words = this.serverQuery().toLowerCase().split(/\s+/).filter(Boolean);
    const list = (this.cfg()?.servers ?? []).filter(s => {
      const hay = `${s.label} ${s.host} ${s.user} ${s.tags} ${s.vmid ? 'vmid ' + s.vmid : ''}`.toLowerCase();
      return words.every(w => hay.includes(w));
    });
    const d = this.serverSort();
    if (d === 'none') return list;
    const k = d === 'asc' ? 1 : -1;
    return [...list].sort((x, y) => k * x.label.localeCompare(y.label, undefined, { numeric: true, sensitivity: 'base' }));
  });
  // ── my preferences (per user) ──
  prefs = signal<Prefs | null>(null);
  notifyPerm = signal<string>(typeof Notification === 'undefined' ? 'unsupported' : Notification.permission);

  async loadPrefs() {
    try { this.prefs.set((await this.api.prefs()).prefs); } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  async savePref(p: Partial<Prefs>, ok: string) {
    try {
      this.prefs.set((await this.api.savePrefs(p)).prefs);
      this.msg.set({ ok: true, text: ok });
      this.changed.emit();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  setDefaultMode(m: ChatMode) { return this.savePref({ mode: m }, `New requests start in ${m} mode`); }

  async allowNotifications() {
    if (typeof Notification === 'undefined') return;
    this.notifyPerm.set(await Notification.requestPermission());
  }

  testNotification() {
    try { new Notification('InfraChat', { body: 'Notifications work: you will see one when a request ends.', icon: '/icon-192.png' }); }
    catch (e) { this.msg.set({ ok: false, text: 'This browser refused the notification: ' + (e as Error).message }); }
  }

  cycleSort() { this.serverSort.update(d => (d === 'none' ? 'asc' : d === 'asc' ? 'desc' : 'none')); }

  tabs: { id: ConfigTab; label: string }[] = [
    { id: 'general', label: 'General' },
    { id: 'mcp', label: 'MCP servers' },
    { id: 'models', label: 'Models' },
    { id: 'llm', label: 'LLM providers' },
    { id: 'proxmox', label: 'Proxmox' },
    { id: 'ssh', label: 'SSH servers' },
    { id: 'auth', label: 'Authentication' },
    { id: 'prefs', label: 'My preferences' },
  ];
  tab = signal<ConfigTab>(this.loadTab());
  authForm = { enabled: true, url: '', base_dn: '', users_dn: '', bind_dn: '', bind_password: '', flavor: 'lldap', lldap_url: '',
    registration: true, session_minutes: '720' };
  settings = { max_tool_rounds: '', llm_timeout: '', allowed_origins: '', streaming: true, log_level: 'info', router_heuristic: true,
    cache_enabled: true, cache_ttl: '', redis_url: '', memory_enabled: true, memory_provider: '', memory_model: '', memory_embed_model: '', memory_facts: '', memory_chars: '', memory_chunk: '', attach_chars: '', history_chars: '', web_search: false, software_versions: false, searxng_url: '', web_proxy: '', web_ca_bundle: '', vision_provider: '', vision_model: '' };

  chat = { provider: '', model: '' };
  private models = signal<Record<string, string[]>>({});
  private loadingModels = new Set<string>();

  constructor() {
    this.loadPrefs();
    this.load();
    this.loadChat();
    effect(() => { try { localStorage.setItem(TAB_KEY, this.tab()); } catch { /* storage unavailable */ } });
  }

  private loadTab(): ConfigTab {
    try {
      const t = localStorage.getItem(TAB_KEY) as ConfigTab;
      if (this.tabs.some(x => x.id === t)) return t;
    } catch { /* noop */ }
    return 'general';
  }

  modelsOf(provider: string): string[] { return this.models()[provider] ?? []; }
  withCurrent(list: string[], current: string): string[] { return !current || list.includes(current) ? list : [current, ...list]; }

  /** Fetch the models of a provider once (the server caches the list for a minute). */
  async loadModels(provider: string, force = false) {
    if (!provider || (!force && (this.models()[provider] || this.loadingModels.has(provider)))) return;
    this.loadingModels.add(provider);
    try {
      const r = await this.api.models(provider);
      this.models.update(m => ({ ...m, [provider]: r.models }));
    } catch { /* the field falls back to free text */ }
    finally { this.loadingModels.delete(provider); }
  }

  private async loadChat() {
    try {
      const s = await this.api.status();
      this.chat = { provider: s.provider, model: s.model };
      this.models.update(m => ({ ...m, [s.provider]: s.models }));
      this.loadModels(this.settings.memory_provider);
      this.loadModels(this.settings.vision_provider);
    } catch { /* noop */ }
  }

  async setChatProvider(p: string) {
    this.busy.set(true); this.msg.set(null);
    try {
      const r = await this.api.setProvider(p);
      this.chat = { provider: r.provider, model: r.model };
      await this.loadModels(p, true);
      this.msg.set({ ok: true, text: `Chat provider: ${r.provider} (${r.model})` });
      this.changed.emit();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); await this.loadChat(); }
    finally { this.busy.set(false); }
  }

  async setChatModel(m: string) {
    this.busy.set(true); this.msg.set(null);
    try {
      await this.api.setModel(m);
      this.chat = { ...this.chat, model: m };
      this.msg.set({ ok: true, text: `Chat model: ${m}` });
      this.changed.emit();
    } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    finally { this.busy.set(false); }
  }

  saveVisionModel() {
    this.run('Image model saved', () => this.api.cfg('PUT', '/settings',
      { vision_provider: this.settings.vision_provider, vision_model: this.settings.vision_model }));
  }

  saveMemoryModel() {
    this.run('Memory model saved', () => this.api.cfg('PUT', '/settings',
      { memory_provider: this.settings.memory_provider, memory_model: this.settings.memory_model,
        memory_embed_model: this.settings.memory_embed_model }));
  }

  /** Tags in .env are separated by a comma or a semicolon. */
  tagList(tags: string): string[] { return tags.split(/[,;]/).map(x => x.trim()).filter(Boolean); }

  private async load() {
    try { this.apply(await this.api.config()); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  private apply(c: Config) {
    this.cfg.set(c);
    this.pdraft = Object.fromEntries(c.providers.map(p =>
      [p.name, { api_key: '', model: p.model, base_url: p.base_url }]));
    this.ollama = { host: c.ollama.host, model: c.ollama.model };
    const p = c.proxmox;
    this.pve = { host: p.host, port: p.port, user: p.user, password: '', verify_ssl: p.verify_ssl,
      token_id: p.token_id, token_secret: '', image: p.image };
    this.linuxImage = c.linux.image;
    const a = c.auth;
    this.authForm = { enabled: a.enabled, url: a.url, base_dn: a.base_dn, users_dn: a.users_dn, bind_dn: a.bind_dn, bind_password: '',
      flavor: a.flavor, lldap_url: a.lldap_url, registration: a.registration, session_minutes: String(a.session_minutes) };
    this.settings = { max_tool_rounds: String(c.settings.max_tool_rounds), llm_timeout: String(c.settings.llm_timeout), allowed_origins: c.settings.allowed_origins, streaming: c.settings.streaming, log_level: c.settings.log_level,
      router_heuristic: c.settings.router_heuristic, cache_enabled: c.settings.cache.enabled,
      cache_ttl: String(c.settings.cache.ttl), redis_url: c.settings.cache.redis_url,
      memory_enabled: c.settings.memory.enabled, memory_provider: c.settings.memory.provider, memory_model: c.settings.memory.model, memory_embed_model: c.settings.memory.embed_model,
      memory_facts: String(c.settings.memory.facts), memory_chars: String(c.settings.memory.chars),
      memory_chunk: c.settings.memory.chunk, attach_chars: c.settings.attach.chars, history_chars: c.settings.history.chars,
      web_search: c.settings.web.search, software_versions: c.settings.web.versions, searxng_url: c.settings.web.searxng_url, web_proxy: c.settings.web.proxy, web_ca_bundle: c.settings.web.ca_bundle,
      vision_provider: c.settings.vision.provider, vision_model: c.settings.vision.model };
    if (this.chat.provider) {
      this.loadModels(c.settings.memory.provider || this.chat.provider);
      this.loadModels(c.settings.vision.provider || this.chat.provider);
    }
  }

  /** Run a write, show the outcome and refresh the config + the sidebar. */
  private async run(ok: string, call: () => Promise<Config>): Promise<boolean> {
    this.busy.set(true);
    this.msg.set(null);
    try {
      this.apply(await call());
      this.msg.set({ ok: true, text: ok });
      this.changed.emit();
      return true;
    } catch (e) {
      this.msg.set({ ok: false, text: (e as Error).message });
      return false;
    } finally { this.busy.set(false); }
  }

  saveOllama() { this.run('Ollama updated', () => this.api.cfg('PUT', '/ollama', this.ollama)); }

  saveProvider(name: string) {
    const d = this.pdraft[name];
    const body: Record<string, unknown> = { model: d.model, base_url: d.base_url };
    if (d.api_key) body['api_key'] = d.api_key;
    this.run(`Provider ${name} saved`, () => this.api.cfg('PUT', '/providers/' + name, body));
  }

  removeProvider(name: string, custom: boolean) {
    const t = custom ? `Delete provider "${name}"?` : `Remove the API key of "${name}"?`;
    if (confirm(t)) this.run(`Provider ${name} removed`, () => this.api.cfg('DELETE', '/providers/' + name));
  }

  async addProvider() {
    if (await this.run(`Provider ${this.newProv.name} added`, () => this.api.cfg('POST', '/providers', this.newProv)))
      this.newProv = { name: '', base_url: '', api_key: '', model: '' };
  }

  savePve(clear?: 'password' | 'token_secret') {
    const body: Record<string, unknown> = { ...this.pve };
    if (clear) body['clear_' + clear] = true;
    this.run('Proxmox host saved, MCP restarted', () => this.api.cfg('PUT', '/proxmox', body));
  }

  webTest = signal<{ search?: { ok: boolean; results?: number; first?: string; error?: string; url: string };
                    versions?: { ok: boolean; latest?: string; error?: string; via?: string } } | null>(null);
  async testWeb() {
    this.webTest.set(null);
    try { this.webTest.set(await this.api.webTest()); } catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  saveSettings() {
    this.run('Settings saved', () => this.api.cfg('PUT', '/settings', this.settings));
  }

  saveLinuxImage() {
    this.run('Image saved, MCP restarted', () => this.api.cfg('PUT', '/linux', { image: this.linuxImage }));
  }

  saveAuth() {
    const turningOff = this.cfg()?.auth.enabled && !this.authForm.enabled;
    if (turningOff && !confirm('Turn authentication OFF? Anyone who can reach this page will be able to run commands on your servers.')) return;
    this.run('Authentication settings saved', () => this.api.cfg('PUT', '/auth', { ...this.authForm, confirm_disable: !!turningOff }));
  }

  async testAuth() {
    this.msg.set(null);
    try { const r = await this.api.testAuth(); this.msg.set({ ok: true, text: `Directory reachable: ${r.users} user(s) under ${r.users_dn}` }); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  clearCache() { this.run('Cache cleared', () => this.api.cfg('POST', '/cache/clear')); }

  restart(name: string) { this.run(`MCP ${name} restarted`, () => this.api.cfg('POST', `/mcp/${name}/restart`)); }

  /** Open the modal dialog to edit a server (passwords are never sent back: empty = unchanged). */
  editServer(i: number) {
    const s = this.cfg()!.servers.find(x => x.index === i)!;
    this.ed = { label: s.label, host: s.host, port: s.port, user: s.user, password: '', sudo_password: '', key_path: s.key_path, vmid: s.vmid, tags: s.tags };
    this.editMsg.set('');
    this.editing.set(i);
    this.editDialog()?.nativeElement.showModal();
  }

  /** Close the dialog without saving (Cancel, ✕, or Esc). Ignored while a save is running. */
  cancelEdit() {
    if (this.busy()) return;
    const d = this.editDialog()?.nativeElement;
    if (d?.open) d.close();
    this.ed = emptyServer();
    this.editing.set(null);
    this.editMsg.set('');
  }

  /** Esc closes a modal dialog by itself: keep it open while saving, otherwise discard the edit. */
  onDialogCancel(ev: Event) {
    if (this.busy()) { ev.preventDefault(); return; }
    this.cancelEdit();
  }

  async addServer() {
    if (await this.run('Server added, Linux MCP restarted', () => this.api.cfg('POST', '/servers', this.srv))) this.srv = emptyServer();
  }

  async saveEdit() {
    const i = this.editing();
    if (i === null) return;
    this.busy.set(true);
    this.editMsg.set('');
    try {
      this.apply(await this.api.cfg('PUT', '/servers/' + i, this.ed));
      this.msg.set({ ok: true, text: 'Server updated, Linux MCP restarted' });
      this.changed.emit();
      this.busy.set(false);
      this.cancelEdit();
    } catch (e) {
      this.editMsg.set((e as Error).message);   // stays open: the user can fix the values
      this.busy.set(false);
    }
  }

  async removeServer(i: number, label: string) {
    if (!confirm(`Delete server "${label}"?`)) return;
    await this.run('Server deleted, Linux MCP restarted', () => this.api.cfg('DELETE', '/servers/' + i));
  }
}

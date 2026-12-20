import { Injectable, signal } from '@angular/core';

export interface Status {
  provider: string;
  providers: string[];
  local: boolean;
  endpoint: string;
  model: string;
  models: string[];
  mcp: Record<string, number>;
  tools: Record<string, { name: string; description: string }[]>;
  servers: string[];
  version: string;
}

export interface ProviderCfg {
  name: string; custom: boolean; base_url: string; key_set: boolean;
  model: string; default_model: string; active: boolean;
}
export interface ServerCfg {
  index: number; label: string; host: string; port: string; user: string;
  key_path: string; vmid: string; tags: string; password_set: boolean; sudo_password_set: boolean;
}
export interface McpCfg {
  name: string; image: string; status: string; running: boolean; tools: number;
  error: string; command: string; config: { key: string; value: string }[];
}
export interface Config {
  writable: boolean; env_file: string;
  providers: ProviderCfg[];
  ollama: { host: string; model: string; active: boolean };
  proxmox: {
    image: string; host: string; port: string; user: string; verify_ssl: string;
    token_id: string; password_set: boolean; token_secret_set: boolean;
  };
  linux: { image: string };
  settings: { max_tool_rounds: number; default_max_tool_rounds: number; llm_timeout: number; default_llm_timeout: number; allowed_origins: string; streaming: boolean; log_level: 'info' | 'debug';
    router_heuristic: boolean;
    memory: { enabled: boolean; provider: string; model: string; embed_model: string; providers: string[]; facts: number; chars: number;
      default_facts: number; default_chars: number; chunk: string; chunk_now: number };
    attach: { chars: string; chars_now: number };
    history: { chars: string; chars_now: number };
    web: { search: boolean; versions: boolean; searxng_url: string; searxng_default: string; proxy: string; ca_bundle: string };
    vision: { provider: string; model: string; auto: string };
    cache: { enabled: boolean; backend: 'memory' | 'redis'; entries: number; hits: number; misses: number; ttl: number; error: string; redis_url: string } };
  servers: ServerCfg[];
  mcps: McpCfg[];
  auth: AuthSettings;
}

export interface User { username: string; display_name: string; email: string; service: boolean }
export interface UserRow extends User { created: string; you: boolean; online: boolean; last_seen: number | null }
export interface AuthConfig { auth: boolean; registration: boolean; version: string }
export interface AuthSettings {
  enabled: boolean; url: string; base_dn: string; users_dn: string; bind_dn: string; bind_password_set: boolean;
  flavor: 'lldap' | 'generic'; lldap_url: string; registration: boolean; session_minutes: number;
}
export interface AuditItem {
  id: number; ts: number; user: string; ip: string; ua: string; session: string; chat: string; category: string;
  action: string; target: string; status: string; detail: unknown; duration_ms: number | null;
}
export interface AuditFilters {
  q?: string; user?: string; category?: string; action?: string; status?: string; chat?: string; since?: string; until?: string;
}

export interface MemFact {
  id: number; entity_id: number; attribute: string; value: string; target: string | null; target_id: number | null;
  statement: string; private: boolean; confidence: number; source: 'extract' | 'chat' | 'user'; chat: string;
  author: string; previous: string; updated: number; seen: number; disputed: boolean; disputed_by: string; stale: boolean;
}
/** Why the memory offered an item: words of the request it shares, similarity in meaning, the host it belongs to. */
export interface MemWhy { match?: string[]; similar?: number; of?: string }
/** A suggested memory fix: applied by posting its `op`. */
export interface MemSuggestion {
  type: 'wrong' | 'duplicate' | 'move'; text: string; op: { op: 'delete' | 'move'; fact: number; entity?: string; attribute?: string };
  facts: { id: number; entity: string; attribute: string; value: string }[];
}
export interface MemEntity { id: number; name: string; kind: string; aliases: string[]; updated: number; facts: MemFact[] }
export interface MemGraph {
  nodes: { id: number; name: string; kind: string; facts: number }[];
  edges: { id: number; source: number; target: number; label: string }[];
}
export interface MemStatus {
  enabled: boolean; provider: string; model: string; chats: number; entities: number; facts: number; scanned: number;
  errors: number; queued: number; current: string; processed: number; facts_learned: number; last_error: string;
  recipes: number; documents: number;
}
export interface MemRecipe {
  id: number; name: string; goal: string; applies_to: string; params: { name: string; description: string; example: string }[];
  tags: string; private: boolean; source: string; author: string; version: number; uses: number; last_used: number | null;
  updated: number; steps: string; verify: string; previous: string; chat: string;
}
export interface MemDocument {
  id: number; name: string; kind: string; entity_id: number | null; entity: string | null; description: string; size: number;
  private: boolean; source: string; author: string; updated: number; content?: string;
}
export interface MemFactInput {
  subject: string; kind: string; attribute: string; value: string; statement: string; related: string;
  multi_valued: boolean; private: boolean;
}

export interface HostInfo { name: string; calls: number; changes: number; last: number | null; configured: boolean }
export interface HostCall {
  id: number; ts: number; user: string; chat: string; tool: string; status: string; duration_ms: number | null;
  purpose: string; command: string; args: Record<string, unknown>; hosts: string[]; change: boolean; result: string;
}

export type ChatMode = 'plan' | 'auto' | 'ask';
/** Per-user preferences (Configuration › My preferences). */
export interface Prefs { mode: ChatMode; confirm_destructive: boolean; notify: boolean }
/** An action a running request waits for the user to approve. */
export interface Approval {
  id: string; name: string; args: Record<string, unknown>; purpose: string; destructive: boolean; mode: ChatMode; hosts: string[];
}

export interface ChatInfo { id: string; title: string; updated: number; running?: boolean; snippet?: string }

export interface ChatFile { id: string; name: string; mime: string; size: number; kind: 'image' | 'pdf' | 'docx' | 'text' }
/** A file chosen in the composer, ready to send (images already shrunk). */
export interface Upload { name: string; type: string; data: string; size: number; preview?: string }

/** A memory fact given to the model for a request (shown under the question). */
export interface MemRef { id: number; name: string; goal?: string; kind?: string; why?: MemWhy }
export interface MemUsed {
  id: number; entity: string; attribute: string; value: string; private: boolean; source: string;
  why?: 'named' | 'general' | 'topic' | 'linked' | ''; match?: string[]; stale?: boolean; updated?: number;
}

/** A [variable] of a prompt, extracted from its text by the server (label and help are written by the user). */
export interface PromptVar {
  name: string; required: boolean; multiple: boolean; type: 'text' | 'number' | 'choice' | 'server' | 'vm';
  default: string | null; choices: string[]; label: string; help: string; order: number;
}
export interface PromptIssue { line: number; message: string }
export interface PromptParse { variables: PromptVar[]; errors: PromptIssue[]; warnings: PromptIssue[] }
export type GeneratedPrompt = PromptParse & {
  prompt: { name: string; description: string; tags: string; mode: '' | ChatMode; text: string }; model: string };
/** What the server says while the model writes a prompt (`done` and `error` end the stream). */
export type PromptGenEvent =
  | { ev: 'start'; provider: string; model: string }
  | { ev: 'step'; text: string }
  | { ev: 'token'; text: string }
  | { ev: 'done'; data: GeneratedPrompt }
  | { ev: 'error'; error: string };
export interface SavedPrompt {
  id: number; name: string; text: string; description: string; tags: string; mode: '' | ChatMode;
  variables: PromptVar[]; private: boolean; author: string; uses: number; last_used: number | null; created: number; updated: number;
}
/** A concrete value found by 🪄 Make generic, that can become a [variable] (the value of a password is masked). */
export interface GenericCandidate {
  id: string; name: string; value: string; type: 'text' | 'number' | 'server'; kind: string; line: number; count: number;
  use: boolean; default: boolean; can_default: boolean; required: boolean; secret: boolean; note: string;
}
export interface GenericChoice { use?: boolean; name?: string; default?: boolean }
/** What the fill panel works on: a saved prompt (id) or a message typed in the chat (no id). */
export interface PromptToFill { id?: number; name: string; text: string; mode: '' | ChatMode; variables: PromptVar[]; errors?: PromptIssue[] }
/** Error thrown by ApiService: `body` is the server's JSON (e.g. `fields` for a prompt that cannot be rendered). */
export interface ApiError extends Error { status?: number; body?: { error?: string; fields?: Record<string, string> } }

export type ChatEvent =
  | { ev: 'snapshot'; data: { events: [string, unknown][]; live: string } }
  | { ev: 'user'; data: { text: string; files?: ChatFile[]; mode?: ChatMode } }
  | { ev: 'approval'; data: Approval }
  | { ev: 'approval_result'; data: { id: string; decision: 'approve' | 'deny' | 'timeout'; by: string } }
  | { ev: 'attachment'; data: ChatFile & { sec: number; chars?: number; model?: string; truncated?: boolean; error?: string } }
  | { ev: 'stopped'; data: { sec: number } }
  | { ev: 'route'; data: { domains: string[]; via?: string } }
  | { ev: 'tool_call'; data: { id: string; name: string; args: unknown; purpose?: string } }
  | { ev: 'tool_result'; data: { id: string; name: string; sec: number; result: string; error: boolean; blocked?: boolean } }
  | { ev: 'llm'; data: { sec: number; prompt: number | null; completion: number | null } }
  | { ev: 'token'; data: { text: string } }
  | { ev: 'memory'; data: { facts: number; available?: number; named_available?: number; named_given?: number; items?: MemUsed[]; recipes?: MemRef[]; documents?: MemRef[] } }
  | { ev: 'answer'; data: { text: string } }
  | { ev: 'done'; data: { sec: number; in: number; out: number } }
  | { ev: 'error'; data: { message: string } };

@Injectable({ providedIn: 'root' })
export class ApiService {
  /** Set when the server says the session is gone (expired, logged out elsewhere): the app shows the sign-in page. */
  unauthorized = signal(false);

  async json<T>(path: string, init?: RequestInit): Promise<T> {
    const r = await fetch(path, init);
    const body = await r.json().catch(() => ({ error: `invalid response (HTTP ${r.status})` }));
    if (r.status === 401 && !path.startsWith('/api/auth/login')) this.unauthorized.set(true);
    if (!r.ok) {
      const e = new Error(body.error ?? `HTTP ${r.status}`) as ApiError;
      e.status = r.status;
      e.body = body;
      throw e;
    }
    return body as T;
  }

  private send<T>(method: 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown): Promise<T> {
    return this.json<T>(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }

  // authentication and users
  authConfig = () => this.json<AuthConfig>('/api/auth/config');
  me = () => this.json<{ user: User; auth: boolean }>('/api/auth/me');
  login = (username: string, password: string) => this.send<{ user: User }>('POST', '/api/auth/login', { username, password });
  register = (b: { username: string; password: string; display_name: string; email: string }) =>
    this.send<{ user: User }>('POST', '/api/auth/register', b);
  logout = () => this.send<{ ok: boolean }>('POST', '/api/auth/logout', {});
  saveProfile = (b: { display_name: string; email: string }) => this.send<{ user: User }>('PUT', '/api/auth/profile', b);
  changePassword = (current: string, next: string) =>
    this.send<{ ok: boolean; other_sessions_closed: number }>('POST', '/api/auth/password', { current, new: next });
  users = () => this.json<{ users: UserRow[]; registration: boolean }>('/api/users');
  createUser = (b: { username: string; password: string; display_name: string; email: string }) => this.send<unknown>('POST', '/api/users', b);
  updateUser = (u: string, b: { display_name: string; email: string }) => this.send<unknown>('PUT', '/api/users/' + u, b);
  resetPassword = (u: string, password: string) => this.send<unknown>('POST', `/api/users/${u}/password`, { password });
  deleteUser = (u: string) => this.send<unknown>('DELETE', '/api/users/' + u);
  testAuth = () => this.send<{ ok: boolean; users: number; flavor: string; users_dn: string }>('POST', '/api/config/auth/test', {});

  // audit trail
  private auditQuery(f: AuditFilters, extra: Record<string, string> = {}): string {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...f, ...extra })) if (v) p.set(k, String(v));
    return p.toString();
  }
  audit = (f: AuditFilters, before?: number) =>
    this.json<{ total: number; items: AuditItem[]; next: number | null }>(
      '/api/audit?' + this.auditQuery(f, { limit: '100', ...(before ? { before: String(before) } : {}) }));
  auditFacets = () => this.json<{ users: string[]; categories: string[]; actions: string[]; statuses: string[] }>('/api/audit/facets');
  auditExportUrl = (f: AuditFilters, format: 'csv' | 'json') => '/api/audit/export?' + this.auditQuery(f, { format });

  private post<T>(path: string, body: unknown): Promise<T> {
    return this.json<T>(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }

  // per-host history (from the audit trail)
  hosts = () => this.json<{ hosts: HostInfo[] }>('/api/hosts');
  hostHistory = (host: string, changes: boolean, days = '', before?: number) => this.json<{ host: string; items: HostCall[]; next: number | null }>(
    '/api/hosts/history?' + new URLSearchParams({ host, changes: changes ? '1' : '', days, ...(before ? { before: String(before) } : {}) }).toString());
  // long-term memory
  memory = (q = '', kind = '', scope = '') => this.json<{ entities: MemEntity[]; kinds: string[] }>(
    '/api/memory?' + new URLSearchParams({ q, kind, scope }).toString());
  memoryGraph = () => this.json<MemGraph>('/api/memory/graph');
  memoryStatus = () => this.json<MemStatus>('/api/memory/status');
  memoryRescan = (all: boolean) => this.send<{ queued: number }>('POST', '/api/memory/rescan', { all });
  addFact = (f: MemFactInput) => this.send<{ fact: MemFact }>('POST', '/api/memory/facts', f);
  editFact = (id: number, f: Partial<{ attribute: string; value: string; statement: string; private: boolean; related: string }>) =>
    this.send<{ fact: MemFact }>('PUT', '/api/memory/facts/' + id, f);
  deleteFact = (id: number) => this.send<{ ok: boolean }>('DELETE', '/api/memory/facts/' + id);
  disputeFact = (id: number, wrong = true) => this.send<{ fact: MemFact }>('POST', `/api/memory/facts/${id}/dispute`, { wrong });
  memoryCleanup = () => this.json<{ suggestions: MemSuggestion[] }>('/api/memory/cleanup');
  applyCleanup = (op: MemSuggestion['op']) => this.send<{ action: string }>('POST', '/api/memory/cleanup', op);
  editEntity = (id: number, e: { name?: string; kind?: string; aliases?: string }) =>
    this.send<{ ok: boolean }>('PUT', '/api/memory/entities/' + id, e);
  memoryImport = (text: string) => this.json<{ entities: number; facts: number; unchanged: number; skipped: number; scans: number; recipes: number; documents: number }>(
    '/api/memory/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: text });
  models = (provider: string) => this.json<{ provider: string; models: string[] }>('/api/models?' + new URLSearchParams({ provider }).toString());
  // prompt library
  prompts = (q = '') => this.json<{ prompts: SavedPrompt[]; modes: ChatMode[] }>('/api/prompts?' + new URLSearchParams({ q }).toString());
  prompt = (id: number) => this.json<{ prompt: SavedPrompt }>('/api/prompts/' + id);
  addPrompt = (p: object) => this.send<{ prompt: SavedPrompt }>('POST', '/api/prompts', p);
  editPrompt = (id: number, p: object) => this.send<{ prompt: SavedPrompt }>('PUT', '/api/prompts/' + id, p);
  deletePrompt = (id: number) => this.send<{ ok: boolean }>('DELETE', '/api/prompts/' + id);
  parsePrompt = (text: string) => this.send<PromptParse>('POST', '/api/prompts/parse', { text });
  /** With `id` the saved prompt is rendered and counted as used; with `text`, the text as it is (preview, chat message). */
  renderPrompt = (b: { id?: number; text?: string; values: Record<string, string | string[]> }) =>
    this.send<{ text: string; mode: '' | ChatMode; prompt?: { id: number; name: string } }>('POST', '/api/prompts/render', b);
  /** A template written by the chat model (not saved): from a description, or from a message sent in the chat. */
  generatePrompt = (b: { goal?: string; message?: string }) => this.send<GeneratedPrompt>('POST', '/api/prompts/generate', b);
  /** The same, streamed: `onEvent` gets what is happening (steps, the text the model writes) until the result.
   *  Aborting `signal` stops the model call on the server. */
  async generatePromptLive(b: { goal?: string; message?: string }, onEvent: (e: PromptGenEvent) => void,
                           signal: AbortSignal): Promise<GeneratedPrompt> {
    const r = await fetch('/api/prompts/generate', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...b, stream: true }), signal,
    });
    if (r.status === 401) this.unauthorized.set(true);
    if (!r.ok || !r.body) {
      const e = await r.json().catch(() => ({}));
      throw new Error(e.error ?? `HTTP ${r.status}`);
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let k: number;
      while ((k = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, k).trim();
        buf = buf.slice(k + 1);
        if (!line) continue;
        const e = JSON.parse(line) as PromptGenEvent;
        if (e.ev === 'done') return e.data;
        if (e.ev === 'error') throw new Error(e.error);
        onEvent(e);
      }
    }
    throw new Error('the server closed the connection before the prompt was written');
  }
  /** 🪄 The concrete values of a text turned into [variables], with the choices made in the preview. */
  generalizePrompt = (b: { text: string; overrides?: Record<string, GenericChoice>; extra?: string[] }) =>
    this.send<PromptParse & { text: string; candidates: GenericCandidate[] }>('POST', '/api/prompts/generalize', b);
  promptExamples = () => this.send<{ added: string[] }>('POST', '/api/prompts/examples', {});
  promptChoices = () => this.json<{ servers: string[]; vms: string[] }>('/api/prompts/choices');
  promptsImport = (text: string) => this.json<{ added: number; skipped: { name: string; reason: string }[] }>(
    '/api/prompts/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: text });

  recipes = (q = '') => this.json<{ recipes: MemRecipe[] }>('/api/memory/recipes?' + new URLSearchParams({ q }).toString());
  addRecipe = (r: object) => this.send<{ recipe: MemRecipe }>('POST', '/api/memory/recipes', r);
  editRecipe = (id: number, r: object) => this.send<{ recipe: MemRecipe }>('PUT', '/api/memory/recipes/' + id, r);
  deleteRecipe = (id: number) => this.send<{ ok: boolean }>('DELETE', '/api/memory/recipes/' + id);
  documents = (q = '') => this.json<{ documents: MemDocument[]; kinds: string[] }>('/api/memory/documents?' + new URLSearchParams({ q }).toString());
  document = (id: number) => this.json<{ document: MemDocument }>('/api/memory/documents/' + id);
  addDocument = (d: object) => this.send<{ document: MemDocument }>('POST', '/api/memory/documents', d);
  editDocument = (id: number, d: object) => this.send<{ document: MemDocument }>('PUT', '/api/memory/documents/' + id, d);
  deleteDocument = (id: number) => this.send<{ ok: boolean }>('DELETE', '/api/memory/documents/' + id);
  deleteEntity = (id: number) => this.send<{ ok: boolean }>('DELETE', '/api/memory/entities/' + id);

  config = () => this.json<Config>('/api/config');
  /** Configuration write call: returns the updated configuration. */
  cfg = (method: 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown) =>
    this.json<Config>('/api/config' + path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });

  status = () => this.json<Status>('/api/status');
  setProvider = (provider: string) => this.post<{ provider: string; model: string }>('/api/provider', { provider });
  setModel = (model: string) => this.post<{ model: string }>('/api/model', { model });
  stop = (session: string) => this.post<{ ok: boolean }>('/api/stop', { session });
  chats = (q = '') => this.json<ChatInfo[]>('/api/chats' + (q.trim() ? '?q=' + encodeURIComponent(q.trim()) : ''));
  getChat = (id: string) =>
    this.json<{ id: string; title: string; events: [string, unknown][]; running: boolean; live: string }>('/api/chats/' + id);
  webTest = () => this.send<{ search?: { ok: boolean; results?: number; first?: string; error?: string; url: string };
                               versions?: { ok: boolean; latest?: string; error?: string; via?: string } }>('POST', '/api/web/test');
  approve = (sid: string, id: string, decision: 'approve' | 'deny' | 'approve_all') =>
    this.send<{ ok: boolean }>('POST', `/api/chats/${sid}/approval`, { id, decision });
  prefs = () => this.json<{ prefs: Prefs; defaults: Prefs }>('/api/prefs');
  savePrefs = (p: Partial<Prefs>) => this.send<{ prefs: Prefs }>('PUT', '/api/prefs', p);
  chatReport = (id: string) => this.send<{ markdown: string; title: string; model: string }>('POST', `/api/chats/${id}/report`);
  deleteChat = (id: string) => this.json<{ ok: boolean }>('/api/chats/' + id, { method: 'DELETE' });

  /** Streaming chat (SSE over POST, hence fetch rather than EventSource). */
  async chat(message: string, session: string, onEvent: (e: ChatEvent) => void, files: Upload[] = [], mode?: ChatMode): Promise<void> {
    const attachments = files.map(f => ({ name: f.name, type: f.type, data: f.data }));
    const r = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, session, ...(mode ? { mode } : {}), ...(attachments.length ? { attachments } : {}) }),
    });
    await this.readEvents(r, onEvent);
  }

  /** Join a request that is still running on the server (after a page change or a reload). */
  async attach(session: string, onEvent: (e: ChatEvent) => void): Promise<void> {
    await this.readEvents(await fetch(`/api/chats/${session}/attach`), onEvent);
  }

  private async readEvents(r: Response, onEvent: (e: ChatEvent) => void): Promise<void> {
    if (r.status === 401) this.unauthorized.set(true);
    if (!r.ok || !r.body) {
      const b = await r.json().catch(() => ({}));
      throw new Error(b.error ?? `HTTP ${r.status}`);
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let k: number;
      while ((k = buf.indexOf('\n\n')) >= 0) {
        const blk = buf.slice(0, k);
        buf = buf.slice(k + 2);
        const ev = blk.match(/^event: (.*)$/m)?.[1];
        const dt = blk.match(/^data: (.*)$/m)?.[1];
        if (ev && dt) onEvent({ ev, data: JSON.parse(dt) } as ChatEvent);
      }
    }
  }
}

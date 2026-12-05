import { Injectable } from '@angular/core';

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
  settings: { max_tool_rounds: number; default_max_tool_rounds: number; allowed_origins: string; streaming: boolean;
    router_heuristic: boolean;
    cache: { enabled: boolean; backend: 'memory' | 'redis'; entries: number; hits: number; misses: number; ttl: number; error: string; redis_url: string } };
  servers: ServerCfg[];
  mcps: McpCfg[];
}

export interface ChatInfo { id: string; title: string; updated: number }

export type ChatEvent =
  | { ev: 'user'; data: { text: string } }
  | { ev: 'stopped'; data: { sec: number } }
  | { ev: 'route'; data: { domains: string[] } }
  | { ev: 'tool_call'; data: { id: string; name: string; args: unknown } }
  | { ev: 'tool_result'; data: { id: string; name: string; sec: number; result: string; error: boolean } }
  | { ev: 'llm'; data: { sec: number; prompt: number; completion: number } }
  | { ev: 'token'; data: { text: string } }
  | { ev: 'answer'; data: { text: string } }
  | { ev: 'done'; data: { sec: number; in: number; out: number } }
  | { ev: 'error'; data: { message: string } };

@Injectable({ providedIn: 'root' })
export class ApiService {
  async json<T>(path: string, init?: RequestInit): Promise<T> {
    const r = await fetch(path, init);
    const body = await r.json().catch(() => ({ error: `invalid response (HTTP ${r.status})` }));
    if (!r.ok) throw new Error(body.error ?? `HTTP ${r.status}`);
    return body as T;
  }

  private post<T>(path: string, body: unknown): Promise<T> {
    return this.json<T>(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }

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
  stop = () => this.post<{ ok: boolean }>('/api/stop', {});
  chats = () => this.json<ChatInfo[]>('/api/chats');
  getChat = (id: string) => this.json<{ id: string; title: string; events: [string, unknown][] }>('/api/chats/' + id);
  deleteChat = (id: string) => this.json<{ ok: boolean }>('/api/chats/' + id, { method: 'DELETE' });

  /** Streaming chat (SSE over POST, hence fetch rather than EventSource). */
  async chat(message: string, session: string, onEvent: (e: ChatEvent) => void): Promise<void> {
    const r = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message, session }),
    });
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

import { ChangeDetectionStrategy, Component, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, UserRow } from './api.service';

@Component({
  selector: 'app-users',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="cfg">
      <div class="cfg-head">
        <h1>Users</h1>
        <button type="button" (click)="close.emit()">← Back to chat</button>
      </div>
      <div class="meta">Every signed-in user can manage all accounts and sees the same audit trail: there are no internal permissions.
        Accounts live in the LDAP directory.{{ registration() ? ' Self-registration is open.' : ' Self-registration is closed.' }}</div>
      @if (msg(); as m) { <div class="note" [class.bad]="!m.ok" role="status">{{ m.text }}</div> }

      <h2>Accounts ({{ users().length }})</h2>
      <div class="card" style="overflow:auto">
        <table class="grid-table">
          <thead><tr><th>User</th><th>Name</th><th>Email</th><th>Status</th><th></th></tr></thead>
          <tbody>
            @for (u of users(); track u.username) {
              <tr>
                <td class="mono">{{ u.username }}
                  @if (u.you) { <span class="badge local">you</span> }
                  @if (u.service) { <span class="badge" title="Used by InfraChat to reach the directory">service</span> }</td>
                <td>{{ u.display_name }}</td>
                <td>{{ u.email }}</td>
                <td><span class="badge" [class.local]="u.online">{{ u.online ? '● online' : '○ offline' }}</span></td>
                <td class="actions">
                  <button type="button" class="mini" (click)="edit(u)">Edit</button>
                  @if (!u.service) { <button type="button" class="mini" (click)="startReset(u)">Reset password</button> }
                  @if (!u.you && !u.service) { <button type="button" class="mini danger" (click)="remove(u)">Delete</button> }
                </td>
              </tr>
            } @empty { <tr><td colspan="5" class="meta">no users</td></tr> }
          </tbody>
        </table>
      </div>

      @if (editing(); as e) {
        <h2>Edit {{ e }}</h2>
        <form class="card form" (submit)="$event.preventDefault(); saveEdit()">
          <div class="field"><label for="u-name">Full name</label><input id="u-name" name="n" [(ngModel)]="editName"></div>
          <div class="field"><label for="u-mail">Email</label><input id="u-mail" name="m" type="email" [(ngModel)]="editEmail"></div>
          <div class="row">
            <button class="primary" type="submit" [disabled]="busy()">Save</button>
            <button type="button" (click)="editing.set(null)">Cancel</button>
          </div>
        </form>
      }

      @if (resetting(); as r) {
        <h2>Reset the password of {{ r }}</h2>
        <form class="card form" (submit)="$event.preventDefault(); saveReset()">
          <div class="field">
            <label for="u-rp">New password</label>
            <input id="u-rp" name="rp" type="password" [(ngModel)]="resetPass" autocomplete="new-password" required>
            <p class="meta">At least 8 characters. Their open sessions are signed out.</p>
          </div>
          <div class="row">
            <button class="primary" type="submit" [disabled]="busy()">Set password</button>
            <button type="button" (click)="resetting.set(null)">Cancel</button>
          </div>
        </form>
      }

      <h2>Add a user</h2>
      <form class="card form" (submit)="$event.preventDefault(); create()">
        <div class="field"><label for="n-user">Username</label>
          <input id="n-user" name="u" [(ngModel)]="nu.username" autocapitalize="none" spellcheck="false" required></div>
        <div class="field"><label for="n-name">Full name (optional)</label><input id="n-name" name="d" [(ngModel)]="nu.display_name"></div>
        <div class="field"><label for="n-mail">Email (optional)</label><input id="n-mail" name="e" type="email" [(ngModel)]="nu.email"></div>
        <div class="field"><label for="n-pass">Initial password</label>
          <input id="n-pass" name="p" type="password" [(ngModel)]="nu.password" autocomplete="new-password" required></div>
        <div class="row"><button class="primary" type="submit" [disabled]="busy()">Create user</button></div>
      </form>
    </div>`,
})
export class UsersPage {
  private api = inject(ApiService);
  close = output<void>();

  users = signal<UserRow[]>([]);
  registration = signal(true);
  msg = signal<{ ok: boolean; text: string } | null>(null);
  busy = signal(false);
  editing = signal<string | null>(null);
  resetting = signal<string | null>(null);
  editName = ''; editEmail = ''; resetPass = '';
  nu = { username: '', password: '', display_name: '', email: '' };

  constructor() { this.load(); }

  async load() {
    try { const r = await this.api.users(); this.users.set(r.users); this.registration.set(r.registration); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
  }

  private async run(ok: string, fn: () => Promise<unknown>) {
    this.busy.set(true);
    this.msg.set(null);
    try { await fn(); this.msg.set({ ok: true, text: ok }); await this.load(); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    this.busy.set(false);
  }

  edit(u: UserRow) { this.editing.set(u.username); this.resetting.set(null); this.editName = u.display_name; this.editEmail = u.email; }
  startReset(u: UserRow) { this.resetting.set(u.username); this.editing.set(null); this.resetPass = ''; }

  saveEdit() {
    const u = this.editing();
    if (u) this.run(`${u} updated`, async () => { await this.api.updateUser(u, { display_name: this.editName, email: this.editEmail }); this.editing.set(null); });
  }
  saveReset() {
    const u = this.resetting();
    if (u) this.run(`Password of ${u} changed`, async () => { await this.api.resetPassword(u, this.resetPass); this.resetting.set(null); this.resetPass = ''; });
  }
  remove(u: UserRow) {
    if (confirm(`Delete the account "${u.username}"? Their chats stay on disk but nobody can open them.`))
      this.run(`${u.username} deleted`, () => this.api.deleteUser(u.username));
  }
  create() {
    this.run(`${this.nu.username} created`, async () => {
      await this.api.createUser(this.nu);
      this.nu = { username: '', password: '', display_name: '', email: '' };
    });
  }
}

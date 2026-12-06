import { ChangeDetectionStrategy, Component, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, User } from './api.service';

@Component({
  selector: 'app-profile',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="cfg">
      <div class="cfg-head">
        <h1>Profile</h1>
        <button type="button" (click)="close.emit()">← Back to chat</button>
      </div>
      @if (msg(); as m) { <div class="note" [class.bad]="!m.ok" role="status">{{ m.text }}</div> }

      <h2>Account</h2>
      <form class="card form" (submit)="$event.preventDefault(); saveProfile()">
        <div class="field"><label>Username</label><input [value]="user().username" disabled></div>
        <div class="field">
          <label for="p-name">Full name</label>
          <input id="p-name" name="display_name" [(ngModel)]="displayName" autocomplete="name">
        </div>
        <div class="field">
          <label for="p-mail">Email</label>
          <input id="p-mail" name="email" type="email" [(ngModel)]="email" autocomplete="email">
        </div>
        <div class="row"><button class="primary" type="submit" [disabled]="busy()">Save profile</button></div>
      </form>

      <h2>Change password</h2>
      <form class="card form" (submit)="$event.preventDefault(); savePassword()">
        <div class="field">
          <label for="p-cur">Current password</label>
          <input id="p-cur" name="current" type="password" [(ngModel)]="current" autocomplete="current-password" required>
        </div>
        <div class="field">
          <label for="p-new">New password</label>
          <input id="p-new" name="new" type="password" [(ngModel)]="next" autocomplete="new-password" required>
          <p class="meta">At least 8 characters. Your other browser sessions are signed out when you change it.</p>
        </div>
        <div class="field">
          <label for="p-new2">Repeat the new password</label>
          <input id="p-new2" name="new2" type="password" [(ngModel)]="next2" autocomplete="new-password" required>
        </div>
        <div class="row"><button class="primary" type="submit" [disabled]="busy()">Change password</button></div>
      </form>
    </div>`,
})
export class ProfilePage {
  private api = inject(ApiService);
  user = input.required<User>();
  close = output<void>();
  updated = output<User>();

  msg = signal<{ ok: boolean; text: string } | null>(null);
  busy = signal(false);
  displayName = ''; email = ''; current = ''; next = ''; next2 = '';

  ngOnInit() { this.displayName = this.user().display_name; this.email = this.user().email; }

  private async run(ok: string, fn: () => Promise<string | void>) {
    this.busy.set(true);
    this.msg.set(null);
    try { this.msg.set({ ok: true, text: (await fn()) || ok }); }
    catch (e) { this.msg.set({ ok: false, text: (e as Error).message }); }
    this.busy.set(false);
  }

  saveProfile() {
    return this.run('Profile saved', async () => {
      const r = await this.api.saveProfile({ display_name: this.displayName, email: this.email });
      this.updated.emit(r.user);
    });
  }

  savePassword() {
    if (this.next !== this.next2) { this.msg.set({ ok: false, text: 'the two new passwords do not match' }); return Promise.resolve(); }
    return this.run('Password changed', async () => {
      const r = await this.api.changePassword(this.current, this.next);
      this.current = this.next = this.next2 = '';
      return r.other_sessions_closed ? `Password changed. ${r.other_sessions_closed} other session(s) signed out.` : 'Password changed.';
    });
  }
}

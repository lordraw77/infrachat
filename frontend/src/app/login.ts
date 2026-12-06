import { ChangeDetectionStrategy, Component, inject, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ApiService, User } from './api.service';

@Component({
  selector: 'app-login',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="authwrap">
      <form class="authcard" (submit)="$event.preventDefault(); submit()">
        <h1><img src="favicon.svg" alt="" width="30" height="30">InfraChat</h1>
        <div class="meta">v{{ version() }}</div>
        @if (registration()) {
          <div class="tabs" role="tablist">
            <button type="button" role="tab" class="tab" [class.active]="mode() === 'login'" (click)="mode.set('login')">Sign in</button>
            <button type="button" role="tab" class="tab" [class.active]="mode() === 'register'" (click)="mode.set('register')">Create account</button>
          </div>
        }
        @if (error()) { <div class="note bad" role="alert">{{ error() }}</div> }
        <div class="field">
          <label for="a-user">Username</label>
          <input id="a-user" name="username" [(ngModel)]="username" autocomplete="username" autofocus required
            autocapitalize="none" spellcheck="false">
        </div>
        @if (mode() === 'register') {
          <div class="field">
            <label for="a-name">Full name (optional)</label>
            <input id="a-name" name="display_name" [(ngModel)]="displayName" autocomplete="name">
          </div>
          <div class="field">
            <label for="a-mail">Email (optional)</label>
            <input id="a-mail" name="email" type="email" [(ngModel)]="email" autocomplete="email">
          </div>
        }
        <div class="field">
          <label for="a-pass">Password</label>
          <input id="a-pass" name="password" type="password" [(ngModel)]="password" required
            [autocomplete]="mode() === 'login' ? 'current-password' : 'new-password'">
          @if (mode() === 'register') { <p class="meta">At least 8 characters.</p> }
        </div>
        @if (mode() === 'register') {
          <div class="field">
            <label for="a-pass2">Repeat the password</label>
            <input id="a-pass2" name="password2" type="password" [(ngModel)]="password2" required autocomplete="new-password">
          </div>
        }
        <button class="primary" type="submit" [disabled]="busy()">{{ mode() === 'login' ? 'Sign in' : 'Create account' }}</button>
      </form>
    </div>`,
})
export class LoginPage {
  private api = inject(ApiService);
  registration = input(false);
  version = input('');
  signedIn = output<User>();

  mode = signal<'login' | 'register'>('login');
  busy = signal(false);
  error = signal('');
  username = ''; password = ''; password2 = ''; displayName = ''; email = '';

  async submit() {
    this.error.set('');
    if (this.mode() === 'register' && this.password !== this.password2) { this.error.set('the two passwords do not match'); return; }
    this.busy.set(true);
    try {
      const r = this.mode() === 'login'
        ? await this.api.login(this.username, this.password)
        : await this.api.register({ username: this.username, password: this.password, display_name: this.displayName, email: this.email });
      this.password = this.password2 = '';
      this.signedIn.emit(r.user);
    } catch (e) { this.error.set((e as Error).message); }
    this.busy.set(false);
  }
}

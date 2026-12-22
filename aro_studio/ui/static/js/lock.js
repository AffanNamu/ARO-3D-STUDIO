// The locked page. It covers the whole Studio until the right password is typed, or tells the owner how to set one.
import { api, token } from './api.js';
import { h } from './dom.js';

let screen = null;
export const isLocked = () => screen !== null;

function show(title, ...body) {
  screen?.remove();
  document.querySelector('.app').inert = true;
  screen = h('div', { class: 'lock', role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    h('div', { class: 'lock-box' }, h('div', { class: 'lock-brand' }, 'ARO 3D STUDIO'), h('h1', null, title), ...body));
  document.body.append(screen);
}

function hide() {
  screen?.remove(); screen = null;
  document.querySelector('.app').inert = false;
}

// kind: 'password' (one is set, ask for it) or 'setup' (nobody has set one, so there is nothing to type)
export function lock(kind, onUnlock) {
  if (screen) return;
  if (kind === 'setup') {
    show('This Studio is locked',
      h('p', null, 'No password has been set yet, so nobody can use it from here.'),
      h('p', null, h('b', null, 'Is this your Studio? Do this once:')),
      h('ol', null,
        h('li', null, 'Open the settings of the place where the Studio runs. On Hugging Face it is ', h('b', null, 'Settings'), ', then ', h('b', null, 'Variables and secrets'), '.'),
        h('li', null, 'Add a secret with the name ', h('code', null, 'ARO_ACCESS_TOKEN'), '. Its value is your password. Make it long: 16 letters and numbers or more.'),
        h('li', null, 'Restart the Studio and open this page again.')),
      h('button', { class: 'btn primary', onclick: () => location.reload() }, 'Check again'));
    return;
  }
  const input = h('input', { type: 'password', name: 'password', autocomplete: 'current-password', 'aria-label': 'Password', placeholder: 'Password', required: true });
  const button = h('button', { class: 'btn primary', type: 'submit' }, 'Unlock');
  const problem = h('div', { class: 'lock-problem', role: 'alert' });
  const submit = async (e) => {
    e.preventDefault();
    const value = input.value.trim();
    if (!value || button.disabled) return;
    button.disabled = true; problem.textContent = '';
    try {
      await api.checkToken(value);
      token.set(value);
      hide();
      onUnlock();
    } catch (err) {
      problem.textContent = [err.message, err.status === 429 ? err.action : null].filter(Boolean).join(' ');
      button.disabled = false; input.select();
    }
  };
  show('This Studio is locked', h('p', null, 'Type the password to open it.'), h('form', { onsubmit: submit }, input, button), problem,
    h('p', { class: 'hint' }, 'Forgot it? The owner can see or change it where the Studio runs: it is the secret named ARO_ACCESS_TOKEN.'));
  input.focus();
}

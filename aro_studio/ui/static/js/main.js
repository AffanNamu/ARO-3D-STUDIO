import { setLockedHandler } from './api.js';
import { $, clear, errorToast, h, icon } from './dom.js';
import { refreshPills } from './jobs.js';
import { isLocked, lock } from './lock.js';

const ROUTES = [
  ['dashboard', 'Dashboard', () => import('./views/dashboard.js')],
  ['projects', 'Projects', () => import('./views/projects.js')],
  ['library', 'Asset Library', () => import('./views/library.js')],
  ['studio', '3D Studio', () => import('./views/studio.js')],
  ['generation', 'Generation', () => import('./views/generation.js')],
  ['models', 'Models', () => import('./views/models.js')],
  ['validation', 'Validation', () => import('./views/validation.js')],
  ['exports', 'Exports', () => import('./views/exports.js')],
  ['settings', 'Settings', () => import('./views/settings.js')],
];
// pages reached from inside another page, not from the menu (a phone has little room for menu tabs)
const HIDDEN = [['mark', 'Mark spots', () => import('./views/mark.js')]];
let current = null;

function buildNav() {
  const nav = $('#nav');
  nav.append(...ROUTES.map(([key, label]) => h('a', { href: `#/${key}`, 'data-route': key }, icon(key), label)));
  nav.append(h('div', { class: 'sep' }), h('div', { class: 'foot' }, 'Production asset pipeline for African Online Roads. Free-tier, open-source stack.'));
}

let routeTicket = 0;

async function route() {
  const [, key = 'dashboard', ...rest] = location.hash.replace(/^#/, '').split('/');
  const def = ROUTES.find((r) => r[0] === key) || HIDDEN.find((r) => r[0] === key) || ROUTES[0];
  const menu = def[0] === 'mark' ? 'studio' : def[0];   // Mark spots belongs to the 3D Studio
  document.querySelectorAll('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.route === menu));
  document.querySelector('#nav a.active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });   // on a phone the menu is a sideways row
  const view = $('#view');
  const ticket = ++routeTicket;   // views mount asynchronously: only the newest navigation may own the page
  current?.unmount?.();
  current = null;
  clear(view); view.className = def[0] === 'studio' || def[0] === 'mark' ? 'flush' : '';
  // each navigation renders into its OWN host: a slower, superseded mount can only fill a detached node (never a second copy of a panel)
  const host = h('div', { style: { display: 'contents' } });
  view.append(host);
  let mod = null;
  try {
    mod = await def[2]();
    if (ticket !== routeTicket) return;
    current = mod;
    await mod.mount(host, rest.map(decodeURIComponent));
    if (ticket !== routeTicket) { mod.unmount?.(); return; }   // superseded while mounting: stop its timers
  } catch (e) {
    if (ticket !== routeTicket) { mod?.unmount?.(); return; }
    host.append(h('div', { class: 'notice err' }, h('b', null, 'This view failed to load.'), h('div', null, e.message || String(e)), e.action ? h('div', null, `→ ${e.action}`) : null));
    console.error(e);
  }
  view.focus({ preventScroll: true });
}

buildNav();
setLockedHandler((kind) => lock(kind, () => { route(); refreshPills(); }));
window.addEventListener('hashchange', route);
window.addEventListener('unhandledrejection', (e) => { if (!isLocked()) errorToast(e.reason || new Error('Unexpected error')); });
route();
refreshPills();
setInterval(() => { if (!isLocked()) refreshPills(); }, 4000);

// Mark spots: tap the model to place a patch of paint to clean, or a picture (a sign, a stripe, a logo), then apply them all.
// Built for a phone first: the model fills the top of the screen, the controls sit in a sheet below it, and every control is a large
// target. A short tap places or moves a spot; a drag turns the model (the same gesture rule as Sketchfab and the three.js decal
// example: a pointer that moved more than a few pixels, or stayed down long, is a drag, not a tap).
//
// The spots go to the existing textures action "decals" (aro_studio/textures/decals.py) as one new version: each spot's paint is
// cleaned on the colour maps (from the ring of paint round it, or a colour the person picks) and its picture, if it has one, is laid
// on as a part of its own a few millimetres above the surface, on every LOD. The preview draws the same flat rectangle the server
// will make, so what is seen here is where it lands.
import { api } from '../api.js';
import { clear, errorToast, h, icon, nav, notice, toast } from '../dom.js';
import * as THREE from '../../vendor/three-viewer.min.js';
import { Viewer } from '../viewer.js';
import { runProcess } from './common.js';

const TAP_PX = 8, TAP_MS = 450;                 // above either, the pointer was turning the model
const MAX_PICTURE_BYTES = 4_000_000, MAX_SIDE = 2048; // the server's limits are 8 MB and 4096 px: stay well inside them
let viewer = null, M = null;

export function unmount() { viewer?.dispose(); viewer = null; M = null; }

export async function mount(root, [assetId, versionId]) {
  const asset = await api.get(`/api/assets/${assetId}`);
  const cur = asset.versions.find((v) => v.version_id === versionId) || asset.versions.at(-1);
  if (!cur) { root.append(notice('warn', 'This asset has no model yet. Make or import one in the 3D Studio first.')); return; }
  M = { asset, cur, spots: [], sel: null, mode: 'picture', picking: false };
  const stage = h('section', { class: 'mark-stage', 'aria-label': 'Model' });
  const sheet = h('section', { class: 'mark-sheet', 'aria-label': 'Marked spots' });
  root.append(h('div', { class: 'markpage' }, stage, sheet));
  M.sheet = sheet;
  viewer = new Viewer(stage);
  if (!viewer.ok) { stage.append(h('div', { class: 'vmsg' }, h('div', null, h('h2', null, 'WebGL is not available'), h('p', null, 'Marking spots needs the 3D view.')))); return; }
  M.hint = h('div', { class: 'mark-hint', role: 'status' }, 'Loading the model…');
  stage.append(M.hint, viewButtons());
  try {
    const stats = await viewer.load(await api.buffer(`/api/versions/${cur.version_id}/preview.glb`));
    M.size = Math.max(...stats.dimensions); viewer.set('grid', false); viewer.setView('front');
  } catch (e) { M.hint.textContent = `Could not load the model: ${e.message}`; return; }
  listen(viewer.canvas);
  say();
  draw();
}

function viewButtons() {
  const b = (label, v) => h('button', { onclick: () => viewer.setView(v) }, label);
  return h('div', { class: 'mark-views', role: 'group', 'aria-label': 'Camera views' }, b('Front', 'front'), b('Back', 'rear'), b('Left', 'left'), b('Right', 'right'), b('Top', 'top'), b('3D', 'iso'));
}

function say(text) {
  if (!M?.hint) return;
  M.hint.textContent = text || (M.picking ? 'Tap the paint colour you want on the model.' : M.sel ? 'Tap to move this spot. Drag to turn the model.' : 'Tap the model where a spot goes. Drag to turn it, pinch to zoom.');
  M.hint.classList.toggle('pick', !!M.picking);
}

// ---------------------------------------------------------------- taps
function listen(canvas) {
  let down = null;
  canvas.addEventListener('pointerdown', (e) => { if (e.isPrimary) down = { x: e.clientX, y: e.clientY, t: performance.now(), n: 1 }; else if (down) down.n += 1; });
  canvas.addEventListener('pointerup', (e) => {
    if (!down || !e.isPrimary) return;
    const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y), held = performance.now() - down.t, many = down.n > 1;
    down = null;
    if (moved > TAP_PX || held > TAP_MS || many) return; // a drag, a long press or a pinch turned the model
    tapAt(e.clientX, e.clientY);
  });
}

export function tapAt(x, y) {
  const hit = viewer.pick(x, y);
  if (!hit) { say('That tap missed the model. Tap on the model itself.'); return; }
  if (M.picking) {
    const c = viewer.colourAt(hit);
    M.picking = false;
    if (!c) { say('This part has no colour map, so there is no paint colour to pick. Choose one with the colour box.'); draw(); return; }
    if (M.sel) M.sel.paint = c;
    say(); draw(); return;
  }
  const n = hit.normal;
  if (M.sel) { M.sel.centre = hit.point.toArray(); M.sel.normal = n.toArray(); }
  else {
    const k = M.spots.length + 1;
    const w = Math.max(0.05, Math.min(0.6, (M.size || 1) * 0.15));
    M.sel = { name: `spot_${k}`, centre: hit.point.toArray(), normal: n.toArray(), width_m: w, height_m: w * (M.mode === 'picture' ? 0.5 : 1), turn: 0,
      picture: null, pictureUrl: null, mirror: false, clean: true, paint: null, autoPaint: true, kind: M.mode };
    M.spots.push(M.sel);
  }
  say(); draw();
}

// ---------------------------------------------------------------- spot geometry (same frame as DecalSpot.frame on the server)
function frameOf(s) {
  const n = new THREE.Vector3(...s.normal).normalize();
  let up = new THREE.Vector3(0, 1, 0);
  if (Math.abs(up.dot(n)) > 0.97) up = new THREE.Vector3(0, 0, -1); // a spot on a roof or floor: "up" on the picture points backwards
  up.sub(n.clone().multiplyScalar(up.dot(n))).normalize();
  up.applyAxisAngle(n, THREE.MathUtils.degToRad(s.turn || 0));
  const right = new THREE.Vector3().crossVectors(up, n).normalize(); // = cross(-n, up): the viewer's right, looking from outside
  return { n, up, right };
}

function toServer(s) {
  const { up } = frameOf(s);
  const d = { name: s.name, centre: s.centre.map(round), normal: s.normal.map(round), up: up.toArray().map(round), width_m: round(s.width_m), height_m: round(s.height_m),
    clean: s.kind === 'clean' ? true : !!s.clean, mirror: !!s.mirror };
  if (s.picture) d.image_png_base64 = s.picture;
  if (!s.autoPaint && s.paint) d.paint_rgb = s.paint;
  if (s.kind === 'picture' && !s.picture) d.clean = true; // a picture spot with no picture yet is only cleaned
  return d;
}
const round = (x) => Math.round(x * 1e5) / 1e5;

function drawMarkers() {
  const g = viewer.markers; g.clear();
  for (const s of M.spots) {
    const { n, up, right } = frameOf(s);
    const m = new THREE.Matrix4().makeBasis(right, up, n).setPosition(new THREE.Vector3(...s.centre).add(n.clone().multiplyScalar(0.004)));
    const geo = new THREE.PlaneGeometry(s.width_m, s.height_m);
    let mat;
    if (s.pictureTex) { mat = new THREE.MeshBasicMaterial({ map: s.pictureTex, transparent: true, alphaTest: 0.05, side: THREE.DoubleSide, depthTest: true }); s.pictureTex.repeat.x = s.mirror ? -1 : 1; s.pictureTex.offset.x = s.mirror ? 1 : 0; }
    else mat = new THREE.MeshBasicMaterial({ color: s.paint && !s.autoPaint ? new THREE.Color(`rgb(${s.paint.join(',')})`) : 0xff6a1a, transparent: true, opacity: 0.35, side: THREE.DoubleSide, depthWrite: false });
    const plane = new THREE.Mesh(geo, mat); plane.applyMatrix4(m); plane.renderOrder = 3; plane.userData.aroOverlay = true; plane.raycast = () => {};
    const edge = new THREE.LineSegments(new THREE.EdgesGeometry(geo), new THREE.LineBasicMaterial({ color: s === M.sel ? 0xffc247 : 0xffffff, depthTest: false, transparent: true }));
    edge.applyMatrix4(m); edge.renderOrder = 4; edge.raycast = () => {};
    g.add(plane, edge);
  }
  viewer.requestRender();
}

// ---------------------------------------------------------------- the sheet
function draw() {
  if (!M) return;
  const sh = M.sheet; clear(sh); drawMarkers();
  const back = h('a', { class: 'btn sm', href: `#/studio/${M.asset.asset_id}/${M.cur.version_id}` }, '← 3D Studio');
  const kinds = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'Kind of spot' },
    ...[['picture', 'Picture'], ['clean', 'Clean paint']].map(([k, label]) => h('button', { role: 'radio', 'aria-checked': String(M.mode === k), class: M.mode === k ? 'on' : '', onclick: () => { M.mode = k; if (M.sel) { M.sel.kind = k; } draw(); } }, label)));
  sh.append(h('div', { class: 'mark-head' }, back, h('h2', null, 'Mark spots'), h('span', { class: 'hint' }, `${M.asset.name} · ${M.cur.label}`)), kinds);
  if (M.spots.length) sh.append(h('div', { class: 'mark-chips', role: 'listbox', 'aria-label': 'Spots' }, ...M.spots.map((s) => h('button', { role: 'option', 'aria-selected': String(s === M.sel), class: s === M.sel ? 'chip accent' : 'chip', onclick: () => { M.sel = s; M.mode = s.kind; viewer.frameAt(new THREE.Vector3(...s.centre), Math.max(s.width_m, s.height_m) * 2.5); say(); draw(); } }, s.name)),
    h('button', { class: 'chip', onclick: () => { M.sel = null; say(); draw(); } }, '+ New spot')));
  if (M.sel) sh.append(editor(M.sel));
  else sh.append(h('p', { class: 'hint' }, M.spots.length ? 'Tap “+ New spot” is on: tap the model to place the next one, or pick a spot above to change it.' : 'Choose Picture for a sign, stripe or logo, or Clean paint to repaint a dirty patch. Then tap the model.'));
  const n = M.spots.length;
  sh.append(h('div', { class: 'mark-apply' }, h('button', { class: 'btn primary big', disabled: !n || M.busy, onclick: apply }, icon('check'), n ? `Apply ${n} spot${n > 1 ? 's' : ''} (new version)` : 'Apply'),
    h('p', { class: 'hint' }, 'Applying makes a new version. The version you started from stays as it is.')));
}

function editor(s) {
  const num = (label, key, min, max, step, scale = 100, unit = 'cm') => {
    const out = h('output', null, `${Math.round(s[key] * scale)} ${unit}`);
    const inp = h('input', { type: 'range', min: min * scale, max: max * scale, step: step * scale, value: s[key] * scale, 'aria-label': label,
      oninput: (e) => { s[key] = Number(e.target.value) / scale; out.textContent = `${Math.round(s[key] * scale)} ${unit}`; drawMarkers(); } });
    return h('label', { class: 'mark-row' }, h('span', null, label), inp, out);
  };
  const big = Math.max(1, (M.size || 1) * 0.8);
  const c = h('div', { class: 'mark-edit' },
    h('label', { class: 'mark-row' }, h('span', null, 'Name'), h('input', { value: s.name, maxlength: 40, 'aria-label': 'Spot name', onchange: (e) => { const v = e.target.value.trim().replace(/[^\w-]+/g, '_').slice(0, 40); if (v && !M.spots.some((o) => o !== s && o.name === v)) s.name = v; draw(); } })),
    num('Width', 'width_m', 0.01, big, 0.01), num('Height', 'height_m', 0.01, big, 0.01),
    h('label', { class: 'mark-row' }, h('span', null, 'Turn'), h('input', { type: 'range', min: -180, max: 180, step: 5, value: s.turn, 'aria-label': 'Turn the spot', oninput: (e) => { s.turn = Number(e.target.value); drawMarkers(); } }), h('output', null, `${s.turn}°`)));
  if (s.kind === 'picture') {
    const file = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', 'aria-label': 'Picture for this spot', hidden: true, onchange: (e) => loadPicture(s, e.target.files[0]) });
    c.append(h('div', { class: 'mark-row' }, h('span', null, 'Picture'),
      s.pictureUrl ? h('img', { src: s.pictureUrl, alt: 'Chosen picture', class: 'mark-thumb' }) : h('span', { class: 'hint' }, 'none yet'),
      h('button', { class: 'btn sm', onclick: () => file.click() }, s.pictureUrl ? 'Change' : 'Choose'), file),
    h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: s.mirror, onchange: (e) => { s.mirror = e.target.checked; drawMarkers(); } }), 'Mirror the picture (for the other side)'),
    h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: s.clean, onchange: (e) => { s.clean = e.target.checked; } }), 'Clean the paint under it first'));
  }
  const colour = h('input', { type: 'color', value: s.paint ? '#' + s.paint.map((x) => x.toString(16).padStart(2, '0')).join('') : '#e7a403', 'aria-label': 'Paint colour',
    oninput: (e) => { const v = e.target.value; s.paint = [1, 3, 5].map((i) => parseInt(v.slice(i, i + 2), 16)); s.autoPaint = false; draw(); } });
  if (s.kind === 'clean' || s.clean) c.append(h('div', { class: 'mark-row' }, h('span', null, 'Paint'),
    h('label', { class: 'check', style: { margin: 0 } }, h('input', { type: 'checkbox', checked: s.autoPaint, onchange: (e) => { s.autoPaint = e.target.checked; draw(); } }), 'Automatic'),
    s.autoPaint ? null : colour, s.autoPaint ? null : h('button', { class: 'btn sm', onclick: () => { M.picking = true; say(); } }, 'Pick from model')),
  h('p', { class: 'hint' }, s.autoPaint ? 'Automatic uses the most common colour round the spot. Pick a colour when the spot sits next to a dark edge or trim.' : `Paint rgb(${(s.paint || []).join(', ')}).`));
  c.append(h('div', { class: 'btn-row' }, h('button', { class: 'btn sm', onclick: () => { M.sel = null; say(); draw(); } }, 'Done'),
    h('button', { class: 'btn sm danger', onclick: () => { M.spots = M.spots.filter((o) => o !== s); M.sel = null; say(); draw(); } }, 'Delete spot')));
  return c;
}

async function loadPicture(s, f) {
  if (!f) return;
  try {
    const bmp = await createImageBitmap(f);
    const k = Math.min(1, MAX_SIDE / Math.max(bmp.width, bmp.height));
    const cv = document.createElement('canvas'); cv.width = Math.max(1, Math.round(bmp.width * k)); cv.height = Math.max(1, Math.round(bmp.height * k));
    cv.getContext('2d').drawImage(bmp, 0, 0, cv.width, cv.height);
    const url = cv.toDataURL('image/png'); const b64 = url.slice(url.indexOf(',') + 1);
    if (b64.length * 0.75 > MAX_PICTURE_BYTES) return toast('Picture too big', 'Use a picture under 4 MB as a PNG (2048 pixels a side at most).', 'warn');
    s.picture = b64; s.pictureUrl = url;
    s.height_m = Math.max(0.01, s.width_m * cv.height / cv.width); // keep the picture's own shape
    s.pictureTex = new THREE.CanvasTexture(cv); s.pictureTex.colorSpace = THREE.SRGBColorSpace; s.pictureTex.wrapS = THREE.RepeatWrapping;
    draw();
  } catch (e) { errorToast(e, 'Could not read the picture'); }
}

async function apply() {
  if (!M.spots.length || M.busy) return;
  M.busy = true; draw();
  try {
    const j = await runProcess(M.cur.version_id, 'textures', { action: 'decals', spots: M.spots.map(toServer) }, `Mark spots (${M.spots.length})`);
    if (j.state === 'COMPLETED') {
      toast('Spots applied', j.result?.description || 'A new version was made.', 'ok');
      nav(`#/studio/${M.asset.asset_id}/${j.result?.version_id || ''}`);
    } else { M.busy = false; draw(); }
  } catch (e) { M.busy = false; draw(); errorToast(e, 'Could not apply the spots'); }
}

// for the browser test: the spots as they would be sent
export const _test = { spots: () => M?.spots.map(toServer) || [], tapAt: (x, y) => tapAt(x, y) };
window.__aroMark = _test;
